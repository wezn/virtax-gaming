"""One launcher's origin, one in-memory credential, VM-only operations."""

import asyncio
import inspect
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
# The server's own covers for its built-in games, or a file from its art folder.
ART = re.compile(r"/slipstream\.png|/art/[A-Za-z0-9][\w.-]{0,127}")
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


class SignedOut(Refused):
    """The session expired, or the player or device was removed."""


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
    """One signed-in library.

    An account session ends on exit unless keep is set. A paired device replaces
    an Access. It supplies its own origin and short-lived bearer token.
    """

    def __init__(self, access=None, *, device=None, ca=None, keep=False):
        self.keep = keep
        self.device = device
        self.me = {}
        if device:
            access = Access(device.origin, "-" * 43, account=True)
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
                self.me = me
            if self.device:
                self.renewal = asyncio.create_task(self.device.keep())
            return self
        except BaseException:
            await self.http.close()
            raise

    async def __aexit__(self, *exc):
        try:
            if self.account and not self.keep:
                with suppress(aiohttp.ClientError, Refused, ProtocolError, TimeoutError):
                    async with asyncio.timeout(3):
                        await self.sign_out()
        finally:
            self.secret = self.cookie = None
            if self.device:
                self.renewal.cancel()
                if self.device.task:
                    # Save a replacement token that is already on its way.
                    await asyncio.wait([self.device.task], timeout=25)
            await self.http.close()

    async def sign_out(self):
        """End this session on the server. A paired device is forgotten here in any case."""
        self.keep = True  # Nothing is left to end.
        try:
            await self._api("/account/signout", {})
        finally:
            if self.device:
                await self.device.forget()

    def _headers(self, *, stream=False, write=False):
        headers = {"Origin": self.origin}
        if self.account:
            if self.device:
                headers["Authorization"] = f"Bearer {self.device.token}"
            else:
                headers["Cookie"] = f"{COOKIE}={self.cookie}"
            # A temporary browser session binds library and art reads to
            # the same sign-in as writes. Paired devices use their bearer.
            if write or (not self.device and not stream and self.secret):
                headers["X-Virtax-CSRF"] = self.secret
        elif not stream:
            headers["Authorization"] = "Bearer " + self.secret
        return headers

    async def _api(self, path, data=None):
        if not self.device:
            return await self._send(path, data)
        token = await self.device.fresh()
        try:
            return await self._send(path, data)
        except SignedOut:
            # A computer that slept can hold an expired token. A 401 means that
            # the library did nothing, so one repeat with a new token is safe.
            await self.device.renew(token)
            return await self._send(path, data)

    async def _send(self, path, data):
        write = data is not None
        async with self.http.request(
            "POST" if write else "GET",
            self.origin + path,
            json=data,
            ssl=self.ssl,
            headers=self._headers(write=write),
            allow_redirects=False,
        ) as response:
            if response.status == 401:
                raise SignedOut("Access refused. Check the library and sign in again.")
            if response.status == 403:
                raise Refused("Access refused. Check the library and sign in again.")
            if response.status == 400 and response.content_type == "application/json":
                # A plain reason such as "Every game machine is in use."
                reason = document(await response.content.read(4096)).get("error")
                if isinstance(reason, str) and reason.isprintable() and len(reason) <= 200:
                    raise Refused(reason)
            if response.status != 200 or response.content_type != "application/json":
                raise Refused("Library request refused. Check VM availability and permissions.")
            if (
                self.cookie
                and not self.device
                and path != "/account/signout"
                and (cookie := response.cookies.get(COOKIE))
            ):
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

    async def library(self):
        return await self._api("/api/library")

    async def games(self, codec, fps, quality):
        return catalog(await self.library(), codec, fps, quality)

    async def art(self, path):
        """An image the library names for a visible game. None if it has no usable one."""
        if not ART.fullmatch(path):
            return None
        if self.device:
            await self.device.fresh()
        async with self.http.get(
            self.origin + path, ssl=self.ssl, headers=self._headers(), allow_redirects=False
        ) as response:
            if response.status != 200 or not response.content_type.startswith("image/"):
                return None
            raw = await response.content.read((8 << 20) + 1)
            while len(raw) <= 8 << 20 and (more := await response.content.read(1 << 20)):
                raw += more
            return raw if len(raw) <= 8 << 20 else None

    async def favorite(self, key, enabled):
        return await self._api("/api/shelf", {"favorite": key, "enabled": enabled})

    async def end(self, session):
        """Discard a paused game, unless another screen has used it since it was listed."""
        request = {"sid": identifier(session.get("sid")), "lastViewer": session.get("lastViewer")}
        return await self._api("/api/stop", {**request, "ifIdle": True, "release": True})

    async def cancel(self, game):
        """Give back a VM that this client asked for but never played."""
        entry = await self._status(game)
        if not entry.get("session") and entry.get("phase") in (*PREPARING, "ready"):
            await self._api(
                "/api/standby",
                {"id": game.key, "enabled": False, "ticket": identifier(entry.get("ticket"))},
            )

    async def _status(self, game):
        state = await self._api("/api/status")
        return state.get("standby", {}).get(game.key, {})

    async def prepare(self, game, *, confirm=None, progress=None):
        entry = game.entry
        if entry.get("session"):
            command = {"sid": check_vm(entry, game)}
            if entry.get("viewer"):
                lease = identifier(entry["viewer"])
                approved = confirm and confirm()
                if inspect.isawaitable(approved):
                    approved = await approved
                if not approved:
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
                if progress:
                    progress(entry["phase"])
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
            if "lastViewer" not in entry["session"]:
                # A restarted library can't tell whether anyone played since.
                raise Refused("The library restarted. Your game is paused and ready to resume.")
            if entry["session"]["lastViewer"] != previous.viewer:
                raise Refused(CLOSED[4010])
            if not entry.get("viewer") and entry.get("phase") == "paused":
                return {"sid": previous.sid, "lastViewer": previous.viewer}
            await asyncio.sleep(0.1)
        raise Refused(CLOSED[4009])

    @asynccontextmanager
    async def attach(self, game, command):
        url = URL(self.origin).with_scheme("wss" if self.account else "ws") / "stream" / "ready"
        if self.device:
            await self.device.fresh()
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
