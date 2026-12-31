"""Open one of your own offline Windows games in a disposable VM and show how far it gets.

The game's own rules are unknown here, so this never claims that it is playable.
It reports the last stage reached and measurements, and writes snapshots for you
to judge. Keep them private. The options match a "windows" entry of the library.
"""

import argparse
import asyncio
import hashlib
import json
import time
from contextlib import suppress
from pathlib import Path

from tools import gamecast, slipstream, venus
from tools.launcher import compat
from tools.launcher.portable import Portable
from tools.launcher.vm_demo import check_idle
from tools.launcher.windows_vm import WindowsMachine


def steps(text):
    """Parse 3:Enter,5:KeyW*2,8:click,9:shot into (seconds, action, held seconds)."""
    found = []
    for item in filter(None, text.split(",")):
        at, _, action = item.partition(":")
        name, _, held = action.partition("*")
        if name not in ("click", "shot") and name not in gamecast.KEYS:
            raise argparse.ArgumentTypeError(f"Unknown action {name!r}")
        found.append((float(at), name, float(held or 0.1)))
    return sorted(found)


def grid(frame):
    """Sampled brightness, enough to tell a flat screen from a picture."""
    width, height = compat.WIDTH, compat.HEIGHT
    return [frame[y * width + x] for y in range(20, height, 40) for x in range(20, width, 40)]


class Watcher:
    """Follow the stream like a player would, at up to 60 fps."""

    def __init__(self, screen):
        self.screen = screen
        self.last = None
        self.digest = None
        self.frames = self.changes = self.gap = 0
        self.changed = time.monotonic()
        self.drawn = False

    async def follow(self):
        while True:
            self.last = await self.screen.frame()
            now = time.monotonic()
            self.frames += 1
            digest = hashlib.blake2b(self.last, digest_size=8).digest()
            if digest != self.digest:
                self.gap = max(self.gap, now - self.changed)
                self.digest, self.changed = digest, now
                self.changes += 1
                self.drawn |= len(set(grid(self.last))) >= 12


async def act(keys, name, held):
    if name == "click":
        keys.switch("button", 1, 1)
        await keys.writer.drain()
        await asyncio.sleep(held)
        keys.switch("button", 1, 0)
    else:
        keys.switch("key", keys.keys[name], 1)
        await keys.writer.drain()
        await asyncio.sleep(held)
        keys.switch("key", keys.keys[name], 0)
    await keys.writer.drain()


async def play(machine, script, seconds, shots, result):
    direct = machine.worker.home / "machines" / machine.vm / "gamecast.sock"
    async with (
        venus.video_pipe(machine.worker, machine.vm, direct if direct.is_socket() else None) as pipe,
        slipstream.tunnel(machine.worker, machine.vm) as link,
    ):
        reader, requests = pipe
        requests.write(b"v" + bytes([60]))
        await requests.drain()
        link.stdin.write(b"a")
        await link.stdin.drain()
        keys, speaker = venus.GuestControls(link.stdin), compat.Speaker(link.stdout)
        watcher = Watcher(compat.Screen(reader, requests))
        tasks = [asyncio.create_task(speaker.listen()), asyncio.create_task(watcher.follow())]
        start = time.monotonic()
        before = await asyncio.to_thread(machine.usage)
        try:
            for at, name, held in [*script, (seconds, "shot", 0)]:
                while (left := start + at - time.monotonic()) > 0:
                    await asyncio.sleep(min(left, 1))
                    if tasks[1].done() or not await asyncio.to_thread(machine.running):
                        raise compat.Stopped("The game ended")
                if name != "shot":
                    await act(keys, name, held)
                elif shots and watcher.last:
                    path = shots / f"{at:g}s.png"
                    path.write_bytes(await asyncio.to_thread(compat.png, watcher.last, 2))
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if isinstance(requests, venus.FrameRequests):
                requests.disconnect()
            spent = time.monotonic() - start
            result |= {
                "picture": watcher.drawn,
                "seconds": round(spent, 1),
                "changed_fps": round(watcher.changes / spent, 1),
                "longest_still_ms": round(watcher.gap * 1000),
                "sound_peak": speaker.peak,
            }
        after = await asyncio.to_thread(machine.usage)
        (busy, total, *_), (busy2, total2, memory, available) = (
            map(int, r.split()) for r in (before, after)
        )
        result |= {
            "guest_cpu_percent": round(100 * (busy2 - busy) / max(1, total2 - total)),
            "guest_memory_mib": (memory - available) >> 10,
        }


async def run(program, script, seconds, shots):
    check_idle()
    machine, result, logs = WindowsMachine(program=program), {"stage": "import"}, ""
    call = asyncio.to_thread
    try:
        start = time.monotonic()
        await call(machine.open)
        await call(machine.prepare)
        result |= {"stage": "boot", "prepare_s": round(time.monotonic() - start, 1)}
        start = time.monotonic()
        await call(machine.start_copy)
        await call(machine.check_copy)
        result |= {"stage": "window", "start_s": round(time.monotonic() - start, 1)}
        await play(machine, script, seconds, shots, result)
        result["stage"] = "finished"
    except Exception as error:
        result["error"] = str(error).splitlines()[0][:200] if str(error) else type(error).__name__
    finally:
        if machine.vm:
            with suppress(Exception):
                logs = await call(machine.worker.script, machine.vm, compat.LOGS, "game logs")
        await call(machine.close)
    if "error" in result:
        result["error"] = compat.diagnose(logs, result["error"])
    return result, logs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("exe", type=Path)
    parser.add_argument("--include", nargs="*", default=[], help="neighbouring files and folders")
    parser.add_argument("--seconds", type=float, default=20)
    parser.add_argument(
        "--steps",
        type=steps,
        default=[],
        help="actions by time, such as 3:Enter,5:KeyW*2,8:click,9:shot",
    )
    parser.add_argument("--out", type=Path, help="private directory for snapshots and logs")
    args = parser.parse_args()
    if args.out:
        args.out.mkdir(mode=0o700, parents=True, exist_ok=True)
    program = Portable.parse({"exe": str(args.exe.resolve()), "include": args.include})
    result, logs = asyncio.run(run(program, args.steps, args.seconds, args.out))
    if args.out:
        (args.out / "guest.log").write_text(logs)
    print(json.dumps(result))
    return int(result["stage"] != "finished")


if __name__ == "__main__":
    raise SystemExit(main())
