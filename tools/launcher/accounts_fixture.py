"""Offline player-account stack: test provider, HTTPS player server and simulated VMs.

The VM services are the real tools.launcher.vm_service protocol on private Unix
sockets, driven by a machine double that streams a software-encoded test card.
Nothing here starts systemd units, touches a GPU or reads the owner's library.
"""

import asyncio
import base64
import hashlib
import json
import re
import secrets
import shutil
import socket
import ssl
import struct
import tempfile
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiohttp import ClientSession, CookieJar, WSMsgType, web
from yarl import URL

from tools.launcher import identity, server
from tools.launcher.accounts import Accounts
from tools.launcher.library import write
from tools.launcher.oidc import Provider
from tools.launcher.oidc_test_provider import LocalProvider, certificates, server_context
from tools.launcher.players import Capacity, PlayerStandby, Settings, application
from tools.launcher.vm_service import VMService

CLIENT = "virtax-test"
SECRET = "test-only-client-secret"
ACCOUNTS = {
    "alice": "sub-alice-0001",
    "bob": "sub-bob-0002",
    "carol": "sub-carol-0003",
    "dave": "sub-dave-0004",
}


class Machine:
    """A VM double. Streams a test card and records input, never opens a guest."""

    def __init__(self, frame, game):
        self.frame = frame
        self.game = game
        self.calls = []
        self.inputs = []
        self.streams = 0
        self.video = AsyncMock()
        self.prime = AsyncMock()
        self.prepare_resume = AsyncMock()

    def __getattr__(self, name):
        if name in ("open", "prepare", "create", "resume", "pause", "discard", "close"):
            return lambda: self.calls.append(name)
        raise AttributeError(name)

    def running(self):
        return True

    async def stream(self, ws, *, on_tune=None, on_usage=None, on_detach=None, **settings):
        self.streams += 1
        flight = self.game == "slipstream"
        payload = (bytes(16) if flight else b"") + self.frame

        async def frames():
            stamp = 1
            while not ws.closed:
                await ws.send_bytes(struct.pack("<BI", 8 if flight else 1, stamp) + payload)
                await asyncio.sleep(0.5)
                stamp += 1

        sender = asyncio.create_task(frames())
        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    self.inputs.append(msg.data)
        finally:
            sender.cancel()
            with suppress(asyncio.CancelledError, ConnectionError):
                await sender


class LocalStandby(PlayerStandby):
    """A player's VM unit, served in this process instead of by systemd."""

    def __init__(self, player, game, capacity, root, frame, rooms):
        super().__init__(player, game, capacity)
        self.directory = root / f"{player}-{game}"
        self.socket = self.directory / "game.sock"
        self.frame = frame
        self.rooms = rooms

    async def enable(self, *, fps=60, codec="av1", quality="balanced", keep=True):
        async with self.capacity.admit(self.player):
            if self.state()["phase"] != "off":
                raise ValueError("The VM is already starting or in use.")
            self.directory.mkdir(mode=0o700, exist_ok=True)
            ticket = secrets.token_hex(8)
            machine = Machine(self.frame, self.game)
            room = VMService(self.directory, ticket, machine, game=self.game, keep=keep, player=self.player)
            self.rooms[(self.player, self.game)] = room, asyncio.create_task(room.run())
            async with asyncio.timeout(5):
                while self.state()["phase"] != "ready":  # noqa: ASYNC110
                    await asyncio.sleep(0.01)


