"""Check Windows games in real, disposable Virtax VMs, one stage at a time.

Each fixture is an original, offline program from tools/windows/fixtures. The
harness uses the library's import, boot, video, input and audio paths, without
a browser or an encoder. A result names the last stage that passed and why the
next one failed. Starting a process never counts as a playable game.
"""

import argparse
import array
import asyncio
import json
import os
import re
import statistics
import struct
import sys
import tempfile
import time
import zlib
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

from tools import slipstream, venus
from tools.launcher.portable import Portable
from tools.launcher.vm_demo import check_idle
from tools.launcher.windows_vm import WindowsMachine

FIXTURES = venus.ROOT / ".build/compat/fixtures"
STAGES = ("import", "boot", "window", "picture", "controls", "audio", "sustained", "exit", "relaunch")
COURSE = bytes((i * i * 7 + i * 13) % 120 for i in range(64))
WIDTH, HEIGHT, BLOCK = 1920, 1080, 32
FRAME = WIDTH * HEIGHT * 3 // 2
COLORS = (
    *((0, 0, 0), (255, 255, 255), (128, 128, 128), (255, 0, 0)),
    *((0, 255, 0), (0, 0, 255), (255, 128, 0), (0, 255, 255)),
    *((51, 153, 255), (51, 153, 255)),  # The backend's own shader or blit.
)

# Read only our program's own output and the loader's diagnostics.
LOGS = """cd /opt/venus
for name in program.log game/probe.log app.log; do
    if test -s "$name"; then echo "== $name"; tail -c 6000 "$name"; fi
done"""


@dataclass(frozen=True)
class Case:
    name: str
    api: str
    arch: str
    # A negative control passes only when it stops here with this text.
    stops: str = ""
    says: str = ""
    program: str = ""
    include: tuple = ("Assets",)
    # Replace bytes once to break a known-good fixture in one specific way.
    damage: tuple = ()


CASES = {
    case.name: case
    for case in (
        Case("d3d11-x64", "Direct3D 11", "x64"),
        Case("d3d11-x86", "Direct3D 11", "x86"),
        Case("d3d10-x64", "Direct3D 10", "x64"),
        Case("d3d9-x64", "Direct3D 9", "x64"),
        Case("d3d9-x86", "Direct3D 9", "x86"),
        Case("d3d8-x86", "Direct3D 8", "x86"),
        Case("ddraw-x86", "DirectDraw 7", "x86"),
        Case("opengl-x64", "OpenGL 3.3", "x64"),
        Case("opengl-x86", "OpenGL 3.3", "x86"),
        Case("d3d12-x64", "Direct3D 12", "x64"),
        Case("d3d12-vsync-x64", "Direct3D 12 with vertical sync", "x64"),
        Case("d3d11-vsync-x64", "Direct3D 11 with vertical sync", "x64"),
        Case("d3d9-vsync-x86", "Direct3D 9 with vertical sync", "x86"),
        Case("opengl-vsync-x64", "OpenGL 3.3 with vertical sync", "x64"),
        Case(
            "missing-assets",
            "Direct3D 11",
            "x64",
            stops="window",
            says="course.dat is missing",
            program="d3d11-x64",
            include=(),
        ),
        Case(
            "missing-library",
            "Direct3D 11",
            "x64",
            stops="window",
            says="Missing Windows library",
            program="d3d11-x64",
            damage=(b"DSOUND.dll", b"ABSENT.dll"),
        ),
        # An ARM64 machine type is valid Windows, but not an x86 game.
        Case(
            "wrong-machine",
            "Direct3D 11",
            "ARM64",
            stops="window",
            says="cannot run this executable format",
            program="d3d11-x64",
            damage=(b"PE\0\0\x64\x86", b"PE\0\0\x64\xaa"),
        ),
    )
}


@dataclass
class Result:
    case: Case
    passed: list = field(default_factory=list)
    failed: str = ""
    detail: str = ""
    logs: str = ""
    frame: bytes | None = None
    metrics: dict = field(default_factory=dict)

    @property
    def ok(self):
        if self.case.stops:
            return self.failed == self.case.stops and self.case.says in self.detail
        return not self.failed and self.passed == list(STAGES)

    def row(self):
        return {
            "name": self.case.name,
            "api": self.case.api,
            "arch": self.case.arch,
            "ok": self.ok,
            "passed": self.passed,
            "failed": self.failed,
            "detail": self.detail,
            **self.metrics,
        }


class Stopped(RuntimeError):
    """A stage did not finish. The message is safe to show in a report."""


