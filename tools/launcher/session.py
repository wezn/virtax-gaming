"""A private, per-play Gamecast backend. Only the launcher connects to this socket."""

import asyncio
import contextlib
import os
import sys
from pathlib import Path

from aiohttp import web

from tools import gamecast
from tools.launcher import desktop_video
from tools.launcher.avc import h264_video
from tools.launcher.library import DATA, PLAY, ROOT, STATE, Library, write
from tools.launcher.quality import (
    AV1,
    AV1_DEEP,
    FAST_DESKTOP,
    SMALL,
    STREAMS,
    Recovery,
    options,
    reduce_rate,
    scaled_rate,
    smaller_picture,
)


async def capture(
    ws,
    fps,
    pending,
    size,
    *,
    codec,
    quality,
    av1=None,
    h264=None,
    on_tune=None,
    prefer_motion=False,
    rates=None,
):
    """Change encoders in place. Input, audio and the game remain connected."""
    rates = rates or STREAMS[size[1]]
    if isinstance(pending, gamecast.FrameWindow):
        if prefer_motion:
            pending.recovery = Recovery(size[1], fps, quality, rates=rates)
        pending.presets = frozenset(
            (hz, tier) for hz, modes in rates.items() if codec != "h264" or hz <= 60 for tier in modes
        )
    scaled = None
    while True:
        try:
            return await encode(ws, fps, pending, size, codec, quality, av1, h264, scaled, rates=rates)
        except gamecast.PlaybackStalled:
            delivered = await pending.goodput()
            if ws.closed:
                return
            if pending.selection and not pending.frames:
                fps, quality = pending.selection
                pending.selection = scaled = None
                if prefer_motion:
                    pending.recovery = Recovery(size[1], fps, quality, rates=rates)
                if on_tune:
                    on_tune(fps, quality)
                await ws.send_bytes(bytes([11, fps]) + quality.encode("ascii"))
                continue
            recovery = pending.recovery
            up = False
            if recovery and recovery.choice and not pending.frames:
                fps, quality, scaled = recovery.choice
                up = not recovery.lowering
            elif recovery:
                choice = recovery.reduce(delivered)
                if not choice:
                    await ws.close(code=1013, message=b"Playback stalled")
                    return
                fps, quality, scaled = choice
            else:
                lower = reduce_rate(size[1], fps, quality, delivered, rates=rates)
                minimum = STREAMS[size[1]][30]["economy"]
                if not scaled and lower and minimum <= delivered * 0.9:
                    fps, quality = lower
                else:
                    scaled = smaller_picture(scaled or size[1], delivered)
                    if not scaled:
                        await ws.close(code=1013, message=b"Playback stalled")
                        return
                    fps, quality = 30, "economy"
            if recovery:
                recovery.change(fps, quality, scaled, pending.clock(), up=up, delivered=delivered)
            if scaled:
                rate = scaled_rate(scaled, fps)
                await ws.send_bytes(b"\x0a" + scaled.to_bytes(2, "little") + bytes([rate, fps]))
            else:
                restored = recovery and recovery.current == recovery.target
                await ws.send_bytes(bytes([11 if restored else 7, fps]) + quality.encode("ascii"))


async def encode(ws, fps, pending, size, codec, quality, av1, h264, scaled=None, *, rates):
    """Recover from NVENC initialization failures before sending the first frame."""
    h264 = h264 or h264_video
    source = (av1 or gamecast.video) if codec in AV1 else h264
    settings = (
        {"height": scaled, "bitrate": scaled_rate(scaled, fps)}
        if scaled
        else {"bitrate": rates[fps][quality]}
    )
    if codec == AV1_DEEP and not av1:
        settings["deep"] = True
    for attempt in range(2):
        if isinstance(pending, gamecast.FrameWindow):
            pending.large_frames = not scaled and fps not in STREAMS[size[1]]
        try:
            return await source(ws, fps, pending, size, **settings)
        except gamecast.EncoderUnavailable:
            if ws.closed:
                return
            if not attempt:
                # Give a host that cannot open level 5.1 at this throughput
                # one attempt at its usual rate before switching to CPU.
                if not scaled and fps not in STREAMS[size[1]]:
                    fps = max(STREAMS[size[1]])
                    settings["bitrate"] = rates[fps][quality]
                    if isinstance(pending, gamecast.FrameWindow) and pending.recovery:
                        # Do not recover into a mode the encoder cannot open.
                        pending.recovery = Recovery(size[1], fps, quality)
                    await ws.send_bytes(bytes([7, fps]) + quality.encode("ascii"))
                await asyncio.sleep(0.4)
    # The browser switches decoders before the software encoder's first keyframe.
    # A later reconnect always attempts hardware again.
    if isinstance(pending, gamecast.FrameWindow):
        pending.recovery = None
    height = scaled or (1080 if size[1] == 2160 else size[1])
    await ws.send_bytes(b"\x05" + height.to_bytes(2, "little"))
    bitrate = SMALL[height] if scaled else STREAMS[height][30][quality]
    await h264(ws, 30, pending, size, bitrate=bitrate, software=True, height=height)


