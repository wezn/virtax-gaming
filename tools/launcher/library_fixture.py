"""Disposable library, two simulated VMs and a software-encoded test card for Chromium."""

import asyncio
import secrets
import socket
import struct
import subprocess
import tempfile
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from unittest.mock import patch

from aiohttp import web

from tools.launcher import server
from tools.launcher.library import Library, write
from tools.launcher.standby import GAMES

# The test network is loopback only. Keep the browser, decoder and encoder off the GPU.
SOFTWARE = ["--disable-gpu", "--disable-accelerated-video-decode", "--disable-accelerated-video-encode"]
PAD = """{
  const pad = window.pad = {connected:true, index:0, mapping:'standard', axes:[0,0,0,0],
    buttons:Array.from({length:17}, () => ({pressed:false}))}
  Object.defineProperty(navigator,'getGamepads',{value:() => [pad]})
}"""


async def press(page, button):
    # Keep the input down and then neutral for two gamepad polls each.
    await page.evaluate(
        """async n => {
        const frame = () => new Promise(requestAnimationFrame)
        for (const value of [true, false]) {
            pad.buttons[n].pressed = value
            await frame()
            await frame()
        }
    }""",
        button,
    )


def av1_card():
    """Prepare both AV1 depths before timing any simulated journey."""
    return {
        codec: subprocess.check_output(
            (
                "ffmpeg -loglevel error -nostdin -f lavfi -i testsrc2=size=320x180 "
                f"-frames:v 1 -pix_fmt {pixels} -c:v libaom-av1 -threads 1 -cpu-used 8 -f obu pipe:1"
            ).split(),
            timeout=10,
        )
        for codec, pixels in (("av1", "yuv420p"), ("av1-10", "yuv420p10le"))
    }


def game(key, title, **options):
    return {"id": key, "name": title, "command": ["/bin/true"], **options}


def catalog(case):
    if case == "empty":
        return {"apps": []}
    if case == "large":
        return {
            "apps": [
                game("orbit", "Orbit"),
                game("rally", "Orbit Rally"),
                game("cafe", "Café Luna"),
                game("long", "Cobalt" * 13),
                *(game(f"star-{i}", f"Star Map {i:03}") for i in range(496)),
            ]
        }
    apps = [game("chess", "Night Chess"), game("steam", "Steam", kind="launcher")]
    if case == "missing":
        apps.insert(0, game("broken", "Harbor", command=["/missing/fixture-only"]))
    if case == "dual":
        apps.insert(0, game("range", "Vector Range"))
    return {"apps": apps, "virtax_range": True, "virtax_slipstream": True}


class Machine:
    """Standby interface. Never call systemd, open a VM or start a host command."""

    def __init__(self, key, phase):
        self.game = self.socket = key
        self.spec = GAMES[key]
        self.session = None
        self.used = 0
        self.keep = True
        self.set_phase(phase)
        if phase == "paused":
            self.pause()

    def pause(self, fps=60):
        self.session = {
            "sid": secrets.token_hex(8),
            "app": self.game,
            "name": self.spec.name,
            "height": self.spec.height,
            "fps": fps,
            "virtual": True,
            "tunable": True,
            "liveTune": True,
            "keep": self.keep,
        }
        self.set_phase("paused")

    def set_phase(self, phase):
        self.phase = phase
        if phase == "off":
            self.ticket = ""
        elif not getattr(self, "ticket", None):
            self.ticket = secrets.token_hex(8)
        if phase == "ready":
            self.expires = round(time.time()) + 1800
        if phase in ("playing", "paused"):
            self.used = time.monotonic_ns()

    def state(self):
        return {
            "phase": self.phase,
            "ticket": self.ticket,
            "session": self.session,
            "used": self.used,
            "keep": self.keep,
            "expires": self.expires if self.phase == "ready" else None,
        }

    async def enable(self, *, keep, **options):
        assert self.phase == "off"
        self.keep = keep
        self.set_phase("loading")

    async def disable(self, ticket):
        assert self.ticket == ticket and not self.session
        self.set_phase("off")

    async def claim(self, ticket, fps):
        if self.phase != "ready" or self.ticket != ticket:
            raise ValueError("Reservation changed")
        self.pause(fps)

    async def end(self, sid, *, release=False):
        assert self.session["sid"] == sid
        self.session = None
        self.set_phase("off")
        if self.keep and not release:
            self.set_phase("ready")