def diagnose(logs, error=""):
    """Prefer the game's own reason, then the loader's, then the harness error."""
    patterns = (
        (r"^FAIL (.+?)\r?$", "{}"),
        (r"unimplemented function (\S+?),", "Wine does not implement {}"),
        (r"import_dll Library (\S+) \(which is needed by", "Missing Windows library {}"),
        (r"(Bad EXE format|Application could not be started)", "Wine cannot run this executable format"),
        (r"^(The game did not display a window)$", "{}"),
    )
    for pattern, message in patterns:
        if found := re.search(pattern, logs, re.MULTILINE):
            return message.format(found[1])
    lines = str(error).strip().splitlines() or ["No diagnostic output"]
    if stages := re.findall(r"^STAGE (\S+)", logs, re.MULTILINE):
        lines[-1] += f" (last game stage {stages[-1]})"
    return lines[-1][:300]


def rgb(frame, x, y):
    """One pixel of limited-range BT.601 NV12, matching the relay's conversion."""
    luma = (frame[y * WIDTH + x] - 16) * 255 / 219
    at = WIDTH * HEIGHT + y // 2 * WIDTH + x // 2 * 2
    u, v = (frame[at] - 128) * 255 / 224, (frame[at + 1] - 128) * 255 / 224
    values = (luma + 1.402 * v, luma - 0.344136 * u - 0.714136 * v, luma + 1.772 * u)
    return tuple(min(255, max(0, round(value))) for value in values)


