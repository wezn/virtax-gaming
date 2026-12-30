"""Only the game driver knows what 'dash' means. All simulation and rendering run in the guest."""

import asyncio
import hashlib
import io
import logging
import time
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, features

from . import pan
from .bundle import MONITOR, STATE, Move, check_reply

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / ".build/game"
ASSETS = ("quay", "tide.frag", "quay.frag", "quay.atlas")
PPM_HEADER = b"P6\n1280 720\n255\n"
PPM_SIZE = len(PPM_HEADER) + 1280 * 720 * 3
DISPLAY_WAIT = 2.0
SAMPLE_INTERVAL = 1 / 60
WEBP = features.check("webp")
SPRITE_PIXELS = 32 * 1024
# Keep the new edges of a scrolling picture small without requiring the
# browser to decode an unbounded chain of skipped pictures.
PAN_EDGE_PIXELS = 15_000
MAX_PAN_BASES = 8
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


def png(image: Image.Image) -> bytes:
    with io.BytesIO() as buf:
        image.save(buf, format="PNG", compress_level=1)
        return buf.getvalue()


def crop_bytes(image: Image.Image, *, strips=False) -> bytes:
    # In lossless mode WebP quality controls compression effort. Spend more
    # time on small sprites only. Big updates would miss a refresh this way.
    area = image.width * image.height
    if WEBP and 512 <= area <= (256 if strips else 96) * 1024:
        method, effort = (1, 30) if area <= SPRITE_PIXELS else (0, 80)
        with io.BytesIO() as buf:
            image.save(buf, format="WEBP", lossless=True, method=method, quality=effort)
            return buf.getvalue()
    return png(image)


def thumbnail(image: Image.Image) -> bytes:
    with image.resize((640, 360), Image.Resampling.NEAREST) as small, io.BytesIO() as buf:
        small.save(buf, format="JPEG", quality=90, subsampling=0)
        return buf.getvalue()


@dataclass(frozen=True)
class Region:
    """A crop relative to the verified turn or a named camera position within it."""

    base: str
    x: int
    y: int
    scale: int
    full: Image.Image
    pan: tuple[int, int] | None = None
    gap: tuple[int, int, int] | None = None
    origin: str | None = None

    @property
    def turn(self):
        return self.origin or self.base


@dataclass(frozen=True)
class Frame:
    sha: str
    poster: bytes = field(repr=False, compare=False)
    # Saved games and older clients only need the compact JPEG. Live browsers
    # receive every native pixel, including during an animation.
    lossless: bytes = field(default=b"", repr=False, compare=False)
    region: Region | None = field(default=None, repr=False, compare=False)

    @cached_property
    def jpeg(self):
        # Most animation poses never need a poster or a legacy socket.
        return thumbnail(self.region.full) if self.region else self.poster

    @cached_property
    def png_patch(self):
        if self.lossless.startswith(b"RIFF"):
            with Image.open(io.BytesIO(self.lossless)) as image:
                return png(image)
        return self.lossless

    @cached_property
    def complete(self):
        """Flatten a crop once for late viewers, saved starts and independent restores."""
        if self.region:
            return Frame(self.sha, self.jpeg, png(self.region.full))
        return self


