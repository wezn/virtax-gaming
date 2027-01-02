"""Keep one clean, paused VM for a game in the private library."""

import asyncio
import inspect
import logging
import os
import secrets
import signal
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from aiohttp import web

from tools.launcher import admission, flight_save, identity, player_profile
from tools.launcher.library import CONFIG, write
from tools.launcher.quality import STREAMS, options
from tools.launcher.standby import GAMES, game_spec
from tools.launcher.titles import Title
from tools.launcher.usage import Usage
from tools.launcher.windows_vm import WindowsMachine

# Release unused reservations after half an hour.
IDLE_SECONDS = 30 * 60
CHECK_SECONDS = 5
# Keep one unused host encoder briefly for switching tabs or losing Wi-Fi.
# A longer break keeps the paused VM and frees the encoder slot.
RESUME_SECONDS = 60


async def operate(operation):
    """VirGL uses the async worker client. Keep blocking Venus calls off the HTTP loop."""
    if inspect.iscoroutinefunction(operation):
        return await operation()
    return await asyncio.to_thread(operation)


class VMService:
    def __init__(
        self,
        directory,
        ticket,
        machine,
        *,
        game="range",
        spec=None,
        keep=True,
        idle=IDLE_SECONDS,
        settings=None,
        player=None,
        limits=None,
    ):
        self.directory = directory
        self.limits = limits
        # The internal player ID that owns this machine, or None for the host owner.
        self.player = player
        self.game = game
        self.keep = keep
        self.spec = spec or GAMES[game]
        self.ticket = ticket
        self.machine = machine
        self.profile = getattr(machine, "profile", None) if player and game == player_profile.GAME else None
        if self.profile:
            self.profile.environment(player, game)
        self.idle = idle
        self.settings = settings or options({}, self.spec.height, 60)
        self.phase = "off"
        self.session = None
        self.viewer = None
        self.stopping = False
        self.wake = asyncio.Event()
        self.using = asyncio.Lock()
        self.played = False
        self.preparation_ms = None
        self.next_encoder = None
        self.used = 0
        self.save_build = getattr(machine, "save_build", None) if player and game == "slipstream" else None
        self.park = None

    def publish(self, phase, *, full=False):
        self.phase = phase
        if self.save_build:
            self.park = secrets.token_hex(8) if phase == "paused" and self.machine.flight else None
        if phase in ("paused", "playing"):
            self.used = time.monotonic_ns()
        write(
            self.directory / "state.json",
            {
                "phase": phase,
                **({"full": True} if full else {}),
                "ticket": self.ticket,
                "keep": self.keep,
                "used": self.used,
                "session": self.session,
                "expires": round(time.time() + self.idle) if phase == "ready" else None,
                **({"player": self.player} if self.player else {}),
                **({"playerLauncher": player_profile.NAME} if self.profile else {}),
                **(
                    {"saveBuild": self.save_build, "park": self.park, "releaseSaved": True}
                    if self.save_build
                    else {}
                ),
            },
        )

    def stop(self):
        self.stopping = True
        self.wake.set()

    async def release(self, request):
        data = await request.json()
        if (
            self.session
            or (self.phase == "ready" and self.using.locked())
            or data.get("ticket") != self.ticket
        ):
            raise web.HTTPConflict()
        self.publish("releasing")
        self.stop()
        return web.Response(status=204)

    async def claim(self, request):
        data = await request.json()
        fps = data.get("fps")
        if (
            self.phase != "ready"
            or self.using.locked()
            or self.stopping
            or data.get("ticket") != self.ticket
            or type(fps) is not int
            or fps not in STREAMS[self.spec.height]
        ):
            raise web.HTTPConflict()
        if "flight" in data:
            if not self.save_build or data.get("build") != self.save_build:
                raise web.HTTPConflict()
            try:
                saved = bytes.fromhex(data["flight"])
                flight_save.validate(saved)
            except (ValueError, TypeError):
                raise web.HTTPConflict() from None
            # Do not publish the session until the new, unclaimed guest
            # has confirmed the entire flight. A failed import retires
            # this copy, never falling through to the welcome screen.
            async with self.using:
                try:
                    await self.machine.restore_flight(saved)
                    if self.stopping or self.ticket != data.get("ticket") or self.machine.flight != saved:
                        raise web.HTTPConflict()
                except BaseException as exc:
                    self.stop()
                    self.publish("releasing")
                    if not isinstance(exc, Exception):
                        raise
                    raise web.HTTPConflict() from None
        # Remain paused until a viewer has authenticated and connected.
        self.session = {
            "sid": secrets.token_hex(8),
            "app": self.game,
            "name": self.spec.name,
            "virtual": True,
            "portable": bool(self.spec.portable),
            "preparationMs": self.preparation_ms,
            "machine": getattr(self.machine, "details", None),
            "keep": self.keep,
            "height": self.spec.height,
            "fps": fps,
            "tunable": True,
            "liveTune": True,
            # The built-in games never show a cursor.
            "autoMouse": bool(self.spec.portable),
            "message": "",
            "action": "",
            "running": False,
            "prism": False,
        }
        self.publish("paused")
        self.wake.set()
        return web.Response(status=204)

    def parked_flight(self, data):
        if (
            not self.save_build
            or self.save_build != data.get("build")
            or not self.park
            or self.park != data.get("park")
            or self.stopping
            or self.phase != "paused"
            or not self.session
            or self.session["sid"] != data.get("sid")
        ):
            raise web.HTTPConflict()
        return self.machine.flight

    async def export(self, request):
        return web.Response(body=self.parked_flight(await request.json()))

    async def release_saved(self, request):
        data = await request.json()
        # A new attachment, even one with the same session ID, invalidates
        # the export. No await between checking this pause and retiring it.
        flight = self.parked_flight(data)
        if self.using.locked() or self.viewer is not None or data.get("flight") != flight.hex():
            raise web.HTTPConflict()
        self.keep = False
        self.reset()
        return web.Response(status=204)

    async def end(self, request):
        data = await request.json()
        if not self.session or self.session["sid"] != data.get("sid"):
            raise web.HTTPConflict()
        if data.get("release") is True:
            self.keep = False
        self.reset()
        return web.Response(status=204)

    def reset(self):
        # Invalidate the old stream and every pending request for this copy
        # before allowing the next owner action.
        self.session = None
        self.ticket = secrets.token_hex(8)
        if not self.keep:
            self.publish("releasing")
            self.stop()
            return
        self.publish("resetting")
        self.wake.set()

    def retune(self, fps, quality):
        # Preload the next copy at the user's requested setting. Temporary
        # network reductions belong to the current connection only.
        if self.session and not self.stopping:
            self.settings.update(fps=fps, quality=quality)
            self.session["fps"] = fps
            self.publish("playing")

    async def prepare_resume(self, take):
        # The previous stream has already closed its encoder.
        # A missing spare follows the same path as an expired spare.
        with admission.reserve_resume(self.directory.parent, self.limits) as allowed:
            if not allowed:
                return
            handed_off = False
            try:
                await self.machine.prepare_resume(**self.settings)
                async with asyncio.timeout(RESUME_SECONDS):
                    await take.wait()
                handed_off = True
            except TimeoutError:
                pass
            except Exception:
                logging.warning("Will start the encoder on resume", exc_info=True)
            finally:
                if not handed_off:
                    await self.machine.video.close()

    async def finish_encoder(self, *, reuse=False):
        if self.next_encoder:
            take, task = self.next_encoder
            self.next_encoder = None
            if reuse:
                take.set()
                # A viewer may have returned while NVENC was starting.
                # Never wait indefinitely for this optional optimization.
                done, _ = await asyncio.wait([task], timeout=0.6)
                if done and not task.cancelled() and task.exception() is None:
                    return
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        elif reuse:
            return  # Initial, already primed VM.
        await self.machine.video.close()

    async def pause(self):
        if self.phase == "playing" and self.session and not self.stopping:
            await operate(self.machine.pause)
            if self.session and not self.stopping:
                self.publish("paused")

    async def supervise(self, ws):
        usage = Usage()
        detached = asyncio.get_running_loop().create_future()
        playing = asyncio.create_task(
            self.machine.stream(
                ws,
                on_tune=self.retune,
                on_usage=usage.select,
                on_detach=lambda: detached.set_result(None),
                **self.settings,
            )
        )
        check = time.monotonic() + CHECK_SECONDS
        try:
            while True:
                done, _ = await asyncio.wait(
                    [playing, detached],
                    timeout=min(0.5, CHECK_SECONDS),
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if done:
                    # Pause only after input has been released. Keep the
                    # stream lock until the old encoder has actually exited.
                    # Portable games need a live guest exit check first.
                    if detached in done and not self.spec.portable:
                        await self.pause()
                    return await playing
                now = time.monotonic()
                if now >= check and not await operate(self.machine.running):
                    if self.session and not self.stopping:
                        self.reset()
                    await ws.close(code=4004, message=b"Game closed")
                    return
                if now >= check:
                    check = now + CHECK_SECONDS
                if usage.enabled and now >= usage.due and not ws.closed:
                    # Serialize worker calls with the health check and pause.
                    # The input and video tasks keep running independently.
                    usage.due = now + 2
                    try:
                        row = await operate(self.machine.usage)
                        if usage.enabled and not ws.closed:
                            await ws.send_bytes(usage.packet(row))
                    except Exception:
                        usage.select(False)
                        logging.warning("Guest counters unavailable", exc_info=True)
        finally:
            if not detached.done():
                playing.cancel()
            await asyncio.gather(playing, return_exceptions=True)

    async def stream(self, request):
        if not self.session or request.match_info["sid"] != self.session["sid"] or self.stopping:
            raise web.HTTPGone()
        retiring = self.phase == "paused" and self.viewer is not None and self.viewer.closed
        if self.using.locked() and not retiring:
            raise web.HTTPConflict()
        async with self.using:
            # An immediate Resume may have waited for the previous
            # connection's teardown. End invalidates it while it waits.
            if not self.session or request.match_info["sid"] != self.session["sid"] or self.stopping:
                raise web.HTTPGone()
            settings = options(request.query, self.spec.height, self.session["fps"], virtual=True)
            ws = web.WebSocketResponse(max_msg_size=512, compress=False)
            self.viewer = ws
            try:
                await ws.prepare(request)
                await self.finish_encoder(reuse=True)
                if not self.session or self.stopping:
                    return ws
                await operate(self.machine.resume)
                if not self.session or self.stopping:
                    return ws
                self.settings = settings
                self.played = True
                self.publish("playing")
                self.wake.set()
                try:
                    await self.supervise(ws)
                except (ConnectionError, asyncio.IncompleteReadError, ValueError):
                    # The library may reconnect with a different codec or rate.
                    pass
                finally:
                    await self.machine.video.close()
                if self.spec.portable and self.session and not self.stopping:
                    # A Windows game can close its own relay before the next
                    # periodic health check. Don't keep a dead copy on Resume.
                    if not await operate(self.machine.running):
                        self.reset()
                        await ws.close(code=4004, message=b"Game closed")
                await self.pause()
                if self.session and not self.stopping:
                    take = asyncio.Event()
                    self.next_encoder = take, asyncio.create_task(self.prepare_resume(take))
            except Exception:
                logging.exception("The %s VM stream failed", self.game)
                self.stop()
                await ws.close(code=1011)
            finally:
                self.viewer = None
            return ws

    def application(self):
        app = web.Application(client_max_size=1024)
        app.router.add_post("/claim", self.claim)
        app.router.add_post("/end", self.end)
        app.router.add_post("/export", self.export)
        app.router.add_post("/release-saved", self.release_saved)
        app.router.add_post("/release", self.release)
        app.router.add_get("/stream/{sid}", self.stream)
        return app

    async def wait_for_player(self):
        # Claim and End can both arrive before this task wakes. Use the
        # published phase instead of counting notifications.
        try:
            async with asyncio.timeout(self.idle):
                while self.phase in ("ready", "paused") and not self.played and not self.stopping:
                    self.wake.clear()
                    await self.wake.wait()
        except TimeoutError:
            if not self.played and self.phase in ("ready", "paused"):
                # Closing the worker can take seconds. Retire the ticket
                # and any unplayed claim before the library can offer it
                # again as Ready or Resume during that interval.
                self.keep = False
                self.reset()
        while self.session and not self.stopping:
            self.wake.clear()
            await self.wake.wait()

    async def disconnect(self):
        if self.viewer is not None and self.viewer.prepared:
            await self.viewer.close(code=1001, message=b"Session ended")

    async def run(self):
        with admission.reserve(self.directory.parent, self.limits, keep=self.keep) as admitted:
            await self.serve(admitted)

    async def serve(self, admitted):
        runner = web.AppRunner(self.application(), access_log=None, shutdown_timeout=5)
        start = time.monotonic()
        await runner.setup()
        try:
            await web.UnixSite(runner, str(self.directory / "game.sock")).start()
            try:
                if not admitted:
                    # Give the library the same ticket back with a specific
                    # refusal. No worker, encoder or player state was created.
                    self.publish("failed", full=True)
                    try:
                        async with asyncio.timeout(2):
                            await self.wake.wait()
                    except TimeoutError:
                        pass
                    return
                for phase, operation in (("booting", self.machine.open), ("shaders", self.machine.prepare)):
                    if self.stopping:
                        return
                    self.publish(phase)
                    await operate(operation)
                while not self.stopping:
                    self.publish("loading")
                    await operate(self.machine.create)
                    if not self.stopping:
                        await self.machine.prime(**self.settings)
                        await operate(self.machine.pause)
                    if self.stopping:
                        break
                    if self.profile:
                        # Commit only a validated guest that actually reached a safe pause.
                        self.profile.commit()
                    self.preparation_ms = round((time.monotonic() - start) * 1000)
                    self.played = False
                    self.publish("ready")
                    await self.wait_for_player()
                    if self.stopping:
                        break
                    start = time.monotonic()
                    await self.disconnect()
                    async with self.using:
                        await self.finish_encoder()
                        await operate(self.machine.discard)
            except Exception:
                logging.exception("Could not prepare a Virtax game VM")
                self.session = None
                self.publish("failed")
            finally:
                try:
                    await self.disconnect()
                    async with self.using:
                        await self.finish_encoder()
                finally:
                    await operate(self.machine.close)
            if self.phase == "failed" and not self.stopping:
                self.wake.clear()
                try:
                    async with asyncio.timeout(90):
                        await self.wake.wait()
                except TimeoutError:
                    pass
        finally:
            await runner.cleanup()
            (self.directory / "state.json").unlink(missing_ok=True)


@contextmanager
def follow_process(pid, stop):
    """Release a disposable VM even if its launching process is killed mid-game."""
    loop = asyncio.get_running_loop()
    try:
        fd = os.pidfd_open(pid)
    except ProcessLookupError:
        stop()
        yield
        return

    def exited():
        loop.remove_reader(fd)
        stop()

    try:
        loop.add_reader(fd, exited)
        yield
    finally:
        loop.remove_reader(fd)
        os.close(fd)


async def main():
    os.umask(0o077)
    game, mode, ticket, codec, fps, quality = sys.argv[1:]
    config = Path(os.environ.get("VIRTAX_GAME_CATALOG", CONFIG / "library.json"))
    # Refuse before any worker opens if a player VM is outside its own unit.
    directory = Path(os.environ.pop("RUNTIME_DIRECTORY"))
    player = identity.from_environment(directory, game)
    # No player ID or path in the worker, file-transfer or encoder environment.
    os.environ.pop(identity.ENV, None)
    profile = player_profile.from_environment(player, game, os.environ)
    spec = game_spec(game, config)
    if player and isinstance(spec.portable, Title):
        raise ValueError("Only the host's owner can open this title")
    settings = options({"codec": codec, "fps": fps, "quality": quality}, spec.height, 60, virtual=True)
    shared = os.environ.get("VIRTAX_SHARED_SHADERS", "off")
    trial = bool(
        player is None
        and os.environ.get("VIRTAX_CAPACITY_TRIAL") == "1"
        and os.environ.get("VIRTAX_GAME_TEMPORARY_OWNER")
        and "-test-" in directory.name
    )
    if trial and (shared != "off" or spec.portable):
        raise ValueError("Capacity trials require the ordinary prepared built-in game")
    if game == "slipstream":
        from tools.launcher.flight_vm import FlightMachine

        build = os.environ.get(flight_save.ENV) if player else None
        if build and not flight_save.BUILD.fullmatch(build):
            raise ValueError("Invalid flight build")
        machine = FlightMachine(
            keep=mode == "keep", shared=shared, save_build=build, prepared_only=trial, profile=profile
        )
    else:
        machine = WindowsMachine(
            program=spec.portable,
            markers=trial and game == "range",
            shared="off" if spec.portable else shared,
            prepared_only=trial,
        )
    room = VMService(
        directory,
        ticket,
        machine,
        game=game,
        spec=spec,
        keep=mode == "keep",
        settings=settings,
        player=player,
        limits=admission.configured(),
    )
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        asyncio.get_running_loop().add_signal_handler(sig, room.stop)
    # Personal games outlive library restarts. Only temporary demos and tests
    # set this on their own randomly named transient units.
    owner = os.environ.get("VIRTAX_GAME_TEMPORARY_OWNER")
    # A player's game is never a temporary test, whatever its game ID contains.
    temporary = "-test-" in room.directory.name or "-demo-" in room.directory.name
    if owner and player is None and temporary:
        with follow_process(int(owner), room.stop):
            await room.run()
    else:
        await room.run()


if __name__ == "__main__":
    asyncio.run(main())
