"""Time one synthetic presentation path on an idle GB10. No VM or player media."""

import argparse
import asyncio
import ctypes as ct
import hashlib
import itertools
import json
import os
import pickle
import sys
import time
from pathlib import Path

from tools.launcher import capacity_host as host
from tools.launcher.quality import STREAMS

from .bench_client import Meter
from .benchmark import Invalid, distribution, errors
from .fixtures import video
from .login import private_process
from .media import MediaError, Player
from .protocol import Mode, Stream
from .trial import bounded, finish, hardware, supervise

ROOT = Path(__file__).parents[2]


class Graphics:
    """Confirm the renderer and sample a synthetic marker before timing."""

    def __init__(self):
        self.gl = gl = ct.CDLL("libGL.so.1")
        gl.glGetString.argtypes = [ct.c_uint]
        gl.glGetString.restype = ct.c_char_p
        vendor = gl.glGetString(0x1F00) or b""
        if b"NVIDIA" not in vendor:
            raise Invalid("An NVIDIA OpenGL context is required for this comparison")
        gl.glReadPixels.argtypes = [ct.c_int] * 4 + [ct.c_uint, ct.c_uint, ct.c_void_p]
        gl.glReadPixels.restype = None
        gl.glGetError.argtypes = gl.glFinish.argtypes = []
        gl.glGetError.restype = ct.c_uint
        gl.glFinish.restype = None

    def pixel(self, mode, x, y):
        pixel = (ct.c_uint8 * 4)()
        # OpenGL uses a bottom-left origin.
        self.gl.glReadPixels(
            x,
            mode.height - 1 - y,
            1,
            1,
            0x1908,
            0x1401,
            ct.byref(pixel),
        )
        if self.gl.glGetError():
            raise Invalid("OpenGL readback failed")
        return pixel[:3]

    def finish(self):
        self.gl.glFinish()
        if self.gl.glGetError():
            raise Invalid("OpenGL completion check failed")


