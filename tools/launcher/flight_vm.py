"""An offline Slipstream VM, with a clean VirGL checkpoint for repeat plays."""

import asyncio
import logging
import socket
import struct
from contextlib import AsyncExitStack, ExitStack
from functools import partial

from tools import gamecast, slipstream
from tools.launcher import avc, community, flight_cache, flight_save, flight_shared
from tools.launcher.live_video import LiveVideo, after_opening
from tools.launcher.quality import AV1, AV1_DEEP, STREAMS, scaled_rate
from tools.launcher.usage import READ_USAGE
from tools.launcher.worker import flight_worker

SIZE = slipstream.LIBRARY_SIZE
HEADER = slipstream.LIBRARY_HEADER
PICTURE = slipstream.LIBRARY_PICTURE
FAST_AVC_HEIGHT = 720
KEYS = {
    "KeyA": 1,
    "ArrowLeft": 1,
    "KeyD": 2,
    "ArrowRight": 2,
    "KeyW": 4,
    "ArrowUp": 4,
    "KeyS": 8,
    "ArrowDown": 8,
    "Space": 16,
    "KeyR": 32,
}
# Browser key sequence, gate results, simulation milliseconds, gates passed,
# speed, controls and flash. The matching picture follows this 16-byte header.
HUD = struct.Struct("<IIIBBBB")


class Controls:
    """Send the complete held-key mask to the game, including after a release."""

    def __init__(self, writer):
        self.writer = writer
        self.held = set()
        self.hz = 60

    def set_rate(self, fps):
        # Keep the original simulation at least at 60 Hz even if capture
        # is at 30. Send a separate record, never a synthetic key event.
        hz = max(60, fps)
        if hz != self.hz:
            self.writer.write(struct.pack("<II", hz, 0x80000000))
            self.hz = hz

    def event(self, data):
        sequence = 0
        match data:
            case ["key", str(code), bool(down), *extra] if code in KEYS:
                if extra:
                    if len(extra) != 1 or type(extra[0]) is not int or not 0 < extra[0] <= 0xFFFFFFFF:
                        return
                    sequence = extra[0]
                if (code in self.held) == down:
                    return
                (self.held.add if down else self.held.remove)(code)
                restart = down and code == "KeyR"
            case ["release"]:
                self.held.clear()
                restart = False
            case _:
                return
        mask = 32 if restart else 0
        for key in self.held:
            if key != "KeyR":
                mask |= KEYS[key]
        if self.writer.transport.get_write_buffer_size() > 65536:
            raise ConnectionError("Flight stopped accepting input")
        self.writer.write(struct.pack("<II", sequence, mask))

    def close(self):
        # Each new connection in the guest starts with no keys held.
        self.held.clear()


def encoding(codec, fps, bitrate, **kwargs):
    if codec not in AV1:
        if fps > 60:
            # The whole canyon moves in every frame. A software H.264 decoder
            # reaches only about 110 fps at 1080p, at any bitrate or preset.
            kwargs["height"] = min(kwargs.get("height") or SIZE[1], FAST_AVC_HEIGHT)
        args = avc.encoder_args(fps, SIZE, bitrate, pixel_format="nv12", **kwargs)
        return args, avc.access_units
    args = gamecast.av1(
        fps, "nv12", size=SIZE, bitrate=bitrate, fast=fps > 60, deep=codec == AV1_DEEP, **kwargs
    )
    return args, gamecast.ivf_frames


class FlightState:
    """Pair the game HUD with the exact scanout, even if the viewer skips frames."""

    def __init__(self, on_found=None):
        self.changed = asyncio.Event()
        self.started = asyncio.Event()
        self.history = {}
        self.on_picture = None
        # Only a game with weather reports the variants it had to compile.
        self.on_found = on_found
        self.found = 0

    async def receive(self, link):
        while row := await link.stdout.readline():
            numbers = [int(x) for x in row.split()]
            if self.on_found:
                _, found, _, _ = numbers[10:]
                if flight_shared.STORE.bits(found) & ~self.found:
                    self.found |= found
                    self.on_found(self.found)
            frame, ack, gates, _, speed, playing, keys, flash, hits, ms = numbers[:10]
            self.history[frame] = HUD.pack(
                ack,
                hits,
                ms,
                gates,
                speed,
                (playing << 6) | keys,
                1 if flash > 25 else 2 if flash < -25 else 0,
            )
            if len(self.history) > 64:
                del self.history[next(iter(self.history))]
            if playing:
                self.started.set()
            self.changed.set()
        raise ConnectionError("Flight ended")

    async def for_frame(self, frame):
        if frame not in self.history:
            # The display may lead the control tunnel. Wait for the next
            # guest report instead of showing input before it is visible.
            self.changed.clear()
            await self.changed.wait()
        return self.history.get(frame)


