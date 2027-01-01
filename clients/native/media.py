"""Small native ABI. Decode may run on a worker. Draw and SDL events stay on the main thread."""

import ctypes as ct
from pathlib import Path


class MediaError(RuntimeError):
    pass


class DecodeError(MediaError):
    pass


class Timing(ct.Structure):
    _fields_ = (
        [
            (name, ct.c_int64)
            for name in ("packet_us", "decode_us", "download_us", "upload_us", "draw_us", "present_us")
        ]
        + [
            (name, ct.c_int)
            for name in (
                "packet_bytes",
                "downloaded_bytes",
                "uploaded_bytes",
                "converted_bytes",
                "lamp",
                "device_bytes",
            )
        ]
        + [("wait_us", ct.c_int64), ("device_us", ct.c_int64)]
    )


def library(direct=False):
    module = "cuda-gl.so" if direct else "media.so"
    try:
        lib = ct.CDLL(str(Path(__file__).parent / ".build" / module))
    except OSError:
        if direct:
            raise MediaError("Build the optional presenter with make -C clients/native cuda-gl") from None
        raise MediaError("Build the desktop client with make -C clients/native") from None
    ptr, num, data, timing = ct.c_void_p, ct.c_int, ct.c_char_p, ct.POINTER(Timing)
    for name, result, *args in (
        ("timing_size", num),
        ("open", ptr, num, num, num, num, num, num),
        ("show", None, ptr),
        ("close", None, ptr),
        ("renderer", data, ptr),
        ("vsync", num, ptr),
        ("texture_support", num, ptr),
        ("configure", num, ptr, num, num, num, data),
        ("decode", num, ptr, data, num, num, timing),
        ("av1_matrix", num, ptr, data, num, num),
        ("draw", num, ptr, timing),
        ("present", None, ptr, timing),
        ("rgb", num, ptr, num, num),
        ("poll", num, ptr, ct.POINTER(num)),
        ("focused", num, ptr),
        ("fullscreen", num, ptr),
        ("relative", num, num),
        ("title", None, ptr, data),
        ("controllers", None, ptr),
        ("pad", num, ptr, num, ct.POINTER(num)),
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
    if lib.vx_timing_size() != ct.sizeof(Timing):
        raise MediaError("Rebuild the requested media library for this version of the viewer")
    return lib


class Player:
    def __init__(
        self, mode, *, headless=False, decoder="cpu", vsync=False, audio=False, hidden=False, direct=False
    ):
        if direct:
            if headless or decoder not in ("auto", "cuda"):
                raise MediaError("The CUDA/OpenGL presenter requires a window and the CUDA decoder")
            decoder = "cuda"
        self.lib = library(direct)
        self.handle = self.lib.vx_open(mode.width, mode.height, headless, vsync, audio, hidden)
        if not self.handle:
            if direct:
                raise MediaError("Could not open the CUDA/OpenGL window. Try without --direct.")
            raise MediaError("SDL could not open the display. Check the desktop session.")
        self.renderer = self.lib.vx_renderer(self.handle).decode("ascii")
        self.vsync = bool(self.lib.vx_vsync(self.handle))
        self.decoder = decoder
        self.fallbacks = 0
        try:
            self.configure(mode)
        except BaseException:
            self.close()
            raise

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
        self.backends = iter(("cuda", "vaapi", "cpu") if self.decoder == "auto" else (self.decoder,))
        self._configure_next()

    def _configure_next(self):
        for backend in self.backends:
            if (
                self.lib.vx_configure(
                    self.handle,
                    self.mode.width,
                    self.mode.height,
                    self.mode.codec == "av1",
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

    def draw(self, times):
        if self.lib.vx_draw(self.handle, ct.byref(times)):
            raise MediaError("Could not draw the decoded picture")

    def present(self, times):
        self.lib.vx_present(self.handle, ct.byref(times))

    def rgb(self, x, y):
        pixel = self.lib.vx_rgb(self.handle, x, y)
        if pixel < 0:
            raise MediaError("Only the offscreen surface supports test sampling")
        return pixel >> 16, (pixel >> 8) & 255, pixel & 255

    @property
    def audio_ms(self):
        return self.lib.vx_queued(self.handle) / 192

    def silence(self):
        self.lib.vx_silence(self.handle)

    def audio(self, packet):
        result = self.lib.vx_audio(self.handle, packet.data, len(packet.data), packet.opus)
        if result < 0:
            raise MediaError("Could not play the sound packet")
        return result == 0
