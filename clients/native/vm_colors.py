"""Untimed RGB checks on the first second of a new, disposable built-in VM."""

import argparse
import asyncio
import json
import logging
import struct
import subprocess
import sys
from pathlib import Path

from tools.launcher import capacity_host as host
from tools.launcher.standby import GAMES

from .access import Access, Gateway
from .benchmark import Invalid, errors, replay, rgb
from .login import private_process
from .media import Player
from .playback import Playback
from .protocol import Mode
from .trial import bounded, hardware, supervise
from .vm_benchmark import active, owner

PICKS = (1, 30, 60)
LIMIT = 32 << 20


class Sample:
    """Do not retain the control header, audio, input events or credentials."""

    def __init__(self):
        self.data = []
        self.size = 0
        self.release = asyncio.Event()
        self.done = asyncio.Event()

    def frame(self, playback, picture, *_):
        if self.done.is_set():
            return
        if playback.changes or picture.sequence != len(self.data) + 1:
            raise Invalid("Expected one continuous video stream")
        data = picture.data[picture.offset :]
        self.size += len(data)
        if self.size > LIMIT:
            raise Invalid("Sample size limit exceeded")
        self.data.append(data)
        if len(self.data) == PICKS[1]:
            self.release.set()
        if len(self.data) == PICKS[-1]:
            self.done.set()

    async def exercise(self, playback):
        await playback.ready.wait()
        for down in (True, False):
            for event in await playback.key(44, down):
                await playback.send(event)
            await (self.release if down else self.done).wait()


async def pictures(game, mode):
    """Use only this process's private library. Never accept an existing bookmark."""
    sample = Sample()
    async with owner(game) as (vm, private):

        async def collect():
            async with asyncio.timeout(235), Gateway(Access.bookmark(private["bookmark"])) as api:
                target = (await api.games(mode.codec, mode.fps, mode.quality))[game]
                if target.mode != mode or target.entry["phase"] != "off":
                    raise Invalid("Expected a new built-in VM")
                command = await api.prepare(target)
                with Player(mode, headless=True) as player:
                    async with api.attach(target, command) as (ws, _):
                        await Playback(player, target, muted=True).run(ws, probe=sample, interactive=False)
                    active(vm, dict(game=game, height=mode.height, fps=mode.fps))

        await supervise(vm, collect)
    return sample.data


def elementary(mode, data):
    if len(data) != PICKS[-1] or sum(map(len, data)) > LIMIT:
        raise Invalid("Expected one second of video")
    if mode.codec != "av1":
        return "h264", b"".join(data)
    header = struct.pack(
        "<4sHH4sHHIIII", b"DKIF", 0, 32, b"AV01", mode.width, mode.height, mode.fps, 1, len(data), 0
    )
    return "ivf", header + b"".join(
        struct.pack("<IQ", len(packet), i) + packet for i, packet in enumerate(data)
    )


def color601(y, u, v):
    luma = (y - 16) * 255 / 219
    cb, cr = (u - 128) * 255 / 224, (v - 128) * 255 / 224
    return [
        max(0, min(255, round(n)))
        for n in (luma + 1.402 * cr, luma - 0.344136 * cb - 0.714136 * cr, luma + 1.772 * cb)
    ]


def reference(mode, data):
    """Decode to YUV on the CPU. Apply the signalled limited-range matrix in Python."""
    container, stream = elementary(mode, data)
    flags = ["-v", "error", "-f", container, "-threads", "2", "-i", "pipe:0"]

    def invoke(command):
        return subprocess.run(command, input=stream, capture_output=True, timeout=15, check=True).stdout

    probe = invoke(
        [
            "ffprobe",
            *flags,
            "-show_entries",
            "stream=width,height,color_range,color_space,color_transfer,color_primaries,pix_fmt",
            "-of",
            "json",
        ]
    )
    meta = json.loads(probe)["streams"][0]
    matrix = meta.get("color_space")
    if (
        meta["width"] != mode.width
        or meta["height"] != mode.height
        or meta.get("pix_fmt") != "yuv420p"
        or meta.get("color_range") != "tv"
        or matrix not in {"smpte170m", "bt709"}
    ):
        raise Invalid("Expected explicit limited-range 4:2:0 video metadata")
    convert = color601 if matrix == "smpte170m" else rgb
    select = "+".join(f"eq(n\\,{i - 1})" for i in PICKS)
    raw = invoke(
        [
            "ffmpeg",
            "-nostdin",
            *flags,
            "-threads",
            "1",
            "-filter_threads",
            "1",
            "-vf",
            "select=" + select,
            "-fps_mode",
            "passthrough",
            "-pix_fmt",
            "yuv420p",
            "-f",
            "rawvideo",
            "pipe:1",
        ]
    )
    area = mode.width * mode.height
    stride = area * 3 // 2
    if len(raw) != stride * len(PICKS):
        raise Invalid("Unexpected reference picture count")
    result = []
    for frame in range(0, len(raw), stride):
        for y in range(4, mode.height, 8):
            for x in range(4, mode.width, 8):
                uv = frame + area + (y // 2) * (mode.width // 2) + x // 2
                result.extend(convert(raw[frame + y * mode.width + x], raw[uv], raw[uv + area // 4]))
    return {
        "matrix": matrix,
        "bt709_primaries": meta.get("color_primaries") == "bt709",
        "srgb_transfer": meta.get("color_transfer") == "iec61966-2-1",
    }, result


async def compare(mode, data):
    metadata, ref = await asyncio.to_thread(reference, mode, data)
    cfg = dict(
        game="range",
        codec=mode.codec,
        height=mode.height,
        fps=mode.fps,
        decoder="cpu",
        replay=True,
        samples=0,
        frames=PICKS[-1],
        colors=PICKS,
    )
    # Both viewers see the same access units, with a plain picture envelope
    # even when the source game normally carries an additional flight HUD.
    events = [(i / mode.fps, struct.pack("<BI", 1, i + 1) + packet) for i, packet in enumerate(data)]
    images = {}
    for name in ("native", "chromium"):
        images[name] = (await replay({**cfg, "client": name}, events))["colors"]
    return {
        **metadata,
        **{name: errors(sample, ref) for name, sample in images.items()},
        "between": errors(images["native"], images["chromium"]),
    }


async def run(args):
    mode = Mode("av1" if args.codec == "av1" else "h264-52", GAMES[args.game].height, 60, "balanced")
    async with hardware(args.lock, wait=args.wait):
        data = await pictures(args.game, mode)
    # The disposable VM is gone. Only software decoding from memory remains.
    return {"game": args.game, "codec": mode.codec, "height": mode.height, **await compare(mode, data)}


def main():
    private_process()
    logging.disable(logging.CRITICAL)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--lock", type=Path, required=True)
    p.add_argument("--wait", type=int, default=0)
    p.add_argument("--codec", choices=("av1", "h264"), default="av1")
    p.add_argument("--game", choices=GAMES, required=True)
    args = p.parse_args()
    if not 0 <= args.wait <= 900:
        p.error("Use a lock wait between 0 and 900 seconds")
    try:
        print(json.dumps(asyncio.run(bounded(run(args))), allow_nan=False))
        return 0
    except (host.Refused, Invalid) as exc:
        print(str(exc), file=sys.stderr)
    except (asyncio.CancelledError, KeyboardInterrupt):
        return 130
    except Exception as exc:
        print("Comparison failed", type(exc).__name__, file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
