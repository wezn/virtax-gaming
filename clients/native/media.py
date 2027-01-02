"""Small native ABI. Decode may run on a worker. Draw and SDL events stay on the main thread."""

import ctypes as ct
import sys
from pathlib import Path


class MediaError(RuntimeError):
    pass


class DecodeError(MediaError):
    pass


class Timing(ct.Structure):
    _fields_ = [
        (name, ct.c_int64)
        for name in ("packet_us", "decode_us", "download_us", "upload_us", "draw_us", "present_us")
    ] + [
        (name, ct.c_int)
        for name in (
            "packet_bytes",
            "downloaded_bytes",
            "uploaded_bytes",
            "converted_bytes",
            "lamp",
            "hardware",
        )
    ]


LIBRARY = {"win32": "media.dll", "darwin": "media.dylib"}.get(sys.platform, "media.so")


def library():
    try:
        lib = ct.CDLL(str(Path(__file__).parent / ".build" / LIBRARY))
    except OSError:
        raise MediaError("Build the desktop client with make -C clients/native") from None
    ptr, num, data, timing = ct.c_void_p, ct.c_int, ct.c_char_p, ct.POINTER(Timing)
    for name, result, *args in (
        ("open", ptr, num, num, num, num, num, num),
        ("rebuild", num, ptr, num),
        ("show", None, ptr),
        ("hide", None, ptr),
        ("close", None, ptr),
        ("renderer", data, ptr),
        ("vsync", num, ptr),
        ("swap", num, ptr, num),
        ("texture_support", num, ptr),
        ("configure", num, ptr, num, num, num, data),
        ("height", num, ptr),
        ("decode", num, ptr, data, num, num, timing),
        ("av1_matrix", num, ptr, data, num, num),
        ("draw", num, ptr, timing),
        ("present", None, ptr, timing),
        ("panel", num, ptr, data, num, num, num, num, num, num),
        ("layers", None, ptr, num, num),
        ("lose", None, ptr),
        ("read", num, ptr, num, num, num, num, ct.c_void_p),
        ("rgb", num, ptr, num, num),
        ("poll", num, ptr, ct.POINTER(num)),
        ("focused", num, ptr),
        ("fullscreen", num, ptr),
        ("is_fullscreen", num, ptr),
        ("relative", num, num),
        ("title", None, ptr, data),
        ("controllers", None, ptr),
        ("pad", num, ptr, num, ct.POINTER(num)),
        ("buttons", num, ptr),
        ("size", None, ptr, ct.POINTER(num)),
        ("refresh", num, ptr),
        ("surface", num, ptr),
        ("typing", None, ptr, num),
        ("text", data, ptr),
        ("clipboard", data, ptr),
        ("browse", num, data),
        ("message", None, data),
        ("awake", None, num),
        ("resize", None, ptr, num, num),
        ("fit", None, ptr),
        ("icon", None, ptr, data, num),
        ("sound", num, ptr, data),
        ("sound_name", data, ptr, num),
        ("volume", None, ptr, num),
        ("cushion", num, ptr),
        ("mix", num, ptr, ct.c_void_p, num, ct.c_int64, ct.c_void_p, ct.POINTER(num)),
        ("queued", num, ptr),
        ("silence", None, ptr),
        ("audio", num, ptr, data, num, num),
    ):
        try:
            function = getattr(lib, "vx_" + name)
        except AttributeError:
            raise MediaError("Rebuild the desktop client with make -C clients/native") from None
        function.argtypes = args
        function.restype = result
    return lib


SURFACE, RENDERER, DIRECT = range(3)
# Try the decoders of this platform in order. Software decoding is the last resort.
BACKENDS = {
    "linux": ("cuda", "vaapi", "cpu"),
    "win32": ("d3d11va", "cpu"),
    "darwin": ("videotoolbox", "cpu"),
}.get(sys.platform, ("cpu",))


