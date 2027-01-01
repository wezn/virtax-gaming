"""Invite-only player server: individual accounts in front of isolated player libraries.

This server is separate from the owner's library. It is off unless the host
sets "enabled": true in ~/.config/virtax-gaming/accounts.json and only serves an
HTTPS origin. Every request is checked against a revocable server session.
Each player gets a private library instance with their own VM units,
favorites and streams. Host desktops, commands, discovery and settings stay
with the owner.
"""

import asyncio
import contextlib
import json
import os
import secrets
import socket
import time
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import ClientError, ClientSession, ClientTimeout, TCPConnector, WSMsgType, web

from tools.launcher import device_grants, flight_save, identity, server
from tools.launcher.accounts import AccessDenied, Accounts
from tools.launcher.library import CONFIG, PLAY, ROOT, RUNTIME, Library, read
from tools.launcher.oidc import Provider, ProviderError
from tools.launcher.standby import Standby

COOKIE = "__Host-virtax"
LOGIN = "__Host-virtax-login"
CSRF = "X-Virtax-CSRF"
PAGES = {"signin.html", "account.html", "account.js", "account.css"}
PROXIED = {"standby", "start", "stop", "shelf", "save"}
SESSION = web.RequestKey("session", object)
TENANTS = web.AppKey("tenants", dict)
CHECK_STREAMS = 1.0
SWEEP_SECONDS = 5.0
# Plain errors the sign-in page may show. Never reflect provider text.
FAILURES = {
    "expired": "This sign-in expired or started in another browser. Try again.",
    "cancelled": "Sign-in was cancelled.",
    "provider": "The sign-in could not be verified. Try again.",
    "uninvited": "This account hasn't been invited. Ask the host for an invite link.",
    "used": "This invite was already used. Sign in with the account that used it.",
    "invite": "This invite link is no longer valid. Ask for a new one.",
    "revoked": "This account no longer has access.",
    "mismatch": "Confirm with the same account you used to sign in.",
}


@dataclass(frozen=True)
class Settings:
    origin: str
    issuer: str
    client_id: str
    client_secret: str | None = None
    ca_file: str | None = None
    max_vms: int = 1
    yield_to_owner: bool = True
    max_vms_per_player: int | None = None
    native_pairing: bool = False

    @property
    def host(self):
        return urlsplit(self.origin).netloc.lower()

    @property
    def redirect_uri(self):
        return self.origin + "/account/callback"


def load_settings(path=CONFIG / "accounts.json"):
    """Return Settings, or None while player accounts are off (the default)."""
    config = read(Path(path))
    if not config or config.get("enabled") is not True:
        return None
    origin = config.get("origin", "")
    parts = urlsplit(origin)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
        or parts.username is not None
        or parts.password is not None
    ):
        raise ValueError("Set origin to the HTTPS address players open, such as https://games.example.org")
    provider = config.get("provider") or {}
    if not isinstance(provider.get("issuer"), str) or not isinstance(provider.get("client_id"), str):
        raise ValueError("Set provider.issuer and provider.client_id for player sign-in")
    secret = None
    if provider.get("client_secret_file"):
        secret = Path(provider["client_secret_file"]).read_text().strip()
    max_vms = config.get("max_vms", 1)
    if type(max_vms) is not int or not 0 <= max_vms <= 8:
        raise ValueError("Set max_vms to a number of player VMs from 0 to 8")
    per_player = config.get("max_vms_per_player")
    if "max_vms_per_player" in config and (type(per_player) is not int or not 1 <= per_player <= 8):
        raise ValueError("Set max_vms_per_player to a number of VMs from 1 to 8")
    return Settings(
        origin.rstrip("/"),
        provider["issuer"],
        provider["client_id"],
        secret,
        provider.get("ca_file"),
        max_vms,
        config.get("yield_to_owner", True) is not False,
        per_player,
        config.get("native_pairing") is True,
    )


