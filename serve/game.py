"""Only the game driver knows what 'dash' means. All simulation and rendering run in the guest."""

import asyncio
import hashlib
import io
import logging
import time
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image

from .bundle import STATE, check_reply

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / ".build/game"
ASSETS = ("quay", "tide.frag", "quay.frag", "quay.atlas")
PPM_HEADER = b"P6\n1280 720\n255\n"
PPM_SIZE = len(PPM_HEADER) + 1280 * 720 * 3
DISPLAY_WAIT = 2.0
POWERS = tuple(range(10, 101, 5))
COMMANDS = ("status", "pulse", "dash", "jump", "patch", "reset-field")
# No implementation-specific process IDs in a portable test. Hardware restore also checks those below.
WORLD = ("actor", "tick", "field", "wind", "power", "outcome", "pulses")
SAME = (*WORLD, "rule", "leaks")
Changed = Callable[[], None]


def milliseconds(start: float) -> int:
    return round((time.monotonic() - start) * 1000)


def power_ok(p: object) -> bool:
    return type(p) is int and p in POWERS


def build_id(bundle=None):
    """Stable identity of everything shipped at boot, excluding the optional replacement rule."""
    digest = hashlib.sha256()
    root, files = (bundle.root, bundle.files) if bundle else (BUILD, ASSETS)
    for filename in files:
        digest.update(filename.encode() + b"\0")
        with (root / filename).open("rb") as f:
            digest.update(hashlib.file_digest(f, "sha256").digest())
    return digest.hexdigest()


def encode(raw: bytes) -> bytes:
    if len(raw) != PPM_SIZE or not raw.startswith(PPM_HEADER):
        raise ValueError("Unexpected monitor frame")
    # The game doubles each texel for the KMS monitor. Hash the full frame,
    # then transmit one sample per texel to the browser.
    pixels = memoryview(raw)[len(PPM_HEADER) :]
    with (
        Image.frombytes("RGB", (1280, 720), pixels) as source,
        source.resize((640, 360), Image.Resampling.NEAREST) as img,
        io.BytesIO() as buf,
    ):
        img.save(buf, format="JPEG", quality=90, subsampling=0)
        return buf.getvalue()


@dataclass(frozen=True)
class Frame:
    sha: str
    jpeg: bytes = field(repr=False)


@dataclass(frozen=True)
class Point:
    name: str
    state: dict
    first: Frame
    commands: tuple[tuple[str, int], ...]
    capture_ms: int
    build: str
    gpu_bytes: int = 0
    allocated: int = 0


def match(expected: dict, actual: dict, fields=SAME):
    for key in fields:
        if expected[key] != actual[key]:
            raise RuntimeError(f"Replay diverged at {key}. Expected {expected[key]}, got {actual[key]}")