class Player:
    def __init__(
        self,
        mode,
        *,
        headless=False,
        decoder="cpu",
        vsync=False,
        audio=False,
        hidden=False,
        presenter="auto",
    ):
        self.lib = library()
        targets = {"auto": (DIRECT, RENDERER), "direct": (DIRECT,), "sdl": (RENDERER,)}[presenter]
        for self.target in (SURFACE,) if headless else targets:
            self.handle = self.lib.vx_open(mode.width, mode.height, self.target, vsync, audio, hidden)
            if self.handle:
                break
        else:
            raise MediaError("SDL could not open the display. Check the desktop session.")
        self.decoder = decoder
        self.fallbacks = self.rebuilds = 0
        self.describe()
        try:
            self.configure(mode)
        except BaseException:
            self.close()
            raise

    def describe(self):
        self.renderer = self.lib.vx_renderer(self.handle).decode("ascii")
        self.vsync = bool(self.lib.vx_vsync(self.handle))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        if self.handle:
            self.lib.vx_close(self.handle)
            self.handle = None

    def configure(self, mode):
        self.mode = mode
        self.backends = iter(BACKENDS if self.decoder == "auto" else (self.decoder,))
        self._configure_next()

    def _configure_next(self):
        for backend in self.backends:
            if (
                self.lib.vx_configure(
                    self.handle,
                    self.mode.width,
                    self.mode.height,
                    self.mode.codec in ("av1", "av1-10"),
                    backend.encode(),
                )
                == 0
            ):
                self.backend = backend
                return
            self.fallbacks += 1
        raise DecodeError("Requested low-delay decoder unavailable")

    def decode(self, picture):
        while True:
            times = Timing()
            if (
                self.lib.vx_decode(
                    self.handle, picture.data, len(picture.data), picture.offset, ct.byref(times)
                )
                == 0
            ):
                return times
            if self.decoder != "auto" or self.backend == "cpu" or picture.sequence != 1:
                raise DecodeError("Could not decode the negotiated video frame")
            # Some drivers open successfully but reject this profile at the
            # first keyframe. Never feed a delta to a new decoder.
            self.fallbacks += 1
            self._configure_next()

    def draw(self, times=None):
        """Draw the decoded picture. Without times, repeat the last one."""
        record = None if times is None else ct.byref(times)
        if self.lib.vx_draw(self.handle, record) == 0:
            return
        # The display driver restarted or the GPU was removed. The picture is
        # still in memory, so rebuild the window and carry on without asking
        # the server for a new keyframe. Then try SDL's own renderer.
        for target in () if self.target == SURFACE else dict.fromkeys((self.target, RENDERER)):
            self.rebuilds += 1
            if self.lib.vx_rebuild(self.handle, target) == 0:
                self.target = target
                self.describe()
                if self.lib.vx_draw(self.handle, record) == 0:
                    return
        raise MediaError("Could not draw the decoded picture")

    def present(self, times=None):
        self.lib.vx_present(self.handle, None if times is None else ct.byref(times))

    def rgb(self, x, y):
        pixel = self.lib.vx_rgb(self.handle, x, y)
        if pixel < 0:
            raise MediaError("Only the offscreen surface supports test sampling")
        return pixel >> 16, (pixel >> 8) & 255, pixel & 255

    def read(self, x, y, w, h):
        """Pixels drawn but not yet presented, as RGBA. For tests and screenshots."""
        pixels = ct.create_string_buffer(w * h * 4)
        if self.lib.vx_read(self.handle, x, y, w, h, pixels):
            raise MediaError("Could not read the drawn window")
        return pixels.raw

    @property
    def size(self):
        """Window width and height, then the same in physical pixels."""
        values = (ct.c_int * 4)()
        self.lib.vx_size(self.handle, values)
        return tuple(values)

    @property
    def height(self):
        return self.lib.vx_height(self.handle)

    @property
    def audio_ms(self):
        return self.lib.vx_queued(self.handle) / 192

    def sounds(self):
        names = []
        while name := self.lib.vx_sound_name(self.handle, len(names)):
            names.append(name.decode(errors="replace"))
        return names

    def sound(self, name=None):
        """Open the named output, or the system default if it is gone."""
        if name and self.lib.vx_sound(self.handle, name.encode()) == 0:
            return True
        return self.lib.vx_sound(self.handle, None) == 0 and not name

    def silence(self):
        self.lib.vx_silence(self.handle)

    def audio(self, packet):
        result = self.lib.vx_audio(self.handle, packet.data, len(packet.data), packet.opus)
        if result < 0:
            raise MediaError("Could not play the sound packet")
        return result == 0
