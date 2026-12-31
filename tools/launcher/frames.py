"""Fly a fixed camera path in disposable VMs and explain the slow frames.

The game's own clock times every frame, so the encoder, network and browser are
not included. Video still flows at 60 fps, because the capture shares the VM.
"""

import argparse
import asyncio
import json
import random
import statistics
import struct
import tempfile
import time
from pathlib import Path

from tools import venus
from tools.launcher import compat
from tools.launcher.portable import Portable
from tools.launcher.vm_demo import check_idle
from tools.launcher.windows_vm import WindowsMachine

RECORD = struct.Struct("<IIIHH")
TEXTURES, TEXTURE = 24, 512 * 512 * 4
CASES = ("tour-x64", "tour-x86")
SAVES = "/opt/venus/launch/Saves"
# CPU time by thread name since boot, in clock ticks.
THREADS = r"""cat /proc/[0-9]*/task/[0-9]*/stat 2>/dev/null | sed -E 's/^[0-9]+ \((.*)\) (.*)$/\2 \1/' |
awk '{time = $12 + $13; for (i = 1; i < 51; ++i) $i = ""; gsub(/^ +/, ""); sum[$0] += time}
END {for (name in sum) if (sum[name]) print sum[name], name}'"""


def stage(name, folder):
    source = compat.FIXTURES / f"{name}.exe"
    if not source.is_file():
        raise SystemExit("Run bash tools/windows/fixtures/build.sh first")
    (folder / "Tour.exe").write_bytes(source.read_bytes())
    (folder / "Assets").mkdir()
    dice = random.Random(4731)
    with (folder / "Assets/tour.dat").open("wb") as file:
        for _ in range(TEXTURES):
            # Smooth blocks of color with some noise, like a real texture.
            tile = b"".join(dice.randbytes(3) + b"\xff" for _ in range(64))
            row = b"".join(tile[i : i + 4] * 8 for i in range(0, 256, 4))
            file.write((row * 512)[:TEXTURE])
    return Portable.parse({"exe": str(folder / "Tour.exe"), "include": ["Assets"]})


def parse(data):
    rows = [RECORD.unpack_from(data, i) for i in range(0, len(data), RECORD.size)]
    keys = ("interval", "work", "present")
    return [
        {**{k: v / 1000 for k, v in zip(keys, row, strict=False)}, "materials": row[3], "loads": row[4]}
        for row in rows
    ]


def summary(frames, slow=12.5):
    """Leave the frames out that read the picture back. They have no interval."""
    kept = [f for f in frames[1:] if f["interval"]]
    result = compat.frame_summary([f["interval"] for f in kept])
    causes = {"new material": [], "texture load": [], "both": [], "neither": []}
    for frame in kept:
        if frame["interval"] > slow:
            new, load = frame["materials"], frame["loads"]
            cause = (
                "both" if new and load else "new material" if new else "texture load" if load else "neither"
            )
            causes[cause].append(round(frame["interval"], 1))
    return result | {
        "work_median_ms": round(statistics.median(f["work"] for f in kept), 2),
        "present_median_ms": round(statistics.median(f["present"] for f in kept), 2),
        "slow_frames": {cause: sorted(times, reverse=True) for cause, times in causes.items() if times},
    }


async def watch(machine, done):
    """Pull 60 fps like a player would, without judging the picture."""
    direct = machine.worker.home / "machines" / machine.vm / "gamecast.sock"
    async with venus.video_pipe(machine.worker, machine.vm, direct if direct.is_socket() else None) as pipe:
        reader, requests = pipe
        requests.write(b"v" + bytes([60]))
        await requests.drain()
        screen = compat.Screen(reader, requests)
        try:
            while not done.is_set():
                await screen.frame()
        except (compat.Stopped, TimeoutError, OSError):
            if not done.is_set():
                await asyncio.sleep(0.2)
        finally:
            if isinstance(requests, venus.FrameRequests):
                requests.disconnect()


def threads(machine):
    lines = machine.worker.script(machine.vm, THREADS, "thread times", timeout=10).splitlines()
    return {name: int(ticks) for ticks, _, name in (line.partition(" ") for line in lines)}


async def fly(machine):
    """Play the whole path in a fresh VM. Return its frames, pictures and costs."""
    call = asyncio.to_thread
    start = time.monotonic()
    await call(machine.start_copy)
    await call(machine.check_copy)
    started = time.monotonic() - start
    before, usage = await call(threads, machine), await call(machine.usage)
    done = asyncio.Event()
    watching = asyncio.create_task(watch(machine, done))
    peak = 0
    try:
        async with asyncio.timeout(150):
            while await call(machine.running):
                last = await call(machine.usage)
                memory, available = map(int, last.split()[2:])
                peak = max(peak, (memory - available) >> 10)
                after = await call(threads, machine)
                await asyncio.sleep(2)
    finally:
        done.set()
        await asyncio.gather(watching, return_exceptions=True)
    logs = await call(machine.worker.script, machine.vm, compat.LOGS, "game logs")
    if "STAGE exit" not in logs:
        raise RuntimeError(compat.diagnose(logs, "The tour did not finish"))
    log = await call(machine.worker.read, machine.vm, f"{SAVES}/tour.log")
    pictures = await call(machine.worker.read, machine.vm, f"{SAVES}/tour.rgb")
    (busy, total, *_), (busy2, total2, *_) = (map(int, r.split()) for r in (usage, last))
    spent = {name: ticks - before.get(name, 0) for name, ticks in after.items()}
    top = sorted(spent.items(), key=lambda item: -item[1])[:10]
    return {
        "frames": parse(log),
        "pictures": pictures,
        "logs": logs,
        "metrics": {
            "start_s": round(started, 2),
            "guest_cpu_percent": round(100 * (busy2 - busy) / max(1, total2 - total)),
            "peak_memory_mib": peak,
            "thread_cpu_s": {name: ticks / 100 for name, ticks in top},
        },
    }


async def run(name, prepare=None):
    check_idle()
    with tempfile.TemporaryDirectory(prefix="tour-") as folder:
        machine = WindowsMachine(program=stage(name, Path(folder)))
        if prepare:
            prepare(machine)
        try:
            await asyncio.to_thread(machine.open)
            await asyncio.to_thread(machine.prepare)
            return await fly(machine)
        finally:
            await asyncio.to_thread(machine.close)


def difference(one, two):
    """Mean and largest channel difference between two sets of sampled pictures."""
    gaps = [abs(a - b) for a, b in zip(one, two, strict=True)]
    return round(statistics.fmean(gaps), 3), max(gaps)


async def main(args):
    rows, reference = [], {}
    for index in range(args.runs):
        for name in args.cases or CASES:
            flight = await run(name)
            pictures = reference.setdefault("pictures", flight["pictures"])
            row = {"name": name, "run": index + 1, **summary(flight["frames"]), **flight["metrics"]}
            row["picture_difference"] = difference(pictures, flight["pictures"])
            rows.append(row)
            print(json.dumps(row), flush=True)
            if args.out:
                args.out.write_text(json.dumps(rows, indent=1) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", nargs="*", metavar="case", help=", ".join(CASES))
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--out", type=Path, help="write the results as JSON")
    asyncio.run(main(parser.parse_args()))