class Studio:
    def __init__(self, directory, case, frame):
        self.setup = {}
        self.frame = frame
        self.lock = asyncio.Lock()
        self.desktop = None
        self.streams = []
        self.primary_presses = 0
        self.library = Library(directory / "library.json", directory / "shelf.json")
        settings = catalog(case)
        if case == "bright":
            art = directory / "art"
            art.mkdir()
            (art / "white.svg").write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 480 270">'
                '<rect fill="white" width="480" height="270"/></svg>'
            )
            settings = {
                "apps": [
                    game(
                        "travel",
                        "The Long Bright Road Through the Mountains",
                        hero="white.svg",
                        cover="white.svg",
                    ),
                    game("night", "Night Train", hero="missing.svg"),
                ]
            }
        if case in ("discovery", "additions"):
            settings["apps"].append(game("prism", "Prism", kind="launcher"))
            if case == "additions":
                # 497 filler games, Night Chess and the two built-in VMs.
                settings["apps"].extend(game(f"sun-{i}", f"Sun {i:03}") for i in range(497))
            steam = directory / "steamapps"
            steam.mkdir()
            titles = ["Moon Harbor", "Sky Race", "Clockwork Bay", "Orchard", "Snowdrift", "Café Mistral"]
            for number, title in enumerate(titles, 1):
                (steam / f"appmanifest_{number}.acf").write_text(f'"name" "{title}"')
            prism = directory / "instances"
            (prism / "pack").mkdir(parents=True)
            (prism / "pack/instance.cfg").write_text("name=Emerald Isles")
            settings["discovery"] = {"steamapps": str(steam), "instances": str(prism)}
        write(self.library.config, {"computer": "Studio", **settings})
        if case == "large":
            write(self.library.state, {"recent": [], "favorites": ["orbit", "rally"], "shortcuts": {}})
        phase = {"paused": "paused", "missing": "failed", "slow": "off", "dual": "off"}.get(case, "ready")
        self.machines = {
            k: Machine(k, phase if k == "range" else "ready") for k in GAMES if settings.get("virtax_" + k)
        }

    def current(self):
        return self.desktop

    async def start(self, key, height, fps, on_stop):
        assert not self.desktop
        self.desktop = {
            "sid": secrets.token_hex(8),
            "app": key,
            "name": self.library.load()[1][key].name,
            "height": height,
            "fps": fps,
            "tunable": True,
        }

    async def control(self, sid, command):
        assert self.desktop["sid"] == sid and command == "stop"
        self.desktop = None

    async def bridge(self, ws, sid, settings, *, vm_socket=None):
        vm = self.machines.get(vm_socket)
        session = vm.session if vm else self.desktop
        assert session["sid"] == sid
        picture = self.frame[settings["codec"]]
        self.streams.append((session["app"], settings))
        if vm:
            vm.set_phase("playing")
        flight = vm_socket == "slipstream"
        # Keep the test stream alive through slow interaction and multi-screen checks.
        payload = (bytes(16) if flight else b"") + picture

        async def frames():
            timestamp = 1
            while not ws.closed:
                await ws.send_bytes(struct.pack("<BI", 8 if flight else 1, timestamp) + payload)
                await asyncio.sleep(1)
                timestamp += 1

        sender = asyncio.create_task(frames())
        try:
            async for msg in ws:
                if msg.type != web.WSMsgType.TEXT:
                    continue
                event = msg.json()
                if event[0] == "ping":
                    await ws.send_bytes(b"\x06")
                elif event[:3] == ["button", 0, True]:
                    self.primary_presses += 1
        finally:
            sender.cancel()
            with suppress(asyncio.CancelledError, ConnectionError):
                await sender
            if vm and vm.session is session:
                vm.set_phase("paused")


@asynccontextmanager
async def studio(case, frame, *, layout_delay_ms=0):
    with tempfile.TemporaryDirectory() as tmp, socket.socket() as sock:
        fixture = Studio(Path(tmp), case, frame)
        catalog = server.catalog

        def layouts():
            # The server calls this on its normal keyboard worker thread.
            if layout_delay_ms:
                time.sleep(layout_delay_ms / 1000)
            return catalog()

        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        token = secrets.token_urlsafe(32)
        with (
            patch.object(server, "bridge", fixture.bridge),
            patch.object(server, "DATA", Path(tmp)),
            patch.object(server, "catalog", layouts),
            patch.object(server, "prerequisites", lambda *_: fixture.setup, create=True),
        ):
            app = server.application(
                port, token, library=fixture.library, sessions=fixture, standby=fixture.machines.values()
            )
            runner = web.AppRunner(app, access_log=None, shutdown_timeout=2)
            await runner.setup()
            try:
                await web.SockSite(runner, sock).start()
                yield fixture, f"http://127.0.0.1:{port}/#{token}"
            finally:
                await runner.cleanup()