class Desktop:
    def __init__(self, sid, app, pid, fps):
        self.app = app
        self.sid = sid
        self.socket = str(PLAY / f"{sid}.sock")
        self.pid = pid
        self.fps = fps
        self.size = self.check()
        self.viewer = None
        self.extra = None
        self.message = ""
        self.home = DATA / "profiles" / app.profile
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)

    def check(self):
        display, auth, size = gamecast.xvfb_target(self.pid)
        if (display, auth) != (":94", str(PLAY / "auth")) or os.environ["XAUTHORITY"] != auth:
            raise RuntimeError("Game display changed")
        return size

    def publish(self):
        write(
            PLAY / "current.json",
            {
                "sid": self.sid,
                "app": self.app.id,
                "name": self.app.name,
                "height": self.size[1],
                "fps": self.fps,
                "tunable": True,
                "liveTune": True,
                "fastDesktop": self.size[1] in FAST_DESKTOP,
                "autoMouse": True,
                "message": self.message,
                "action": self.app.action_name,
                "running": self.extra is not None,
                "prism": self.app.uses_prism,
            },
        )

    async def spawn(self, command, log):
        env = {
            key: os.environ[key]
            for key in (
                "DISPLAY",
                "XAUTHORITY",
                "XDG_RUNTIME_DIR",
                "DBUS_SESSION_BUS_ADDRESS",
                "PULSE_SERVER",
                "PULSE_SINK",
                "PULSE_SOURCE",
                "USER",
                "LANG",
            )
            if key in os.environ
        }
        env.update(
            HOME=str(self.home),
            XDG_CONFIG_HOME=str(self.home / ".config"),
            XDG_DATA_HOME=str(self.home / ".local/share"),
            XDG_CACHE_HOME=str(self.home / ".cache"),
            PATH="/usr/local/bin:/usr/bin:/bin:/usr/games",
            XDG_SESSION_TYPE="x11",
            XDG_CURRENT_DESKTOP="Openbox",
            GTK_THEME="Adwaita:dark",
        )
        if self.app.uses_prism:
            env["PATH"] = f"{ROOT / 'tools/launcher/prism'}:{env['PATH']}"
            env["VIRTAX_PRISM_SOCKET"] = self.socket
        with (STATE / log).open("wb") as output:
            return await asyncio.create_subprocess_exec(
                *command,
                cwd=self.home,
                env=env,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=output,
                stderr=output,
            )

    async def sign_in(self, request):
        # Only signal a click. The viewer supplies the fixed destination and
        # the user enters their code on Microsoft's own site.
        if self.viewer is not None and not self.viewer.closed:
            await self.viewer.send_bytes(b"\x03")
        return web.Response(status=204)

    async def action(self, request=None):
        if not self.app.action or self.extra is not None:
            raise web.HTTPConflict()
        self.message = ""
        self.extra = asyncio.create_task(self.run_extra())
        self.publish()
        return web.json_response({"ok": True})

    async def run_extra(self):
        try:
            extra = await self.spawn(self.app.action, "game.log")
            if await extra.wait():
                self.message = "Game exited. Check the launcher, then try again."
        except OSError:
            self.message = "Could not start this game. Check its installation."
        finally:
            self.extra = None
            self.publish()

    async def stream(self, request):
        if self.viewer is not None:
            raise web.HTTPConflict()
        self.check()
        ws = web.WebSocketResponse(max_msg_size=512, compress=False)
        self.viewer = ws
        try:
            await ws.prepare(request)
            settings = options(request.query, self.size[1], self.fps, fast_desktop=True)
            await desktop_video.stream(ws, self.size, **settings)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            self.viewer = None
        return ws

    async def run(self):
        program = await self.spawn(self.app.command, "launcher.log")
        server = web.Application()
        server.router.add_get("/stream", self.stream)
        server.router.add_post("/action", self.action)
        if self.app.uses_prism:
            server.router.add_post("/sign-in", self.sign_in)
        runner = web.AppRunner(server, access_log=None, shutdown_timeout=2)
        await runner.setup()
        await web.UnixSite(runner, self.socket).start()
        self.publish()
        if self.app.auto_action:
            await self.action()
        try:
            code = await program.wait()
            if code:
                raise SystemExit(code)
        finally:
            if self.viewer is not None:
                await self.viewer.close(code=1001, message=b"Game closed")
            if self.extra:
                self.extra.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self.extra
            await runner.cleanup()


def main():
    sid, key, pid, fps = sys.argv[1:]
    _, apps, _ = Library().load()
    if not Path(PLAY, "run/pulse-lab").is_socket():
        raise RuntimeError("Missing private game audio")
    asyncio.run(Desktop(sid, apps[key], int(pid), int(fps)).run())


if __name__ == "__main__":
    main()
