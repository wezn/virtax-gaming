"""Check the first picture of a warmed desktop encoder against actual render times."""

import argparse
import asyncio
import contextlib
import time
from pathlib import Path

from tools.launcher import capacity_host, desktop_video
from tools.launcher.desktop_probe import compare, measure
from tools.launcher.desktop_probe import host as lab

SIZE = 1920, 1080


def relative_times(markers, renders, windows):
    """A first picture can legitimately be a fraction of a tick older than SIGCONT."""
    rows = []
    for (serial, _), (ready, resumed, first) in zip(markers, windows, strict=True):
        if not any(ready < at < resumed for at in renders.values()):
            raise ValueError("The scene did not move while the encoder was paused")
        rows.append(
            (round(renders[serial] - resumed, 1), round(first - resumed, 1), renders[serial] <= ready)
        )
    return rows


async def check(folder, fps, cycles):
    codec = "av1-10"
    keys, windows = [], []

    def clock():
        return time.monotonic() * 1000

    async with measure.scene(folder, SIZE[1], 150) as (_, _, renders):
        for i in range(cycles):
            video = desktop_video.DesktopVideo()
            try:
                await video.prepare(size=SIZE, codec=codec, fps=fps, quality="balanced")
                if video.key is None:
                    raise RuntimeError("No standby encoder")
                ready = clock()
                await asyncio.sleep(0.105 + 0.047 * (i % 5))
                resumed = clock()
                async with contextlib.aclosing(video.resume(codec)) as stream:
                    keys.append(await anext(stream))
                    windows.append((ready, resumed, clock()))
            finally:
                await video.close()

    # Each packet is an independent AV1 picture. Decode them together and
    # read the original render IDs instead of trusting fresh filter timestamps.
    path = folder / "keys.ivf"
    measure.save_clip(path, keys, SIZE, fps)
    return relative_times(compare.read_markers(path, cycles), renders, windows)


def cli():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", type=Path, required=True)
    parser.add_argument("--wait", type=int, default=0, choices=range(901), metavar="SECONDS")
    parser.add_argument("--fps", type=int, choices=(60, 90, 120), default=120)
    parser.add_argument("--cycles", type=int, choices=range(1, 21), default=10, metavar="1..20")
    parser.add_argument("--tempest", action="store_true")
    args = parser.parse_args()
    try:
        with lab.trial(args.lock, wait=args.wait, tempest=args.tempest) as (folder, _):
            rows = asyncio.run(lab.bounded(check(folder, args.fps, args.cycles), 55))
    except* capacity_host.Refused:
        parser.exit(75, "Yielding to another session or host load\n")
    print("Render and first packet relative to resume (ms), picture predates pause")
    for row in rows:
        print(*row)
    if any(stale for _, _, stale in rows):
        parser.exit(1, "A pre-pause picture reached the viewer\n")


if __name__ == "__main__":
    cli()