class FlightVideo:
    """One scanout buffer and one outstanding encode. Never queue old monitor images."""

    def __init__(self):
        self.stack = AsyncExitStack()
        self.key = None
        self.opening = None

    async def close(self):
        self.key = None
        self.opening = None
        await self.stack.aclose()

    async def start(self, fps, args, parser, *, warm=False):
        reader, self.writer = socket.socketpair()
        self.stack.enter_context(self.writer)
        self.writer.setblocking(False)
        raw = f"""ffmpeg -nostdin -loglevel error -f rawvideo -pixel_format nv12
            -video_size {SIZE[0]}x{SIZE[1]} -framerate {fps} -probesize 32 -analyzeduration 0 -i pipe:0
            -filter_threads 2 -colorspace smpte170m -color_range tv
            -color_primaries bt709 -color_trc iec61966-2-1""".split()
        prime = ["-force_key_frames", "expr:eq(n,1)", "-forced-idr", "1"] if warm else []
        with reader:
            self.process = await self.stack.enter_async_context(
                slipstream.process(*raw, *prime, *args, stdin=reader)
            )
        self.packets = parser(self.process.stdout)

    async def prepare(
        self, screen, *, fps, codec, quality, scaled=None, opening=False, allow_restore=False
    ):
        await self.close()
        if opening and (
            len(screen) != PICTURE or not screen.startswith(HEADER) or slipstream.library_serial(screen)
        ):
            raise ValueError("Expected Slipstream's initial scanout")
        bitrate = scaled_rate(scaled, fps) if scaled else STREAMS[SIZE[1]][fps][quality]
        args, parser = encoding(codec, fps, bitrate, height=scaled)
        try:
            async with asyncio.timeout(5):
                # The claim can choose Play or a saved race after we have
                # primed the encoder. Make frame one independently decodable
                # so Restore can discard frame zero without a second startup.
                await self.start(fps, args, parser, warm=not opening or allow_restore)
                pixels = memoryview(screen)[len(HEADER) :]
                if opening:
                    # Hide the frame counter just like the live scanout.
                    pixels = bytearray(pixels)
                    slipstream.hide_serial(pixels)
                await asyncio.get_running_loop().sock_sendall(self.writer, pixels)
                packet = await anext(self.packets)
                if opening:
                    # flight.c draws frame zero with the initial HUD before
                    # accepting controls. Only that verified frame can start
                    # a new game. A resume or mode switch discards its primer.
                    self.opening = HUD.pack(0, 0, 0, 0, 0, 0, 0) + packet
            self.key = fps, args
        except (OSError, EOFError, ValueError, StopAsyncIteration):
            logging.warning("Will start the flight encoder on connection", exc_info=True)
        finally:
            if self.key is None:
                await self.close()

    async def frames(self, path, state, fps, pending=None):
        last = None
        if self.opening is not None:
            picture, self.opening = self.opening, None
            last = 0
            yield picture
            await after_opening(pending, first_update=state.started)
        raw = memoryview(bytearray(PICTURE))
        pixels = raw[len(HEADER) :]
        loop = asyncio.get_running_loop()
        deadline = 0
        while True:
            await state.changed.wait()
            if fps < 60:
                await asyncio.sleep(max(0, deadline - loop.time()))
                deadline = max(deadline + 1 / fps, loop.time())
            state.changed.clear()
            await slipstream.read_monitor(path, raw, HEADER, b"N")
            frame = slipstream.library_serial(raw)
            if frame == last:
                continue
            hud = await state.for_frame(frame)
            if hud is None:
                continue
            # Mask the guest's frame counter, as in the standalone player.
            slipstream.hide_serial(pixels)
            try:
                await loop.sock_sendall(self.writer, pixels)
            except ConnectionError as exc:
                # FFmpeg may reject a device or option before reading its
                # first picture. No decoder references exist yet, so the
                # same startup retry as a missing header is safe.
                if last is None:
                    raise gamecast.EncoderUnavailable("Encoder did not start") from exc
                raise
            last = frame
            packet = await anext(self.packets)
            if state.on_picture:
                state.on_picture()
                state.on_picture = None
            yield hud + packet

    def detach(self):
        # The monitor has no persistent connection. Only the local FFmpeg
        # process needs closing, asynchronously, after the last picture.
        self.writer.close()

    async def send(self, path, state, controls, codec, ws, fps, pending, size, *, bitrate, **kwargs):
        args, parser = encoding(codec, fps, bitrate, **kwargs)
        controls.set_rate(fps)
        if self.key != (fps, args) or self.process.returncode is not None:
            await self.close()
            await self.start(fps, args, parser)
        self.key = None
        await gamecast.send_frames(ws, fps, pending, self.frames(path, state, fps, pending), kind=8)