class Stack:
    def __init__(self, folder, frame=b"", *, max_vms=4, max_vms_per_player=None):
        self.folder = Path(folder)
        self.frame = frame
        # Tests move server time forward with offset. The provider keeps real time.
        self.offset = 0
        self.clock = lambda: time.time() + self.offset
        self.ca, cert, key = certificates(self.folder / "tls")
        self.tls = server_context(cert, key)
        self.client_tls = ssl.create_default_context(cafile=self.ca)
        self.provider_socket = socket.socket()
        self.provider_socket.bind(("127.0.0.1", 0))
        self.issuer = f"https://127.0.0.1:{self.provider_socket.getsockname()[1]}"
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.origin = f"https://localhost:{self.port}"
        self.provider = LocalProvider(
            self.issuer,
            {CLIENT: {"secret": SECRET, "redirect": self.origin + "/account/callback"}},
            ACCOUNTS,
        )
        self.config = self.folder / "library.json"
        write(
            self.config,
            {
                "computer": "Test host",
                "apps": [{"id": "desk", "name": "Host Desktop Game", "command": ["/bin/true"]}],
                "virtax_range": True,
                "virtax_slipstream": True,
            },
        )
        self.accounts = Accounts(
            self.folder / "accounts.sqlite3", players=self.folder / "players", clock=self.clock
        )
        self.settings = Settings(
            self.origin, self.issuer, CLIENT, SECRET, str(self.ca), max_vms, False, max_vms_per_player
        )
        # Short paths keep each VM's Unix socket within the kernel's limit.
        self.vms = Path(tempfile.mkdtemp(prefix="vxp", dir="/tmp"))
        self.rooms = {}
        self.capacity = Capacity(
            self.settings,
            count=lambda: [f"virtax-player-{p.parent.name}" for p in self.vms.glob("*/state.json")],
            owner=lambda: False,
        )
        self.runner = None
        self.idp = None

    def units(self):
        """Only this stack's simulated VMs, never the host's real player units."""
        return [identity.PREFIX + p.parent.name for p in self.vms.glob("*/state.json")]

    async def stop_unit(self, name):
        for (player, game), (room, _) in list(self.rooms.items()):
            if identity.unit(player, game) == name:
                room.stop()

    def standby(self, player, game):
        return LocalStandby(player, game, self.capacity, self.vms, self.frame, self.rooms)

    def invite(self, games=("range", "slipstream"), name="Friend", lifetime=3600):
        return self.accounts.invite(list(games), name=name, lifetime=lifetime)

    def invite_url(self, code):
        return f"{self.origin}/invite#{code}"

    async def start_provider(self):
        self.idp = web.AppRunner(self.provider.application(), access_log=None)
        await self.idp.setup()
        await web.SockSite(self.idp, self.provider_socket, ssl_context=self.tls).start()

    async def start(self):
        """Start or restart the player server. VM services keep running across restarts."""
        provider = Provider(
            self.issuer,
            CLIENT,
            self.origin + "/account/callback",
            client_secret=SECRET,
            ca_file=str(self.ca),
        )
        # A restarted server reads the same database through a new connection.
        accounts = Accounts(self.accounts.path, players=self.accounts.players, clock=self.clock)
        self.app = application(
            self.settings,
            accounts,
            provider,
            standby=self.standby,
            capacity=self.capacity,
            config=self.config,
            clock=self.clock,
            units=self.units,
            stop=self.stop_unit,
        )
        self.runner = web.AppRunner(self.app, access_log=None, shutdown_timeout=2)
        await self.runner.setup()
        await web.TCPSite(
            self.runner, "127.0.0.1", self.port, ssl_context=self.tls, reuse_address=True
        ).start()

    async def stop(self):
        if self.runner:
            await self.runner.cleanup()
            self.runner = None

    async def close(self):
        await self.stop()
        for room, task in self.rooms.values():
            room.stop()
            with suppress(TimeoutError, Exception):
                await asyncio.wait_for(task, 5)
        if self.idp:
            await self.idp.cleanup()
        shutil.rmtree(self.vms, ignore_errors=True)


def pkce():
    """Return a verifier and its S256 challenge."""
    verifier = secrets.token_urlsafe(32)
    proof = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(proof).rstrip(b"=").decode()


