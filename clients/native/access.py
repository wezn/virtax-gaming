"""One launcher's origin, one in-memory credential, VM-only operations."""

import asyncio
import json
import re
import ssl
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass

import aiohttp
from yarl import URL

from .protocol import MAX_PACKET, Mode, ProtocolError

COOKIE = "__Host-virtax"
ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
LEASE = re.compile(r"[0-9a-f]{16}")
TOKEN = re.compile(r"[a-zA-Z0-9_-]{43}")
PREPARING = ("booting", "shaders", "loading", "resetting")
CLOSED = {
    1008: "Access expired. Sign in again.",
    4004: "The VM or reservation changed. Check the library.",
    4009: "Another screen is playing. A transfer needs confirmation.",
    4010: "The game moved to another screen.",
    4401: "Signed out or access removed. Sign in again.",
}


class Refused(RuntimeError):
    """An actionable message that contains no server or user data."""


class Disconnected(ConnectionError):
    def __init__(self, code):
        self.code = code
        super().__init__(CLOSED.get(code, "The stream disconnected."))


@dataclass(frozen=True, repr=False)
class Access:
    origin: str
    token: str
    account: bool = False

    def __post_init__(self):
        try:
            url = URL(self.origin)
            valid = str(url.origin()) == self.origin and url.port and not url.user
        except (ValueError, UnicodeError):
            valid = False
        if not valid or not TOKEN.fullmatch(self.token):
            raise Refused("Invalid library credentials.")
        if self.account:
            if url.scheme != "https":
                raise Refused("Player sign-in needs HTTPS.")
        elif url.scheme != "http" or url.host not in ("127.0.0.1", "localhost"):
            raise Refused("Use a local or SSH-forwarded owner library.")

    @classmethod
    def bookmark(cls, link):
        match = re.fullmatch(
            r"(http://(?:localhost|127\.0\.0\.1):[0-9]{1,5})/(?:\?view=vm)?#([a-zA-Z0-9_-]{43})", link
        )
        if not match:
            raise Refused("Expected the complete private loopback VM link.")
        return cls(*match.groups())


@dataclass(frozen=True, repr=False)
class Game:
    key: str
    mode: Mode
    entry: dict

    @property
    def settings(self):
        return {"fps": self.mode.fps, "quality": self.mode.quality, "codec": self.mode.codec}


@dataclass(frozen=True, repr=False)
class Session:
    sid: str
    viewer: str
    auto_mouse: bool = False


def identifier(value):
    if not isinstance(value, str) or not LEASE.fullmatch(value):
        raise ProtocolError("Invalid reservation or session")
    return value


def check_vm(data, game):
    active = data.get("session")
    if (
        not isinstance(active, dict)
        or active.get("virtual") is not True
        or (active.get("app") != game.key or active.get("height") != game.mode.height)
    ):
        raise ProtocolError("The selected VM did not stay open")
    return identifier(active.get("sid"))


def catalog(data, codec, fps, quality):
    """Intersect the server's two lists. Never fall back to a host app."""
    if data.get("fastPlay") is not True:
        raise Refused("This library does not offer VM streaming.")
    result = {}
    apps, machines, rates = data.get("apps"), data.get("standby"), data.get("rates")
    if not isinstance(apps, list) or not isinstance(machines, dict) or not isinstance(rates, dict):
        raise ProtocolError("Invalid VM catalog")
    for app in apps:
        if not isinstance(app, dict):
            raise ProtocolError("Invalid VM entry")
        key = app.get("id")
        if not isinstance(key, str) or not ID.fullmatch(key):
            continue
        entry = machines.get(key)
        if not isinstance(entry, dict) or entry.get("phase") not in (
            *PREPARING,
            "off",
            "ready",
            "playing",
            "paused",
        ):
            continue
        height = entry.get("height")
        modes = rates.get(str(height))
        tiers = modes.get(str(fps)) if isinstance(modes, dict) else None
        if isinstance(tiers, dict) and quality in tiers and type(height) is int and height in (720, 1080):
            result[key] = Game(key, Mode(codec, height, fps, quality), entry)
    return result


async def no_redirect(*_):
    # aiohttp's WebSocket handshake follows HTTP redirects by default.
    raise Refused("Library redirects are disabled. Check the origin.")


def document(data):
    try:
        value = json.loads(data)
    except (ValueError, RecursionError):
        raise ProtocolError("Malformed library reply") from None
    if not isinstance(value, dict):
        raise ProtocolError("Expected a library object")
    return value