def patch(image: Image.Image, difference: Image.Image, *, strips=False) -> tuple[bytes, int]:
    """Omit unchanged scenery and repeated texels only when reconstruction is exact."""
    w, h = image.size
    # Even a single puck can cross a detailed background. The small WebP
    # preset can also exploit the gaps between moving parts of a sprite.
    area = w * h
    if area >= 16 * 1024:
        r, g, b = difference.split()
        mask = ImageChops.lighter(r, ImageChops.lighter(g, b)).point([0] + [255] * 255)
        threshold = area // 4 if area > 1280 * 720 // 8 else area // 2
        if strips or (WEBP and area <= SPRITE_PIXELS):
            threshold = area // 8
        if mask.histogram()[0] > threshold:
            layer = Image.new("RGBA", image.size)
            layer.paste(image, mask=mask)
            image = layer
    # A gap can split on an odd pixel boundary. Keep each strip at 1:1.
    if not strips and w % 2 == h % 2 == 0:
        small = image.resize((w // 2, h // 2), Image.Resampling.NEAREST)
        restored = small.resize(image.size, Image.Resampling.NEAREST)
        if not ImageChops.difference(image, restored).getbbox(alpha_only=False):
            return crop_bytes(small), 2
    return crop_bytes(image, strips=strips), 1


def encode(raw: bytes, sha: str, base: tuple[str, Image.Image] | None, *, origin=None):
    if len(raw) != PPM_SIZE or not raw.startswith(PPM_HEADER):
        raise ValueError("Unexpected monitor frame")
    image = Image.frombytes("RGB", (1280, 720), memoryview(raw)[len(PPM_HEADER) :])
    if base:
        return delta_frame(image, sha, base, ppm=raw, origin=origin), image
    return Frame(sha, thumbnail(image), png(image)), image


def delta_frame(
    image: Image.Image, sha: str, base: tuple[str, Image.Image], *, ppm: bytes | None = None, origin=None
):
    """Encode a picture against a known reference without changing the game's shared frame."""
    offset = None
    difference = ImageChops.difference(image, base[1])
    rect = difference.getbbox()
    if rect and (rect[2] - rect[0]) * (rect[3] - rect[1]) > 1280 * 720 // 2:
        # Reconnecting sockets already have a decoded image. Only serialize
        # one again when searching for a camera movement.
        pixels, header = (ppm, len(PPM_HEADER)) if ppm is not None else (image.tobytes(), 0)
        guess = pan.predict(image, base[1], pixels, header, difference)
        if guess:
            difference.close()
            offset, difference = guess
            rect = difference.getbbox()
    with difference:
        # A blocked move may animate back to the starting pixels. A
        # one-pixel crop restores the base without resending the board.
        rect = rect or (0, 0, 1, 1)
        gap = pan.gap(difference, rect) if offset else None
        with pan.crop(image, rect, gap) as changed, pan.crop(difference, rect, gap) as delta:
            payload, scale = patch(changed, delta, strips=bool(gap))
        region = Region(base[0], rect[0], rect[1], scale, image, offset, gap, origin)
        return Frame(sha, b"", payload, region)


@dataclass(frozen=True)
class Point:
    name: str
    state: dict
    first: Frame
    commands: tuple[tuple[str, Move], ...]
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
        self._still: tuple[str, Image.Image] | None = None
        self._camera: tuple[str, Image.Image] | None = None
        self._pan_bases = 0
        self._pixels: Image.Image | None = None
        self.frames = 0
        self.ready_ms = 0
        self.busy = False
        self.dead = False
        self.changed: Changed = lambda: None
        self.sequence = 0
        self.build = ""
        self.broken = False
        self.timings: dict = {}

    async def final_screen(self, result, sampled=None):
        """Wait for the guest's last page, even when the input reply beats the scanout."""
        deadline = time.monotonic() + DISPLAY_WAIT
        marked = "display_crc32" in result
        expected = result.get("display_crc32")
        if marked or "display_crc32" in self.state:
            if type(expected) is not int or not 0 <= expected <= 0xFFFFFFFF:
                raise RuntimeError("Missing or invalid final display checksum")
            # The sampler can see the landing before the reply. Reuse only
            # the most recent page from this input, with the guest's marker.
            if (
                sampled is not None
                and len(sampled) == PPM_SIZE
                and sampled.startswith(PPM_HEADER)
                and zlib.crc32(memoryview(sampled)[len(PPM_HEADER) :]) == expected
            ):
                return sampled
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

    async def refresh(self, *, final=None, sampled=None):
        raw = (
            await self.engine.screen(self.name)
            if final is None
            else await self.final_screen(final, sampled)
        )

        def sample(previous, still, camera):
            # One monitor read is 2.6 MiB. Keep both hashing and compression
            # off the event loop when several players move at once.
            if sampled is not None and raw == sampled:
                return None
            sha = hashlib.sha256(raw).hexdigest()
            if previous is None or sha != previous.sha:
                if camera:
                    return encode(raw, sha, camera, origin=still[0])
                return encode(raw, sha, still)
            return None

        change = await asyncio.to_thread(sample, self.frame, self._still, self._camera)
        if change:
            self.frame, self._pixels = change
            self.frames += 1
        if final is not None:
            # A transient pose must never become the next move's reference.
            self._still = (self.frame.sha, self._pixels)
            self._camera = None
            self._pan_bases = 0
        elif change and self.frame.region and self.frame.region.pan and self._pan_bases < MAX_PAN_BASES:
            dx, dy = map(abs, self.frame.region.pan)
            if dx * MONITOR[1] + dy * MONITOR[0] >= PAN_EDGE_PIXELS:
                self._camera = (self.frame.sha, self._pixels)
                self._pan_bases += 1
        if change:
            self.changed()
        return raw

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
            if self.bundle and self.bundle.tap:
                match(point.state, self.state, ("window_size",))
            if self.bundle and self.bundle.replay:
                match(point.state, self.state, ("variant",))
            if self.engine.hardware:
                match(point.state, self.state, ("nonce", "pid", "renderer"))
            if point.first.sha != self.frame.sha:
                raise RuntimeError("The restored display differs from the capture")
        return self

    async def act(self, op: str, power: Move = 0, *, stream=True):
        wire_op, value = op, power
        if self.bundle:
            if op == "move" and self.bundle.accepts(power, self.state.get("window_size", MONITOR)):
                if isinstance(power, (tuple, list)):
                    # The runner's private request file has one integer slot.
                    # Keep the original window coordinates in the recorded route.
                    power = tuple(power)
                    x, y = power[:2]
                    wire_op, value = "tap", y * MONITOR[0] + x
                    if len(power) == 4:
                        x, y = power[2:]
                        wire_op = "drag"
                        value = (value * MONITOR[1] + y) * MONITOR[0] + x
            elif op != "status" or power != 0:
                raise ValueError("Invalid game input")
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
                job = asyncio.create_task(self.engine.input(self.name, self.sequence, wire_op, value))
                sampled = None
                try:
                    if stream and op in ("dash", "jump", "pulse", "move"):
                        due = start
                        while not job.done():
                            sampled = await self.refresh(sampled=sampled)
                            if not first and self.frames > old_frames:
                                first = milliseconds(start)
                            # A read can narrowly miss the first flip. Check
                            # again halfway through that interval, then keep
                            # the sampling clock independent of encode time.
                            now = time.monotonic()
                            early = not first and now - start < 2 * SAMPLE_INTERVAL
                            due = max(now, due + (SAMPLE_INTERVAL / 2 if early else SAMPLE_INTERVAL))
                            await asyncio.wait([job], timeout=due - now)
                    result = await job
                finally:
                    await asyncio.gather(job, return_exceptions=True)
                if result["seq"] != self.sequence or result["error"]:
                    raise RuntimeError(result["error"] or "Input sequence mismatch")
                if self.bundle:
                    check_reply(self.bundle, result, len(self.commands) + int(op == "move"), self.state)
                if op != "status":
                    self.commands.append((op, power))
                await self.refresh(final=result, sampled=sampled if self.frames > old_frames else None)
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
                frame = (
                    await asyncio.to_thread(lambda: self.frame.complete)
                    if self.frame.region
                    else self.frame
                )
                name, details = await self.engine.capture(self.name)
                return Point(
                    name,
                    dict(self.state),
                    frame,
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
        if self.bundle and self.bundle.tap:
            observable = (*observable, "window_size")
        return {k: self.state[k] for k in observable if k in self.state} | {
            "busy": self.busy,
            "broken": self.broken,
            "frames": self.frames,
            "timings": self.timings,
            "sha": self.frame.sha if self.frame else None,
        }