def blocks(frame):
    return [rgb(frame, i * BLOCK + BLOCK // 2, BLOCK // 2) for i in range(22)]


def png(frame, step=4):
    """A reduced copy of one frame, to see what a game drew instead."""
    rows = b"".join(
        b"\0" + bytes(c for x in range(0, WIDTH, step) for c in rgb(frame, x, y))
        for y in range(0, HEIGHT, step)
    )
    size = struct.pack(">IIBBBBB", WIDTH // step, HEIGHT // step, 8, 2, 0, 0, 0)
    parts = ((b"IHDR", size), (b"IDAT", zlib.compress(rows)), (b"IEND", b""))
    return b"\x89PNG\r\n\x1a\n" + b"".join(
        struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        for kind, data in parts
    )


def colors_match(cells):
    return all(
        abs(actual - wanted) <= 6
        for cell, color in zip(cells[12:22], COLORS, strict=True)
        for actual, wanted in zip(cell, color, strict=True)
    )


def lamps(cells):
    return tuple(cell[1] > 128 for cell in cells[:4])


def serial(cells):
    return sum((cell[1] > 128) << i for i, cell in enumerate(cells[4:12]))


def frame_summary(times):
    """Frame times in ms. The 1% low is the mean rate of the slowest 1% of frames."""
    if not times:
        return {}
    ordered = sorted(times)
    slow = ordered[-max(1, len(ordered) // 100) :]
    return {
        "frames": len(ordered),
        "median_ms": round(statistics.median(ordered), 2),
        "p99_ms": round(ordered[min(len(ordered) - 1, len(ordered) * 99 // 100)], 2),
        "max_ms": round(ordered[-1], 2),
        "low_1_fps": round(1000 / statistics.fmean(slow), 1),
        "over_25_ms": sum(t > 25 for t in ordered),
    }


class Screen:
    """Raw frames straight from the guest relay, one credit at a time."""

    def __init__(self, reader, requests):
        self.reader, self.requests = reader, requests
        self.buffer = bytearray(FRAME)
        # The last frame of a failed check, for the private logs.
        self.stuck = None

    def receive(self):
        view = memoryview(self.buffer)
        while view:
            count = self.reader.recv_into(view)
            if not count:
                raise Stopped("The guest closed its video stream")
            view = view[count:]
        return bytes(self.buffer)

    async def frame(self):
        self.requests.write(b"f")
        await self.requests.drain()
        # A blocked read ends when the VM or its socket closes.
        async with asyncio.timeout(8):
            return await asyncio.to_thread(self.receive)

    async def until(self, accept, seconds, message):
        end = time.monotonic() + seconds
        while True:
            frame = await self.frame()
            if accept(blocks(frame)):
                return frame
            if time.monotonic() > end:
                self.stuck = frame
                raise Stopped(message)


class Speaker:
    """Drain the guest's PCM and keep the loudest recent sample."""

    def __init__(self, stream):
        self.stream = stream
        self.peak = 0

    async def listen(self):
        rest = b""
        while data := await self.stream.read(9600):
            data = rest + data
            whole = len(data) // 2 * 2
            rest = data[whole:]
            samples = array.array("h", data[:whole])
            if samples:
                self.peak = max(self.peak, max(samples), -min(samples))


async def controls(screen, keys):
    async def wait(index, value, message):
        await screen.until(lambda cells: lamps(cells)[index] == value, 4, message)

    async def send(call, *args):
        call(*args)
        await keys.writer.drain()

    # A click gives a new window focus. Leave it in the state it started in.
    await send(keys.motion, False, WIDTH // 2, HEIGHT // 2)
    await send(keys.switch, "key", keys.keys["Space"], 1)
    await wait(0, True, "Space did not reach the game window")
    await wait(1, True, "Space did not reach DirectInput")
    await send(keys.switch, "key", keys.keys["Space"], 0)
    await wait(0, False, "The game window missed the release of Space")
    await wait(1, False, "DirectInput missed the release of Space")
    await send(keys.motion, True, 7, 3)
    await wait(2, True, "Raw mouse movement did not reach the game")
    await send(keys.switch, "button", 1, 1)
    await send(keys.switch, "button", 1, 0)
    await wait(3, True, "The mouse click did not reach the game")


async def hits(keys, speaker, count=3):
    """Each click after a silence must be heard. Return the delays in ms."""
    delays = []
    for _ in range(count):
        for _ in range(12):
            speaker.peak = 0
            await asyncio.sleep(0.3)
            if speaker.peak < 500:
                break
        start = time.monotonic()
        keys.switch("button", 1, 1)
        keys.switch("button", 1, 0)
        await keys.writer.drain()
        while speaker.peak <= 4000:
            if time.monotonic() - start > 3:
                raise Stopped(f"A hit after silence made no sound (heard {len(delays)} of {count})")
            await asyncio.sleep(0.005)
        delays.append(round((time.monotonic() - start) * 1000))
    return delays


async def response(screen, keys, count=10):
    """Milliseconds from a key to the first picture that shows it, with the link to the guest."""
    delays = []
    for i in range(count * 2):
        # Do not start in step with the game's frames.
        await asyncio.sleep(0.05 + i * 0.0037)
        await screen.frame()
        down = i % 2 == 0
        start = time.monotonic()
        keys.switch("key", keys.keys["Space"], int(down))
        await keys.writer.drain()
        await screen.until(lambda cells, down=down: lamps(cells)[0] == down, 4, "Space was lost")
        delays.append((time.monotonic() - start) * 1000)
    return round(statistics.median(delays)), round(max(delays))


async def sustain(machine, screen, seconds):
    """Watch the stream without judging delivery. The game logs its own frames."""
    before = await asyncio.to_thread(machine.usage)
    seen, last, longest = 0, None, 0.0
    end = time.monotonic() + seconds
    changed = time.monotonic()
    while (now := time.monotonic()) < end:
        cells = blocks(await screen.frame())
        if not colors_match(cells):
            raise Stopped("The picture was damaged during play")
        if (current := serial(cells)) != last:
            longest = max(longest, now - changed)
            seen, last, changed = seen + 1, current, now
    if time.monotonic() - changed > 1 or seen < seconds * 20:
        raise Stopped(f"Only {seen} different frames arrived in {seconds} s")
    after = await asyncio.to_thread(machine.usage)
    (busy, total, *_), (busy2, total2, memory, available) = (map(int, r.split()) for r in (before, after))
    return {
        "guest_cpu_percent": round(100 * (busy2 - busy) / max(1, total2 - total)),
        "guest_memory_mib": (memory - available) >> 10,
        "delivered_fps": round(seen / seconds, 1),
        "longest_delivery_gap_ms": round(longest * 1000),
    }


async def leave(machine, keys):
    keys.switch("key", keys.keys["Escape"], 1)
    keys.switch("key", keys.keys["Escape"], 0)
    await keys.writer.drain()
    for _ in range(50):
        if not await asyncio.to_thread(machine.running):
            break
        await asyncio.sleep(0.2)
    else:
        raise Stopped("The game did not exit after Escape")
    logs = await asyncio.to_thread(machine.worker.script, machine.vm, LOGS, "game logs")
    if not re.search(r"^STAGE exit", logs, re.MULTILINE):
        raise Stopped(diagnose(logs, "It ended without a clean exit"))
    saved = await asyncio.to_thread(machine.worker.read, machine.vm, "/opt/venus/launch/Saves/run.log")
    # The first interval includes opening the window and device.
    return [value / 1000 for value in array.array("I", saved)][1:]


async def session(machine, result, seconds):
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
        keys, speaker = venus.GuestControls(link.stdin), Speaker(link.stdout)
        screen = Screen(reader, requests)
        listening = asyncio.create_task(speaker.listen())
        try:
            first = await screen.until(colors_match, 12, "The colors or shader patch are wrong")
            start = serial(blocks(first))
            await screen.until(lambda cells: serial(cells) != start, 3, "The picture is frozen")
            result.passed.append("picture")
            result.failed = "controls"
            speaker.peak = 0
            await controls(screen, keys)
            result.passed.append("controls")
            result.failed = "audio"
            for _ in range(30):
                if speaker.peak > 4000:
                    break
                await screen.frame()
                await asyncio.sleep(0.05)
            else:
                raise Stopped(f"The hit sound peaked at {speaker.peak} of 32767")
            result.metrics["sound_ms"] = await hits(keys, speaker)
            result.metrics["input_ms"] = await response(screen, keys)
            result.passed.append("audio")
            result.failed = "sustained"
            result.metrics |= await sustain(machine, screen, seconds)
            result.passed.append("sustained")
            result.failed = "exit"
            result.metrics |= frame_summary(await leave(machine, keys))
            result.passed.append("exit")
        finally:
            result.frame = screen.stuck
            listening.cancel()
            await asyncio.gather(listening, return_exceptions=True)
            if isinstance(requests, venus.FrameRequests):
                requests.disconnect()


async def boot(machine, result, stage):
    result.failed = "boot"
    start = time.monotonic()
    await asyncio.to_thread(machine.start_copy)
    if "boot" not in result.passed:
        result.passed.append("boot")
    result.failed = stage
    await asyncio.to_thread(machine.check_copy)
    result.metrics["relaunch_s" if stage == "relaunch" else "start_s"] = round(time.monotonic() - start, 2)


async def attempt(machine, case, seconds):
    result = Result(case, failed="import")
    try:
        await asyncio.to_thread(machine.open)
        await asyncio.to_thread(machine.prepare)
        result.passed.append("import")
        await boot(machine, result, "window")
        result.passed.append("window")
        result.failed = "picture"
        await session(machine, result, seconds)
        await asyncio.to_thread(machine.discard)
        # A fresh copy must not contain the save the first one just wrote.
        await boot(machine, result, "relaunch")
        result.passed.append("relaunch")
        result.failed = ""
    except Exception as error:
        logs = ""
        if machine.vm:
            with suppress(Exception):
                logs = await asyncio.to_thread(machine.worker.script, machine.vm, LOGS, "game logs")
        result.logs = logs
        result.detail = diagnose(logs, error or type(error).__name__)
    return result


def stage_files(case, folder, fixtures=FIXTURES):
    source = fixtures / ((case.program or case.name) + ".exe")
    if not source.is_file():
        raise SystemExit("Run bash tools/windows/fixtures/build.sh first")
    exe = folder / "Course.exe"
    program = source.read_bytes()
    if case.damage:
        before, after = case.damage
        if program.count(before) != 1:
            raise SystemExit(f"{source.name} has no single {before!r}. Rebuild the fixtures")
        program = program.replace(before, after)
    exe.write_bytes(program)
    (folder / "Assets").mkdir()
    (folder / "Assets/course.dat").write_bytes(COURSE)
    (folder / "excluded.txt").write_text("This neighbour must stay on the host.")
    return Portable.parse({"exe": str(exe), "include": list(case.include)})


async def run(case, seconds):
    check_idle()
    with tempfile.TemporaryDirectory(prefix="compat-") as folder:
        machine = WindowsMachine(program=stage_files(case, Path(folder)))
        try:
            return await attempt(machine, case, seconds)
        finally:
            await asyncio.to_thread(machine.close)


def table(rows):
    lines = ["| Game | API | Passed through | Result |", "| --- | --- | --- | --- |"]
    for row in rows:
        reached = row["passed"][-1] if row["passed"] else "none"
        text = "Works" if row["ok"] and not row["failed"] else row["detail"].replace("|", "\\|")
        if row["ok"] and row["failed"]:
            text = "Stops as expected. " + text
        elif row["failed"]:
            text = f"**{row['failed']}** {text}"
        lines.append(f"| {row['name']} | {row['api']} {row['arch']} | {reached} | {text} |")
    return "\n".join(lines)


async def main(args):
    if unknown := set(args.cases) - set(CASES):
        raise SystemExit("Unknown case: " + ", ".join(sorted(unknown)))
    rows = []
    for name in args.cases or CASES:
        result = await run(CASES[name], args.seconds)
        rows.append(result.row())
        print(json.dumps(rows[-1]), flush=True)
        if args.logs and result.logs:
            args.logs.mkdir(mode=0o700, parents=True, exist_ok=True)
            (args.logs / f"{name}.txt").write_text(result.logs)
            if result.frame:
                (args.logs / f"{name}.png").write_bytes(png(result.frame))
    if args.out:
        args.out.write_text(json.dumps(rows, indent=1) + "\n")
    print(table(rows))
    return int(not all(row["ok"] for row in rows))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("cases", nargs="*", metavar="case", help="default: every fixture")
    parser.add_argument("--seconds", type=int, default=10, help="sustained play per game")
    parser.add_argument("--out", type=Path, help="write the results as JSON")
    parser.add_argument("--logs", type=Path, help="keep guest logs of failed games in this directory")
    os.umask(0o077)
    sys.exit(asyncio.run(main(parser.parse_args())))