class Gateway:
    def __init__(self, access, *, ca=None):
        # Owner links name the server's IPv4 loopback listener. Do not resolve
        # a bookmark hostname through a configurable DNS search path.
        self.origin = access.origin if access.account else access.origin.replace("localhost", "127.0.0.1")
        self.account = access.account
        self.secret = None if self.account else access.token
        self.cookie = access.token if self.account else None
        self.ssl = ssl.create_default_context(cafile=ca)
        self.ssl.keylog_filename = None

    async def __aenter__(self):
        trace = aiohttp.TraceConfig()
        trace.on_request_redirect.append(no_redirect)
        self.http = aiohttp.ClientSession(
            cookie_jar=aiohttp.DummyCookieJar(),
            trace_configs=[trace],
            timeout=aiohttp.ClientTimeout(total=20, sock_connect=5),
            trust_env=False,
        )
        try:
            if self.account:
                me = await self._api("/account/session")
                csrf = me.get("csrf")
                if (
                    me.get("role") != "player"
                    or not isinstance(csrf, str)
                    or not re.fullmatch(r"[A-Za-z0-9_-]{32}", csrf)
                ):
                    raise Refused("Expected an invited player account.")
                self.secret = csrf
            return self
        except BaseException:
            await self.http.close()
            raise

    async def __aexit__(self, *exc):
        try:
            if self.account:
                with suppress(aiohttp.ClientError, Refused, ProtocolError, TimeoutError):
                    async with asyncio.timeout(3):
                        await self._api("/account/signout", {})
        finally:
            self.secret = self.cookie = None
            await self.http.close()

    def _headers(self, *, stream=False, write=False):
        headers = {"Origin": self.origin}
        if self.account:
            headers["Cookie"] = f"{COOKIE}={self.cookie}"
            if write:
                headers["X-Virtax-CSRF"] = self.secret
        elif not stream:
            headers["Authorization"] = "Bearer " + self.secret
        return headers

    async def _api(self, path, data=None):
        write = data is not None
        async with self.http.request(
            "POST" if write else "GET",
            self.origin + path,
            json=data,
            ssl=self.ssl,
            headers=self._headers(write=write),
            allow_redirects=False,
        ) as response:
            if response.status in (401, 403):
                raise Refused("Access refused. Check the library and sign in again.")
            if response.status != 200 or response.content_type != "application/json":
                raise Refused("Library request refused. Check VM availability and permissions.")
            if self.account and path != "/account/signout" and (cookie := response.cookies.get(COOKIE)):
                if not (
                    cookie["secure"]
                    and cookie["httponly"]
                    and not cookie["domain"]
                    and cookie["path"] == "/"
                    and cookie["samesite"].lower() == "lax"
                    and TOKEN.fullmatch(cookie.value)
                ):
                    raise Refused("Invalid replacement session cookie.")
                self.cookie = cookie.value
            raw = bytearray()
            async for block in response.content.iter_chunked(65536):
                raw.extend(block)
                if len(raw) > 4 << 20:
                    raise ProtocolError("Oversized library reply")
            return document(raw)

    async def games(self, codec, fps, quality):
        return catalog(await self._api("/api/library"), codec, fps, quality)

    async def _status(self, game):
        state = await self._api("/api/status")
        return state.get("standby", {}).get(game.key, {})

    async def prepare(self, game, *, confirm=None):
        entry = game.entry
        if entry.get("session"):
            command = {"sid": check_vm(entry, game)}
            if entry.get("viewer"):
                lease = identifier(entry["viewer"])
                if not confirm or not confirm():
                    raise Refused(CLOSED[4009])
                latest = await self._status(game)
                if latest.get("viewer") != lease or check_vm(latest, game) != command["sid"]:
                    raise Refused("The other screen changed. Check the library.")
                command["moveFrom"] = lease
            elif entry.get("phase") != "paused":
                raise Refused("This game is in use. Check the library.")
            elif "lastViewer" in entry["session"]:
                command["lastViewer"] = identifier(entry["session"]["lastViewer"])
            return command
        if entry.get("phase") == "off":
            state = await self._api(
                "/api/standby",
                {
                    "id": game.key,
                    "enabled": True,
                    "keep": False,
                    **game.settings,
                },
            )
            entry = state.get("standby", {}).get(game.key, {})
        ticket = identifier(entry.get("ticket"))
        async with asyncio.timeout(210):
            while entry.get("phase") in PREPARING and entry.get("ticket") == ticket:
                await asyncio.sleep(0.1)
                entry = await self._status(game)
        if entry.get("phase") != "ready" or entry.get("ticket") != ticket or entry.get("session"):
            raise Refused("The VM reservation changed or failed to start.")
        return {"id": game.key, "height": game.mode.height, "ticket": ticket}

    async def resume(self, game, previous):
        # A move, a replacement VM or an intervening viewer ends automatic
        # retry. lastViewer is a precondition, never a transfer request.
        for _ in range(20):
            entry = await self._status(game)
            if check_vm(entry, game) != previous.sid:
                raise Refused(CLOSED[4004])
            if entry["session"].get("lastViewer") != previous.viewer:
                raise Refused(CLOSED[4010])
            if not entry.get("viewer") and entry.get("phase") == "paused":
                return {"sid": previous.sid, "lastViewer": previous.viewer}
            await asyncio.sleep(0.1)
        raise Refused(CLOSED[4009])

    @asynccontextmanager
    async def attach(self, game, command):
        url = URL(self.origin).with_scheme("wss" if self.account else "ws") / "stream" / "ready"
        async with self.http.ws_connect(
            url,
            ssl=self.ssl,
            headers=self._headers(stream=True),
            compress=0,
            max_msg_size=MAX_PACKET,
            timeout=aiohttp.ClientWSTimeout(ws_close=2),
        ) as ws:
            await ws.send_str(self.secret)
            await ws.send_json({**command, **game.settings})
            message = await ws.receive(timeout=12)
            if message.type != aiohttp.WSMsgType.TEXT:
                raise Disconnected(ws.close_code)
            if len(message.data) > 1 << 20:
                raise ProtocolError("Oversized session reply")
            state = document(message.data)
            sid = check_vm(state, game)
            if command.get("sid", sid) != sid:
                raise ProtocolError("Unexpected VM session")
            session = state["session"]
            yield ws, Session(sid, identifier(session.get("lastViewer")), session.get("autoMouse") is True)