def vm_games(settings, apps):
    """Only titles that run in a disposable Virtax VM can be isolated per player."""
    return [machine.game for machine in server.configured_games(settings, apps)]


class PlayerLibrary(Library):
    """A player's view of the host catalog: granted VM games, private favorites."""

    def __init__(self, user, storage, config=CONFIG / "library.json"):
        super().__init__(config, Path(storage) / "shelf.json")
        self.user = user

    def load(self):
        settings, apps, shelf = super().load()
        allowed = set(vm_games(settings, apps)) & set(self.user.games)
        apps = {
            key: replace(
                app,
                command=(),
                action=(),
                action_name="",
                auto_action=False,
                on_stop="",
                shortcut=False,
            )
            for key, app in apps.items()
            if key in allowed
        }
        # Players never see host folders, discovery, shortcuts or imports.
        settings = {k: v for k, v in settings.items() if k not in ("discovery",)}
        shelf = {
            "favorites": shelf["favorites"],
            "recent": shelf["recent"],
            "shortcuts": {},
        }
        return settings, apps, shelf

    def preview(self):
        raise ValueError("Only the host can look for new games.")

    def edit(self, change):
        match change:
            case {"favorite": str(), "enabled": bool()} | {"played": str()} if len(change) <= 2:
                return super().edit(change)
        raise ValueError("Only the host can change the game library.")


class HostOnly:
    """Players never start, read or control the host desktop."""

    def __init__(self):
        self.lock = asyncio.Lock()

    def current(self):
        return None

    async def start(self, *args, **kwargs):
        raise ValueError("Desktop games are only available on the host.")

    async def control(self, *args, **kwargs):
        raise ValueError("Desktop games are only available on the host.")


def owner_playing():
    if (PLAY / "current.json").exists():
        return True
    for state in RUNTIME.glob("virtax-*/state.json"):
        if identity.owner(state.parent.name) is not None:
            continue
        with contextlib.suppress(OSError, ValueError):
            if json.loads(state.read_text()).get("phase") == "playing":
                return True
    return False


def player_reservations():
    # RuntimeDirectory exists before the first state and through unit cleanup.
    # A restarted server must count these places even while state is absent.
    return [p.name for p in RUNTIME.glob(f"{identity.PREFIX}*/")]


async def stop_unit(name):
    await server.run("systemctl", "--user", "stop", f"{name}.service")


def player_vms():
    # Admission can be conservative. Orphan cleanup still needs published state.
    return [p.parent.name for p in RUNTIME.glob(f"{identity.PREFIX}*/state.json")]


class Capacity:
    """One host GPU. Admit a new player VM only below the host's limit."""

    def __init__(self, settings, *, count=player_reservations, owner=owner_playing):
        self.settings = settings
        self.count = count
        self.owner = owner
        self.lock = asyncio.Lock()

    @contextlib.asynccontextmanager
    async def admit(self, player):
        # Hold the same lock until the new service has published its state.
        # Count reservations, including paused games, across devices and
        # server restarts. No per-browser counter can track their lifetime.
        async with self.lock:
            if self.settings.yield_to_owner and self.owner():
                raise ValueError("The host is playing right now. Try again later.")
            machines = self.count()
            if len(machines) >= self.settings.max_vms:
                raise ValueError("Every game machine is in use. Try again later.")
            limit = self.settings.max_vms_per_player
            if limit is not None:
                if sum(identity.owner(name) == player for name in machines) >= limit:
                    raise ValueError(
                        "Your VM limit is full. Resume a game or release a VM to start another."
                    )
            yield


class PlayerStandby(Standby):
    def __init__(self, player, game, capacity, **kwargs):
        super().__init__(identity.unit(player, game), game=game, player=player, **kwargs)
        self.capacity = capacity

    async def enable(self, **kwargs):
        async with self.capacity.admit(self.player):
            await super().enable(**kwargs)