class FlightMachine:
    def __init__(self, *, keep=True, shared="off", save_build=None, prepared_only=False, profile=None):
        if profile and (shared != "off" or prepared_only):
            raise ValueError("Private profiles require a fresh, unshared flight")
        self.profile = profile
        self.profile_open = False
        self.stack = AsyncExitStack()
        self.lease = ExitStack()
        self.prepared = None
        self.keep = keep
        self.prepared_only = prepared_only
        self.save_build = save_build
        self.flight = None
        if shared not in community.MODES:
            raise ValueError("Unknown shared shader setting")
        self.shared = shared
        self.found = 0
        self.video = FlightVideo()
        self.vm = self.point = None
        self.cloned = False

    @property
    def details(self):
        start = "Clean graphics checkpoint" if self.cloned else "Fresh boot · shaders compiled"
        if ready := getattr(self.prepared, "effects", 0).bit_count():
            start += f" · {ready} shared shader" + ("s" if ready != 1 else "")
        return {
            "graphics": "OpenGL · VirGL",
            "start": start,
            "privateBoot": isinstance(self.prepared, flight_cache.Checkpoint)
            and self.prepared.vmm is not None,
            "memoryMiB": slipstream.LIBRARY_MEMORY,
            "cpus": 2,
        }

    async def start_worker(self, point=None):
        home = await self.stack.enter_async_context(flight_worker(flight_cache.RENDERER, point=point))
        self.engine = await self.stack.enter_async_context(slipstream.library_engine(home))
        await self.engine.check_room(1, captures=int(self.keep and not point and not self.profile))

    async def open(self):
        if not all((slipstream.GAME / name).is_file() for name in ("game-1080", "flight.frag")):
            raise RuntimeError("Build examples/slipstream first")
        self.cloned = False
        if self.profile:
            # Keep one lease across End and replacement. Each new guest gets
            # its own worker, base disk and offline network. No fallback.
            if not self.profile_open:
                self.lease.enter_context(self.profile.locked())
                self.profile_open = True
            await self.start_worker()
            self.vm = await slipstream.boot(self.engine, library=True, profile=self.profile)
            return
        if self.shared != "off":
            # Keep the generation leased across worker replacement after End.
            point = self.prepared or self.lease.enter_context(flight_shared.STORE.pinned())
        else:
            self.prepared = None
            point = await asyncio.to_thread(flight_cache.current)
        if not point and self.prepared_only:
            raise RuntimeError("Expected a prepared Slipstream checkpoint")
        if point:
            for start in await asyncio.to_thread(flight_cache.restore_options, point):
                try:
                    await self.start_worker(start)
                    self.vm = self.engine.reserve("s")
                    self.clean = await start.clone(self.engine, self.vm)
                except Exception:
                    await self.stack.aclose()
                    if self.prepared_only:
                        # A stopped measurement must neither invalidate the
                        # builder nor allocate another worker as a fallback.
                        raise
                    if start is not point:
                        # A launch failure with the optional VMM says nothing
                        # about the builder's copy. Retry in a new worker.
                        logging.warning("Retrying Slipstream with a full private disk", exc_info=True)
                        self.vm = None
                        continue
                    logging.warning(
                        "Starting Slipstream from a fresh boot after restore failed", exc_info=True
                    )
                    self.lease.close()
                    self.prepared = None
                    if self.vm:
                        await asyncio.to_thread(point.invalidate)
                        self.vm = None
                else:
                    # All live state is now independent of the staged point.
                    # Never invalidate the builder on private cleanup failure.
                    await self.engine.api(f"points/{point.name}", delete=True)
                    self.prepared = start
                    self.cloned = True
                    return
        await self.start_worker()
        effects = None if self.shared == "off" else 0
        self.vm = await slipstream.boot(self.engine, library=True, effects=effects)

    async def prepare(self):
        if self.cloned:
            return
        # The guest has compiled the shader and drawn its starting view.
        # No control channel has ever been opened against this machine.
        self.clean = await self.engine.screen(self.vm)
        if not self.clean.startswith(HEADER) or slipstream.library_serial(self.clean):
            raise RuntimeError("Expected Slipstream's unplayed starting view")
        if self.profile:
            await self.profile.receive(self.engine, self.vm)
        elif self.keep:
            self.point, _ = await self.engine.capture(self.vm)

    async def create(self):
        if self.vm is not None:
            return
        if self.point is None:
            # End retired the entire restored worker. Revalidate the
            # current clean start and retain the usual fresh boot fallback.
            await self.open()
            await self.prepare()
            return
        self.vm = self.engine.reserve("s")
        await self.engine.clone(self.point, self.vm)
        if await self.engine.screen(self.vm) != self.clean:
            raise RuntimeError("The new flight did not match the clean checkpoint")
        self.cloned = True

    async def prime(self, **settings):
        self.flight = None
        if self.save_build:
            await flight_save.verify_guest(self.engine, self.vm, self.save_build)
        await self.video.prepare(self.clean, opening=True, allow_restore=bool(self.save_build), **settings)

    async def restore_flight(self, data):
        # Only a save-aware, unclaimed VM can take this path. Discard
        # the clean picture before import, even if the guest refuses.
        if not self.save_build:
            raise ValueError("This game has no save slot")
        self.video.opening = None
        try:
            await self.resume()
            async with slipstream.tunnel(self.engine, self.vm) as link:
                if await flight_save.exchange(link, restore=data) != data:
                    raise ValueError("Guest did not restore the saved flight")
            await self.pause()
            self.flight = data
        except BaseException:
            await self.video.close()
            raise

    async def prepare_resume(self, **settings):
        # The immutable pre-input picture only primes the host encoder.
        # The first visible scanout always comes from the resumed game.
        await self.video.prepare(self.clean, **settings)

    async def pause(self):
        await self.engine.api(f"machines/{self.vm}/pause", {})
        if (await self.engine.record("machines", self.vm))["phase"] != "paused":
            raise RuntimeError("The flight VM did not pause")

    async def resume(self):
        await self.engine.api(f"machines/{self.vm}/resume", {})

    async def running(self):
        return (await self.engine.record("machines", self.vm))["phase"] == "running"

    async def usage(self):
        return await self.engine.script(self.vm, READ_USAGE, timeout=3)

    def discovered(self, mask):
        """The guest names known variants. Nothing else ever leaves this session."""
        if new := mask & ~self.found:
            self.found |= new
            if self.shared == "contribute":
                try:
                    flight_shared.STORE.submit(new)
                except (OSError, ValueError):
                    logging.warning("Could not record a shader discovery", exc_info=True)

    async def stream(self, ws, *, fps, codec, quality, on_tune=None, on_usage=None, on_detach=None):
        path = self.engine.home / "machines" / self.vm / "virgl.ctrl"
        async with slipstream.tunnel(self.engine, self.vm) as link:
            actual = None
            if self.save_build:
                try:
                    actual = await flight_save.exchange(link, play=True)
                except OSError:
                    raise ConnectionError("Guest did not confirm the flight") from None
                if self.flight is not None and actual != self.flight:
                    raise ValueError("Guest did not resume the frozen flight")
                self.flight = None
            controls = Controls(link.stdin)
            pending = gamecast.FrameWindow()
            state = FlightState(None if self.shared == "off" else self.discovered)
            if actual:
                state.on_picture = partial(link.stdin.write, struct.pack("<II", 2, 0x80000040))
            live = LiveVideo(
                self.video,
                (path, state, controls),
                FlightVideo,
                partial(FlightVideo.prepare, screen=self.clean),
                codec,
            )
            try:
                await gamecast.stream(
                    controls,
                    gamecast.receive(ws, controls, pending, on_usage=on_usage),
                    state.receive(link),
                    live.capture(ws, fps, pending, SIZE, quality=quality, on_tune=on_tune),
                    on_detach=None if self.save_build else on_detach,
                )
            finally:
                if self.save_build:
                    # The input and HUD tasks have exited. Freeze the race
                    # before pausing the VM. A failed export keeps it live.
                    try:
                        self.flight = await flight_save.exchange(link)
                    except (OSError, ValueError, EOFError):
                        logging.warning("Flight export unavailable. Resume the paused VM to retry.")
                    if on_detach:
                        on_detach()

    async def discard(self):
        await self.engine.remove(self.vm)
        self.vm = None
        if self.point is None:
            await self.stack.aclose()

    async def close(self):
        try:
            await self.stack.aclose()
        finally:
            self.lease.close()
            self.profile_open = False