class Game:
    """One live process. Keep commands and captures on the same serialization boundary."""

    def __init__(self, engine: Any, name: str, commands=()):
        self.engine = engine
        self.bundle = engine.bundle
        self.name = name
        self.commands = list(commands)
        self.lock = asyncio.Lock()
        self.state: dict = {}
        self.frame: Frame | None = None
        self.frames = 0
        self.ready_ms = 0
        self.busy = False
        self.dead = False
        self.changed: Changed = lambda: None
        self.sequence = 0
        self.build = ""
        self.broken = False
        self.timings: dict = {}

    async def final_screen(self, result):
        """Wait for the guest's last page, even when the input reply beats the scanout."""
        deadline = time.monotonic() + DISPLAY_WAIT
        marked = "display_crc32" in result
        expected = result.get("display_crc32")
        if marked or "display_crc32" in self.state:
            if type(expected) is not int or not 0 <= expected <= 0xFFFFFFFF:
                raise RuntimeError("Missing or invalid final display checksum")
        previous = None
        while True:
            raw = await self.engine.screen(self.name)
            if len(raw) != PPM_SIZE or not raw.startswith(PPM_HEADER):
                raise ValueError("Unexpected monitor frame")
            if marked:
                if zlib.crc32(memoryview(raw)[len(PPM_HEADER) :]) == expected:
                    return raw
            elif not self.engine.hardware or raw == previous:
                # Legacy kits lack a page marker. Require two stable hardware
                # reads. The software preview publishes a complete file atomically.
                return raw
            if time.monotonic() >= deadline:
                raise RuntimeError("The monitor did not reach the final game frame")
            previous = raw
            await asyncio.sleep(0.01 if marked else 0.04)

    async def refresh(self, *, final=None):
        raw = await self.engine.screen(self.name) if final is None else await self.final_screen(final)
        sha = hashlib.sha256(raw).hexdigest()
        if self.frame is None or sha != self.frame.sha:
            self.frame = Frame(sha, await asyncio.to_thread(encode, raw))
            self.frames += 1
            self.changed()

    async def initialize(self, point: Point | None = None):
        self.build = (
            point.build
            if point and self.engine.hardware
            else await asyncio.to_thread(build_id, self.bundle)
        )
        if point and self.build != point.build:
            raise RuntimeError("Local game changed during replay. Restart the software studio.")
        if point and self.engine.hardware:
            self.sequence = point.state["seq"]
        await self.act("status", stream=False)
        if point:
            match(point.state, self.state, STATE if self.bundle else SAME)
            if self.bundle and self.bundle.replay:
                match(point.state, self.state, ("variant",))
            if self.engine.hardware:
                match(point.state, self.state, ("nonce", "pid", "renderer"))
            if point.first.sha != self.frame.sha:
                raise RuntimeError("The restored display differs from the capture")
        return self

    async def act(self, op: str, power: int = 0, *, stream=True):
        if self.bundle:
            if not ((op == "move" and self.bundle.accepts(power)) or (op == "status" and power == 0)):
                raise ValueError("Invalid game button")
        elif op not in COMMANDS or (op == "dash" and not power_ok(power)) or (op != "dash" and power != 0):
            raise ValueError("Invalid game input")
        async with self.lock:
            if self.dead or self.broken:
                raise RuntimeError("Game unavailable. Restore its last verified start.")
            self.busy = True
            self.changed()
            self.sequence += 1
            start = time.monotonic()
            first = 0
            old_frames = self.frames
            try:
                # A separate request carries the input. Sample the virtual monitor
                # while the guest owns the clock. Backpressure drops pictures, never inputs.
                job = asyncio.create_task(self.engine.input(self.name, self.sequence, op, power))
                try:
                    if stream and op in ("dash", "jump", "pulse", "move"):
                        while not job.done():
                            then = time.monotonic()
                            await self.refresh()
                            if not first and self.frames > old_frames:
                                first = milliseconds(start)
                            await asyncio.wait(
                                [job], timeout=max(0.001, 1 / 24 - (time.monotonic() - then))
                            )
                    result = await job
                finally:
                    await asyncio.gather(job, return_exceptions=True)
                if result["seq"] != self.sequence or result["error"]:
                    raise RuntimeError(result["error"] or "Input sequence mismatch")
                if self.bundle:
                    check_reply(self.bundle, result, len(self.commands) + int(op == "move"), self.state)
                if op != "status":
                    self.commands.append((op, power))
                await self.refresh(final=result)
                self.state = result
                if op in ("dash", "pulse", "jump", "move"):
                    self.timings = {
                        "duration_ms": milliseconds(start),
                        "first_ms": first or milliseconds(start),
                        "frames": self.frames - old_frames,
                    }
                return self.state
            except BaseException:
                # An input may have reached the VM even when its response or monitor failed.
                # Never publish a point pairing old metadata with the new guest state.
                self.broken = True
                raise
            finally:
                self.busy = False
                self.changed()

    async def capture(self) -> Point:
        async with self.lock:
            if self.dead or self.broken or self.frame is None:
                raise RuntimeError("No live frame to capture")
            self.busy = True
            self.changed()
            try:
                t = time.monotonic()
                name, details = await self.engine.capture(self.name)
                return Point(
                    name,
                    dict(self.state),
                    self.frame,
                    tuple(self.commands),
                    milliseconds(t),
                    self.build,
                    details.get("virgl_bytes", 0),
                    details.get("allocated", 0),
                )
            finally:
                self.busy = False
                self.changed()

    async def close(self):
        async with self.lock:
            if not self.dead:
                await self.engine.remove(self.name)
                self.dead = True

    async def retire(self):
        """Detach a replaced game permanently. Worker errors cannot undo the replacement."""
        async with self.lock:
            if not self.dead:
                self.dead = True
                await self.engine.retired.abandon(self.name)

    def public(self):
        observable = STATE if self.bundle else (*WORLD, "rule")
        return {k: self.state[k] for k in observable if k in self.state} | {
            "busy": self.busy,
            "broken": self.broken,
            "frames": self.frames,
            "timings": self.timings,
            "sha": self.frame.sha if self.frame else None,
        }