class Tenant:
    """A player's private launcher instance on a loopback port with its own key."""

    def __init__(self, user, storage, capacity, *, config=CONFIG / "library.json", standby=None):
        self.user = user
        self.games = user.games
        self.token = secrets.token_urlsafe(32)
        self.library = PlayerLibrary(user, storage, config)
        settings, apps, _ = Library(config).load()
        allowed = [k for k in vm_games(settings, apps) if k in user.games]
        if standby:
            make = lambda key: standby(user.id, key)  # noqa: E731
        else:
            make = lambda key: PlayerStandby(user.id, key, capacity, config=config)  # noqa: E731
        self.machines = [make(key) for key in allowed]
        if settings.get("virtax_slipstream_saves") is True and "slipstream" in allowed:
            flight = next(vm for vm in self.machines if vm.game == "slipstream")
            # Old guest builds and all other titles keep the ordinary VM path.
            with contextlib.suppress(OSError):
                if build := flight_save.build_id():
                    flight.saves = flight_save.Slot(Path(storage), user.id, build)
        self.socket = socket.socket()
        self.socket.bind(("127.0.0.1", 0))
        self.port = self.socket.getsockname()[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.app = server.application(
            self.port, self.token, library=self.library, sessions=HostOnly(), standby=self.machines
        )
        self.runner = None
        self.client = None
        self.streams = {}
        self.write_contract(storage)

    def write_contract(self, storage):
        identity.write(storage, self.user.contract())

    async def start(self):
        self.runner = web.AppRunner(self.app, access_log=None, shutdown_timeout=2)
        await self.runner.setup()
        await web.SockSite(self.runner, self.socket).start()
        self.client = ClientSession(
            connector=TCPConnector(limit=32),
            timeout=ClientTimeout(total=None, sock_connect=5),
            auto_decompress=False,
        )
        return self

    def headers(self, extra=()):
        return {
            "Host": f"127.0.0.1:{self.port}",
            "Origin": self.base,
            "Authorization": f"Bearer {self.token}",
            **dict(extra),
        }

    async def close_streams(self, code=4401, message=b"Signed out", only=None):
        targets = [ws for ws, sid in list(self.streams.items()) if only is None or sid in only]
        await asyncio.gather(
            *(ws.close(code=code, message=message) for ws in targets), return_exceptions=True
        )

    async def release(self):
        """End and release every VM this player holds."""
        for machine in self.machines:
            with contextlib.suppress(ValueError, OSError):
                state = machine.state()
                if state.get("session"):
                    await machine.end(state["session"]["sid"], release=True)
                    state = machine.state()
                if state["phase"] not in ("off", "releasing", "unavailable") and state.get("ticket"):
                    await machine.disable(state["ticket"])

    async def stop(self):
        await self.close_streams()
        if self.client:
            await self.client.close()
        if self.runner:
            await self.runner.cleanup()


def static_file(name):
    if name in PAGES:
        return ROOT / "examples/launcher" / name
    if name in server.STATIC:
        return server.WEB / name
    return None


def application(
    settings,
    accounts,
    provider,
    *,
    storage=None,
    standby=None,
    capacity=None,
    config=CONFIG / "library.json",
    clock=time.time,
    units=player_vms,
    stop=stop_unit,
):
    capacity = capacity or Capacity(settings)
    tenants = {}
    building = {}
    storage = storage or accounts.storage

    def redirect(location):
        return web.Response(status=302, headers={"Location": location})

    def secure_cookie(response, name, value, *, max_age=None):
        response.set_cookie(
            name, value, max_age=max_age, path="/", secure=True, httponly=True, samesite="Lax"
        )

    def clear_cookie(response, name):
        response.del_cookie(name, path="/", secure=True, httponly=True, samesite="Lax")

    def set_session_cookie(response, token, session):
        # A temporary session lives only as long as the browser keeps it.
        age = max(0, session.expires - int(clock())) if session.remember else None
        secure_cookie(response, COOKIE, token, max_age=age)

    async def oauth(request):
        return await device_grants.exchange(request, accounts, settings.origin)

    @web.middleware
    async def protect(request, handler):
        if request.host.lower() != settings.host or len(request.headers.getall("Host", [])) != 1:
            raise web.HTTPForbidden()
        origin = request.headers.getall("Origin", [])
        authorization = request.headers.getall("Authorization", [])
        route = request.match_info.handler
        if route is oauth:
            # Public OAuth client, never a browser session. Allow no Origin
            # only for these two cookie-free form endpoints.
            if not settings.native_pairing:
                raise web.HTTPNotFound()
            if (origin and origin != [settings.origin]) or authorization or "Cookie" in request.headers:
                raise web.HTTPForbidden()
            return await handler(request)
        streaming = route is stream
        if origin or request.method != "GET" or streaming or authorization:
            if origin != [settings.origin]:
                raise web.HTTPForbidden()
        if authorization:
            # Deny any future account endpoint unless explicitly included.
            if (
                not settings.native_pairing
                or route not in (whoami, signout, proxy, stream)
                or "Cookie" in request.headers
                or len(authorization) != 1
            ):
                raise web.HTTPForbidden()
            match = device_grants.BEARER.fullmatch(authorization[0])
            if not match or not (session := accounts.resolve(match[1], native_origin=settings.origin)):
                raise web.HTTPUnauthorized()
        else:
            session = accounts.resolve(request.cookies.get(COOKIE, ""), rotate=not streaming)
        request[SESSION] = session
        if request.method != "GET" and route is not start:
            if not session:
                raise web.HTTPUnauthorized()
            if not valid_csrf(request, session):
                raise web.HTTPForbidden()
        response = await handler(request)
        if session and session.token and not response.prepared and COOKIE not in response.cookies:
            set_session_cookie(response, session.token, session)
        return response

    def valid_csrf(request, session):
        values = request.headers.getall(CSRF, [])
        return len(values) == 1 and secrets.compare_digest(values[0].encode(), session.csrf.encode())

    async def headers(request, response):
        response.headers.update(
            {
                "Content-Security-Policy": "default-src 'self'; img-src 'self' blob:; "
                "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Cross-Origin-Opener-Policy": "same-origin",
                "Strict-Transport-Security": "max-age=31536000",
                "Cache-Control": "private, no-store",
            }
        )

    async def tenant_for(session):
        user = session.user
        # Build each player's instance once, even for parallel first requests.
        async with building.setdefault(user.id, asyncio.Lock()):
            current = tenants.get(user.id)
            if current and current.games == user.games:
                return current
            if current:
                tenants.pop(user.id, None)
                await retire(current, release=False)
            tenant = await Tenant(user, storage(user.id), capacity, config=config, standby=standby).start()
            tenants[user.id] = tenant
            return tenant

    async def retire(tenant, *, release):
        if release:
            await tenant.release()
        else:
            # Release only games that are no longer granted.
            still = set(accounts.user(tenant.user.id).games) if accounts.user(tenant.user.id) else set()
            for machine in tenant.machines:
                if machine.game not in still:
                    with contextlib.suppress(ValueError, OSError):
                        state = machine.state()
                        if state.get("session"):
                            await machine.end(state["session"]["sid"], release=True)
                        elif state["phase"] not in ("off", "releasing", "unavailable"):
                            await machine.disable(state["ticket"])
        await tenant.stop()

    def page(name):
        return web.FileResponse(static_file(name))

    async def index(request):
        if not request[SESSION]:
            return redirect("/signin")
        return page("index.html")

    async def static(request):
        name = request.match_info["file"]
        if name in {"manrope-latin-wght-normal.woff2", "space-grotesk-latin-wght-normal.woff2"}:
            return web.FileResponse(ROOT / "web/fonts" / name)
        if name in ("signin", "invite"):
            return page("signin.html")
        if name == "account":
            if not request[SESSION]:
                return redirect("/signin?account=1" if settings.native_pairing else "/signin")
            return page("account.html")
        if not (path := static_file(name)) or name.endswith(".html"):
            raise web.HTTPNotFound()
        return web.FileResponse(path)

    def describe(session):
        return {
            "name": session.user.label,
            "player": session.user.id,
            "role": session.user.role,
            "csrf": session.csrf,
            "remembered": session.remember,
            "expires": session.expires,
            "recent": session.recent(int(clock())),
            "scope": "play" if session.native else "browser",
            "pairing": settings.native_pairing and not session.native,
        }

    async def whoami(request):
        if not (session := request[SESSION]):
            raise web.HTTPUnauthorized()
        return web.json_response(describe(session))

    async def start(request):
        if request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType()
        data = await request.json()
        if not isinstance(data, dict):
            return server.error("Invalid request.")
        remember = data.get("remember", False)
        invite = data.get("invite")
        reauth = data.get("reauth", False)
        account = data.get("account", False)
        choose = data.get("choose", False)
        if (
            type(account) is not bool
            or type(choose) is not bool
            or (choose and (reauth or invite is not None))
            or type(remember) is not bool
            or type(reauth) is not bool
            or (invite is not None and not isinstance(invite, str))
        ):
            return server.error("Invalid request.")
        session = request[SESSION]
        if choose and (not session or not valid_csrf(request, session)):
            raise web.HTTPUnauthorized()
        if reauth:
            if not session or not valid_csrf(request, session):
                raise web.HTTPUnauthorized()
            remember = session.remember
        if invite is not None:
            try:
                accounts.check_invite(invite)
            except AccessDenied as exc:
                return server.error(str(exc), 410)
        try:
            url, binding = await provider.begin(
                remember=remember,
                invite=invite,
                reauth=session.id if reauth else None,
                account=account and settings.native_pairing,
                choose=choose,
            )
        except ProviderError as exc:
            return server.error(str(exc), 503)
        response = web.json_response({"url": url})
        secure_cookie(response, LOGIN, binding, max_age=600)
        return response

    def failed(code):
        response = redirect(f"/signin?error={code}")
        clear_cookie(response, LOGIN)
        return response

    async def callback(request):
        query = request.query
        if "error" in query:
            # Still consume the pending sign-in so it can't be replayed.
            provider.pending.pop(query.get("state", ""), None)
            return failed("cancelled")
        try:
            claims, pending = await provider.finish(
                query.get("state"), query.get("code"), request.cookies.get(LOGIN, "")
            )
        except ProviderError as exc:
            return failed("expired" if "expired" in str(exc) else "provider")
        issuer, subject = claims["iss"], claims["sub"]
        auth_time = int(claims.get("auth_time", 0))
        if pending.reauth:
            current = request[SESSION]
            if not current or current.id != pending.reauth:
                return failed("expired")
            try:
                user = accounts.sign_in(issuer, subject)
            except AccessDenied:
                return failed("mismatch")
            if user.id != current.user.id:
                return failed("mismatch")
            # The provider just confirmed a fresh sign-in. Count it from now.
            confirmed = int(clock())
            token = accounts.reauthenticated(current.id, confirmed)
            if not token:
                return failed("expired")
            response = redirect("/account?confirmed=1")
            set_session_cookie(response, token, replace(current, auth_time=confirmed))
            clear_cookie(response, LOGIN)
            return response
        try:
            user = accounts.sign_in(issuer, subject, invite=pending.invite)
        except AccessDenied as exc:
            text = str(exc)
            code = (
                "uninvited"
                if "invited" in text
                else "used"
                if "already used" in text
                else "revoked"
                if "no longer" in text
                else "invite"
            )
            return failed(code)
        previous = request[SESSION]
        if previous:
            # Switching accounts in one browser ends the previous session entirely.
            accounts.end_session(previous.id)
            await close_session_streams({previous.id})
        token, session = accounts.start_session(
            user,
            remember=pending.remember,
            auth_time=auth_time,
            agent=request.headers.get("User-Agent", ""),
        )
        response = redirect("/account" if pending.account else "/")
        set_session_cookie(response, token, session)
        clear_cookie(response, LOGIN)
        return response

    async def close_session_streams(session_ids, code=4401):
        await asyncio.gather(
            *(t.close_streams(code=code, only=session_ids) for t in list(tenants.values())),
            return_exceptions=True,
        )

    def require(request):
        if not (session := request[SESSION]):
            raise web.HTTPUnauthorized()
        return session

    async def devices(request):
        session = require(request)
        return web.json_response(
            {
                "devices": [
                    {**d, "current": d["id"] == session.id} for d in accounts.devices(session.user.id)
                ],
                "recent": session.recent(int(clock())),
            }
        )

    async def signout(request):
        session = require(request)
        accounts.end_session(session.id)
        await close_session_streams({session.id})
        response = web.json_response({"ok": True})
        if not session.native:
            clear_cookie(response, COOKIE)
        return response

    async def pairing(request):
        session = require(request)
        if not settings.native_pairing:
            raise web.HTTPNotFound()
        if request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType()
        try:
            data = await request.json()
        except ValueError:
            return server.error("Check the code or request a new one.")
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("code"), str)
            or data.keys() - {"code", "approve"}
            or type(data.get("approve", False)) is not bool
        ):
            return server.error("Check the code or request a new one.")
        return device_grants.decide(accounts, session, settings.origin, data["code"], data.get("approve"))

    async def remove_device(request):
        session = require(request)
        data = await request.json()
        target = data.get("id") if isinstance(data, dict) else None
        if not isinstance(target, str):
            return server.error("Choose a device.")
        if target == session.id:
            return await signout(request)
        if not session.recent(int(clock())):
            return web.json_response(
                {"reauth": True, "error": "Sign in again to remove a device."}, status=401
            )
        if not accounts.end_session(target, user_id=session.user.id):
            return server.error("That device is already signed out.", 404)
        await close_session_streams({target})
        return await devices(request)

    async def everywhere(request):
        session = require(request)
        if not session.recent(int(clock())):
            return web.json_response(
                {"reauth": True, "error": "Sign in again to sign out everywhere."}, status=401
            )
        ids = {d["id"] for d in accounts.devices(session.user.id)} | {session.id}
        accounts.end_all(session.user.id)
        await close_session_streams(ids)
        response = web.json_response({"ok": True})
        clear_cookie(response, COOKIE)
        return response

    async def proxy(request):
        session = require(request)
        if request.method == "POST" and request.match_info.get("method") not in PROXIED:
            return server.error("Only the host can do that.", 403)
        body = await request.read() if request.can_read_body else None
        if body is not None and not accounts.alive(session.id):
            # A client can hold an incomplete body through device removal.
            raise web.HTTPUnauthorized()
        tenant = await tenant_for(session)
        forward = {k: request.headers[k] for k in ("Content-Type", "Accept") if k in request.headers}
        try:
            async with tenant.client.request(
                request.method,
                tenant.base + request.path_qs,
                data=body,
                headers=tenant.headers(forward),
                allow_redirects=False,
            ) as upstream:
                payload = await upstream.read()
                response = web.Response(status=upstream.status, body=payload)
                if "Content-Type" in upstream.headers:
                    response.headers["Content-Type"] = upstream.headers["Content-Type"]
                return response
        except ClientError:
            return server.error("Your library is restarting. Try again in a moment.", 503)

    async def stream(request):
        session = require(request)
        tenant = await tenant_for(session)
        ws = web.WebSocketResponse(max_msg_size=512, heartbeat=10, compress=False, timeout=1)
        await ws.prepare(request)
        tenant.streams[ws] = session.id
        try:
            first = await ws.receive(timeout=5)
            if first.type != WSMsgType.TEXT or not secrets.compare_digest(
                first.data.encode(), session.csrf.encode()
            ):
                await ws.close(code=1008)
                return ws
            if not accounts.alive(session.id):
                await ws.close(code=4401)
                return ws
            async with tenant.client.ws_connect(
                tenant.base + request.path_qs,
                headers=tenant.headers(),
                max_msg_size=16 << 20,
                compress=0,
                autoping=True,
            ) as upstream:
                await upstream.send_str(tenant.token)

                async def down():
                    async for msg in upstream:
                        if msg.type == WSMsgType.BINARY:
                            await ws.send_bytes(msg.data)
                        elif msg.type == WSMsgType.TEXT:
                            await ws.send_str(msg.data)
                        else:
                            break

                async def up():
                    async for msg in ws:
                        if msg.type == WSMsgType.TEXT:
                            await upstream.send_str(msg.data)
                        elif msg.type == WSMsgType.BINARY:
                            await upstream.send_bytes(msg.data)
                        else:
                            break

                tasks = [asyncio.create_task(down()), asyncio.create_task(up())]
                try:
                    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                if upstream.closed and upstream.close_code and not ws.closed:
                    await ws.close(code=upstream.close_code, message=b"")
        except (TimeoutError, ConnectionError, ClientError):
            if not ws.closed:
                await ws.close(code=1013, message=b"Reconnecting")
        finally:
            tenant.streams.pop(ws, None)
            if not ws.closed:
                await ws.close()
        return ws

    async def watch(app):
        async def streams():
            beat = 0
            while True:
                await asyncio.sleep(CHECK_STREAMS)
                beat += 1
                for tenant in list(tenants.values()):
                    live = set(tenant.streams.values())
                    dead = {sid for sid in live if not accounts.alive(sid)}
                    if dead:
                        await tenant.close_streams(only=dead)
                    if beat % 60 == 0:
                        for sid in live - dead:
                            accounts.keep_alive(sid)

        async def sweep():
            # A player revoked while this server was stopped may still hold a VM.
            await release_orphans(accounts, units, stop)
            while True:
                revoked = accounts.revoked_users()
                for user_id in [u for u in tenants if u in revoked]:
                    await retire(tenants.pop(user_id), release=True)
                await asyncio.sleep(SWEEP_SECONDS)

        tasks = [asyncio.create_task(streams()), asyncio.create_task(sweep())]
        yield
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for tenant in list(tenants.values()):
            await tenant.stop()
        tenants.clear()

    app = web.Application(middlewares=[protect], client_max_size=4096)
    app[TENANTS] = tenants
    app.on_response_prepare.append(headers)
    app.cleanup_ctx.append(watch)
    app.router.add_post(device_grants.AUTHORIZE, oauth)
    app.router.add_post(device_grants.TOKEN, oauth)
    app.router.add_post("/account/pair", pairing)
    app.router.add_get("/", index)
    app.router.add_get("/account/session", whoami)
    app.router.add_post("/account/start", start)
    app.router.add_get("/account/callback", callback)
    app.router.add_get("/account/devices", devices)
    app.router.add_post("/account/devices/remove", remove_device)
    app.router.add_post("/account/signout", signout)
    app.router.add_post("/account/signout-everywhere", everywhere)
    app.router.add_get("/api/library", proxy)
    app.router.add_get("/api/status", proxy)
    app.router.add_get("/api/keyboards", proxy)
    app.router.add_post("/api/{method}", proxy)
    app.router.add_get("/art/{file}", proxy)
    app.router.add_get("/stream/{sid}", stream)
    app.router.add_get("/{file}", static)
    return app