def references(mode, packet):
    # A flat area in each of the six bars of the original synthetic source.
    # Spot chroma swaps or a wrong matrix that a white lamp cannot detect.
    with Player(mode, headless=True) as cpu:
        cpu.draw(cpu.decode(Stream(mode).parse(packet, 0)))
        return {
            (x, mode.height // 2): cpu.rgb(x, mode.height // 2)
            for x in (mode.width * (2 * i + 1) // 12 for i in range(6))
        }


def verify(marker, index):
    if not (marker > 190 if index % 2 else 0 <= marker < 60):
        raise Invalid("Incorrect decoded test marker")


def offscreen():
    """Draw with NVIDIA's OpenGL and no window system. Call this before SDL starts."""
    os.environ.update(SDL_VIDEODRIVER="offscreen", SDL_RENDER_DRIVER="opengl")
    vendor = "/usr/share/glvnd/egl_vendor.d/10_nvidia.json"
    if Path(vendor).is_file():
        os.environ.setdefault("__EGL_VENDOR_LIBRARY_FILENAMES", vendor)
    os.environ["__GL_SHADER_DISK_CACHE"] = "0"


async def present(mode, packets, reference, args):
    window = args.path != "surface"
    if window:
        await asyncio.to_thread(offscreen)
    stream = Stream(mode)
    with Player(
        mode,
        decoder=args.decoder,
        headless=not window,
        vsync=args.vsync,
        hidden=window,
        presenter="direct" if args.path == "direct" else "sdl",
    ) as player:
        if window and player.renderer not in ("opengl", "direct"):
            raise Invalid("SDL's OpenGL renderer is unavailable")
        if window:
            player.lib.vx_show(player.handle)
        graphics = Graphics() if window else None
        # Exercise release and re-registration of live textures, as during a
        # reconnect. Restart at a keyframe, before the one-second warmup.
        first = player.decode(Stream(mode).parse(packets[0], 0))
        player.draw(first)
        player.present(first)
        player.configure(mode)
        times = []
        copies = {}
        clock = time.perf_counter_ns
        actual = []
        start = clock()
        for i, data in enumerate(packets):
            due = start + round(i * 1e9 / mode.fps)
            await asyncio.sleep(max(0, (due - clock()) / 1e9))
            if i == mode.fps:
                meter = Meter()
            begin = clock()
            timing = player.decode(stream.parse(data, begin))
            player.draw(timing)
            # The decoder reads this luma sample anyway. Read actual drawn
            # pixels back only during warmup.
            verify(timing.lamp, i)
            if i < 6:

                def pixel(x, y):
                    return graphics.pixel(mode, x, y) if graphics else player.rgb(x, y)

                verify(pixel(mode.width // 3, mode.height * 75 // 1080)[0], i)
                if not i:
                    actual = [value for pos in reference for value in pixel(*pos)]
            player.present(timing)
            end = clock()
            if args.finish:
                graphics.finish()
                finished = clock()
            if i < mode.fps:
                continue
            times.append(
                {
                    "arrival_late": (begin - due) / 1e6,
                    "parse_to_present_return": (end - begin) / 1e6,
                    "return": (end - start) / 1e6,
                    **{k[:-3]: getattr(timing, k) / 1000 for k, _ in timing._fields_ if k.endswith("_us")},
                }
            )
            if args.finish:
                times[-1]["parse_to_gl_finish"] = (finished - begin) / 1e6
            traffic = {
                k: getattr(timing, k)
                for k, _ in timing._fields_
                if k.endswith("_bytes") and k != "packet_bytes"
            }
            if copies and copies != traffic:
                raise Invalid("Presentation path changed")
            copies = traffic
        usage = meter.finish()
        color = errors(actual, [v for rgb in reference.values() for v in rgb])
        if color["absolute_max"] > 3:
            raise Invalid("Colors differ from the CPU reference")
        texture = player.lib.vx_texture_support(player.handle)
        changes = [b["return"] - a["return"] for a, b in itertools.pairwise(times)]
        return {
            "backend": player.backend,
            "path": args.path,
            "usage": usage,
            "color_vs_cpu": color,
            "renderer": player.renderer,
            "renderer_lists_texture": bool(texture) if texture >= 0 else None,
            "vsync_requested": args.vsync,
            "vsync_reported": player.vsync,
            "frames": len(times),
            "bytes_per_frame": copies,
            "long_gaps": sum(t > 1500 / mode.fps for t in changes),
            "ms": {
                "interval": distribution(changes),
                **{k: distribution([s[k] for s in times]) for k in times[0] if k != "return"},
            },
        }


def renderer():
    """Time the presenter in its own process, away from the host safety checks."""
    private_process()
    try:
        # Only plain data, and only from the parent's pipe.
        mode, packets, reference, options = pickle.load(sys.stdin.buffer)
        job = present(Mode(*mode), packets, reference, argparse.Namespace(**options))
        print(json.dumps(asyncio.run(job), allow_nan=False))
        return 0
    except (Invalid, MediaError) as e:
        print(str(e), file=sys.stderr)
    except Exception as e:
        print("Renderer failed", type(e).__name__, file=sys.stderr)
    return 1


async def isolated(mode, packets, reference, args):
    options = {k: getattr(args, k) for k in ("path", "decoder", "vsync", "finish")}
    job = (mode.codec, mode.height, mode.fps, mode.quality), packets, reference, options
    child = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "from clients.native.gpu_probe import renderer; raise SystemExit(renderer())",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=ROOT,
    )
    try:
        out, error = await child.communicate(pickle.dumps(job))
        if child.returncode:
            raise Invalid(error.decode(errors="replace").strip()[-200:] or "Renderer stopped early")
        return json.loads(out)
    finally:
        # The graphics work must be gone before the hardware lock is released.
        if child.returncode is None:
            child.kill()
            await finish(child.wait())


async def run(args):
    mode = Mode(args.codec, args.height, args.fps, "balanced")
    target = STREAMS[mode.height][mode.fps][mode.quality]
    packets = await video(mode, (args.seconds + 1) * mode.fps, mbps=target, game_colors=args.game_colors)
    digest = hashlib.sha256()
    for data in packets:
        digest.update(len(data).to_bytes(4, "little"))
        digest.update(data)
    reference = references(mode, packets[0])
    runs = []
    async with hardware(args.lock, wait=args.wait) as idle:
        for variant in variants(args):
            async with asyncio.timeout(30):
                runs.append(await supervise(None, lambda v=variant: isolated(mode, packets, reference, v)))
    return {
        "synthetic": True,
        "height": mode.height,
        "fps": mode.fps,
        "codec": mode.codec,
        "target_mbps": target,
        "matrix": "smpte170m" if args.game_colors else "bt709",
        "video_sha256": digest.hexdigest(),
        "idle": idle,
        "runs": runs,
    }


def variants(args):
    if args.path != "all":
        return [args]
    # One bounded turn with identical packets for each path.
    rows = [
        argparse.Namespace(**{**vars(args), "path": path, "decoder": decoder, "finish": finish})
        for path, decoder, finish in (
            ("surface", "cpu", False),
            ("texture", "cpu", False),
            ("texture", "cuda", False),
            ("direct", "cpu", False),
            ("direct", "cuda", False),
            ("texture", "cpu", True),
            ("texture", "cuda", True),
            ("direct", "cpu", True),
            ("direct", "cuda", True),
        )
    ]
    return rows[::-1] if args.reverse else rows


def arguments(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--lock", type=Path, required=True, help="Existing hardware coordination file")
    p.add_argument("--wait", type=int, default=0)
    p.add_argument("--path", choices=("surface", "texture", "direct", "all"), required=True)
    p.add_argument("--reverse", action="store_true", help="Run all paths in the opposite order")
    p.add_argument("--decoder", choices=("cpu", "cuda"), default="cuda")
    p.add_argument("--height", type=int, choices=(720, 1080), default=720)
    p.add_argument("--fps", type=int, choices=(60, 120), default=60)
    p.add_argument("--codec", choices=("av1-10", "av1", "h264"), default="av1")
    p.add_argument("--seconds", type=int, default=3)
    p.add_argument("--game-colors", action="store_true", help="Use the VM encoder color tags")
    p.add_argument("--vsync", action="store_true")
    p.add_argument("--finish", action="store_true", help="Also wait for GL completion every frame")
    args = p.parse_args(argv)
    if not (0 <= args.wait <= 900 and 1 <= args.seconds <= 10):
        p.error("Use a lock wait of 0 to 900 seconds and a sample of 1 to 10 seconds")
    if (args.vsync or args.finish) and args.path in ("surface", "all"):
        p.error("Choose one graphics path for swap interval or GL completion")
    if args.reverse and args.path != "all":
        p.error("Only a comparison of all paths has an order")
    return args


def main():
    private_process()
    args = arguments()
    try:
        result = asyncio.run(bounded(run(args)))
        print(json.dumps(result, allow_nan=False))
        return 0
    except (host.Refused, Invalid, MediaError) as e:
        print(str(e), file=sys.stderr)
    except (KeyboardInterrupt, asyncio.CancelledError):
        return 130
    except Exception as e:
        print("Presentation trial failed", type(e).__name__, file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