class Browser:
    """A scripted browser profile with its own cookie jar, for tests without Chromium."""

    def __init__(self, stack, agent="Mozilla/5.0 (X11; Linux x86_64) Chrome/140.0 Safari/537.36"):
        self.stack = stack
        self.http = ClientSession(cookie_jar=CookieJar(), headers={"User-Agent": agent})
        self.csrf = None
        self.set_cookies = []

    def cookie(self, name="__Host-virtax"):
        return self.http.cookie_jar.filter_cookies(URL(self.stack.origin)).get(name)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.http.close()

    def url(self, path):
        return self.stack.origin + path

    async def get(self, path, **kwargs):
        return await self.http.get(
            self.url(path), ssl=self.stack.client_tls, allow_redirects=False, **kwargs
        )

    async def post(self, path, data=None, *, csrf=True, origin=None, **kwargs):
        headers = {"Origin": origin or self.stack.origin, **kwargs.pop("headers", {})}
        if csrf and self.csrf:
            headers["X-Virtax-CSRF"] = self.csrf
        return await self.http.post(
            self.url(path), json=data, headers=headers, ssl=self.stack.client_tls, allow_redirects=False
        )

    async def sign_in(self, account, *, invite=None, remember=True, reauth=False, choose=None):
        """Run the provider round trip. Returns where the callback redirected."""
        body = {
            "remember": remember,
            **({"invite": invite} if invite else {}),
            **({"reauth": True} if reauth else {}),
        }
        start = await self.post("/account/start", body)
        if start.status != 200:
            return start.status, (await start.json()).get("error")
        url = (await start.json())["url"]
        page = await self.http.get(url, ssl=self.stack.client_tls)
        text = await page.text()
        link = re.search(rf'id="as-{choose or account}" href="([^"]+)"', text)
        approved = await self.http.get(
            self.stack.issuer + link.group(1).replace("&amp;", "&"),
            ssl=self.stack.client_tls,
            allow_redirects=False,
        )
        back = await self.http.get(
            approved.headers["Location"], ssl=self.stack.client_tls, allow_redirects=False
        )
        self.set_cookies = back.headers.getall("Set-Cookie", [])
        await self.refresh()
        return back.status, back.headers.get("Location")

    async def connect_desktop(self, app, *, remember=False, system="linux"):
        """Approve a desktop app. app is another Browser standing in for its HTTP client."""
        verifier, challenge = pkce()
        approved = await self.post(
            "/account/desktop/approve", {"challenge": challenge, "system": system, "remember": remember}
        )
        if approved.status != 200:
            return approved.status, await approved.json()
        status, grant = await app.exchange((await approved.json())["code"], verifier)
        return status, grant

    async def exchange(self, code, verifier):
        """Trade a desktop code for this client's own session."""
        response = await self.post(
            "/account/desktop/token", {"code": code, "verifier": verifier}, csrf=False
        )
        data = await response.json()
        if response.status == 200:
            self.csrf = data["csrf"]
            self.http.cookie_jar.update_cookies(
                {"__Host-virtax": data["token"]}, response_url=URL(self.stack.origin)
            )
        return response.status, data

    async def refresh(self):
        me = await self.get("/account/session")
        self.csrf = (await me.json())["csrf"] if me.status == 200 else None
        return me

    async def library(self):
        response = await self.get("/api/library")
        return response.status, (await response.json() if response.status == 200 else None)

    async def api(self, method, data):
        response = await self.post("/api/" + method, data)
        return (
            response.status,
            await response.json() if response.content_type == "application/json" else None,
        )

    async def stream(self, sid, first=None):
        ws = await self.http.ws_connect(
            self.stack.origin.replace("https", "wss") + "/stream/" + sid,
            headers={"Origin": self.stack.origin},
            ssl=self.stack.client_tls,
        )
        await ws.send_str(self.csrf if first is None else first)
        return ws

    async def ready(self, game, seconds=5):
        async with asyncio.timeout(seconds):
            while True:
                _, data = await self.library()
                vm = data["standby"][game]
                if vm["phase"] == "ready":
                    return vm
                await asyncio.sleep(0.02)

    async def launch(self, game, height=1080):
        """Reserve a VM and claim it on a ready stream, as the library does on Play."""
        status, data = await self.api("standby", {"id": game, "enabled": True})
        if status != 200:
            return status, data, None
        vm = await self.ready(game)
        ws = await self.stream("ready")
        command = {
            "id": game,
            "ticket": vm["ticket"],
            "height": height,
            "fps": 60,
            "codec": "av1",
            "quality": "balanced",
        }
        await ws.send_str(json.dumps(command))
        message = await ws.receive(timeout=5)
        if message.type != WSMsgType.TEXT:
            return message.type, ws.close_code, ws
        return 200, json.loads(message.data), ws


async def frame(ws, seconds=3):
    """Return the next video packet, skipping control bytes."""
    async with asyncio.timeout(seconds):
        while True:
            message = await ws.receive()
            if message.type == WSMsgType.BINARY and len(message.data) > 4:
                return message.data
            if message.type in (WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.CLOSING, WSMsgType.ERROR):
                return None


async def closed(ws, seconds=4):
    """Wait for the server to close a stream and return its close code."""
    async with asyncio.timeout(seconds):
        while True:
            message = await ws.receive()
            if message.type == WSMsgType.CLOSE:
                return message.data
            if message.type in (WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.CLOSING, WSMsgType.ERROR):
                return ws.close_code


@asynccontextmanager
async def stack(frame=b"", **options):
    with (
        tempfile.TemporaryDirectory() as folder,
        patch.object(server, "prerequisites", lambda *_: {}),
    ):
        built = Stack(folder, frame, **options)
        await built.start_provider()
        await built.start()
        try:
            yield built
        finally:
            await built.close()