async def release_orphans(accounts, units=player_vms, stop=stop_unit):
    """Stop VM units whose player was revoked or no longer exists.

    units lists the player units this server owns. Only the host's real server
    may pass the default. Tests and trials with their own account store pass
    their own units, or they would stop every other player's VM on the host.
    """
    active = {u["id"] for u in accounts.users() if not u["revoked"]}
    for name in units():
        player = identity.owner(name)
        if player not in active:
            await stop(name)


def listener(config, settings):
    listen = config.get("listen") or {}
    if listen.get("socket") is True:
        directory = RUNTIME / "virtax-gaming"
        directory.mkdir(mode=0o700, exist_ok=True)
        path = directory / "players.sock"
        with contextlib.suppress(FileNotFoundError):
            path.unlink()
        return {"path": str(path)}
    certificate, key = listen.get("certificate"), listen.get("key")
    if not certificate or not key:
        raise ValueError("Set listen.certificate and listen.key, or listen.socket for an HTTPS proxy")
    from tools.launcher.oidc_test_provider import server_context

    port = listen.get("port", 8446)
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError("Use an unprivileged listen.port")
    return {
        "host": listen.get("host", "127.0.0.1"),
        "port": port,
        "ssl_context": server_context(certificate, key),
    }


def serve(path=CONFIG / "accounts.json"):
    import fcntl

    settings = load_settings(path)
    if settings is None:
        raise SystemExit("Player accounts are off. See examples/launcher/ACCOUNTS.md to turn them on.")
    os.umask(0o077)
    state = Path.home() / ".local/state/virtax-gaming/launcher"
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (state / "players.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise SystemExit("The player server is already running.") from exc
        accounts = Accounts()
        provider = Provider(
            settings.issuer,
            settings.client_id,
            settings.redirect_uri,
            client_secret=settings.client_secret,
            ca_file=settings.ca_file,
        )
        web.run_app(
            application(settings, accounts, provider),
            access_log=None,
            shutdown_timeout=3,
            **listener(read(Path(path)), settings),
        )


def admin(argv=None):
    import argparse

    parser = argparse.ArgumentParser(prog="python -m tools.launcher.players")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("serve", help="run the player server (needs accounts.json)")
    invite = commands.add_parser("invite", help="create a single-use invite")
    invite.add_argument("--label", required=True, help="your name for this player, up to 40 characters")
    invite.add_argument("--game", action="append", required=True, help="a VM game ID; repeat for more")
    invite.add_argument("--hours", type=float, default=24, help="hours until it expires, up to 168")
    commands.add_parser("list", help="show players and invites")
    cancel = commands.add_parser("cancel-invite", help="cancel an unused invite")
    cancel.add_argument("id")
    revoke = commands.add_parser("revoke", help="remove a player, end their sessions and VMs")
    revoke.add_argument("player")
    grant = commands.add_parser("grant", help="replace the games a player may play")
    grant.add_argument("player")
    grant.add_argument("--game", action="append", required=True)
    signout = commands.add_parser("sign-out", help="sign a player out on every device")
    signout.add_argument("player")
    args = parser.parse_args(argv)
    if args.command == "serve":
        return serve()
    settings = load_settings()
    accounts = Accounts()

    def check_games(games):
        library_settings, apps, _ = Library().load()
        isolated = set(vm_games(library_settings, apps))
        if missing := sorted(set(games) - isolated):
            raise SystemExit(f"Only games that run in a Virtax VM can be shared: {', '.join(missing)}")

    match args.command:
        case "invite":
            if settings is None:
                raise SystemExit("Turn on player accounts in accounts.json before inviting anyone.")
            check_games(args.game)
            code = accounts.invite(args.game, name=args.label, lifetime=round(args.hours * 3600))
            # The code is shown once. The fragment never reaches a server log.
            print(f"{settings.origin}/invite#{code}")
        case "list":
            print(json.dumps({"players": accounts.users(), "invites": accounts.invites()}, indent=2))
        case "cancel-invite":
            print("Cancelled." if accounts.revoke_invite(args.id) else "No open invite with that ID.")
        case "revoke":
            if not accounts.revoke_user(args.player):
                raise SystemExit("No active player with that ID.")
            asyncio.run(release_orphans(accounts))
            print("Revoked. Their streams close within seconds and their VMs are released.")
        case "grant":
            check_games(args.game)
            print(
                "Updated." if accounts.grant(args.player, args.game) else "No active player with that ID."
            )
        case "sign-out":
            print(f"Ended {accounts.end_all(args.player)} sessions.")


if __name__ == "__main__":
    admin()
