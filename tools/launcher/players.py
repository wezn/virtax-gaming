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
import html
import json
import os
import secrets
import socket
import sqlite3
import time
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import ClientError, ClientSession, ClientTimeout, TCPConnector, WSMsgType, web

from tools.launcher import device_grants, flight_save, identity, player_listener, player_profile, server
from tools.launcher.accounts import AccessDenied, Accounts, AlreadyEnrolled, SessionEnded
from tools.launcher.library import CONFIG, PLAY, ROOT, RUNTIME, Library, read
from tools.launcher.oidc import Provider, ProviderError
from tools.launcher.standby import Standby

COOKIE = "__Host-virtax"
LOGIN = "__Host-virtax-login"
CSRF = "X-Virtax-CSRF"
ACTION = "X-Virtax-Action"  # Loopback only. Never copy an incoming value.
PAGES = {"signin.html", "account.html", "account.js", "account.css", "session.js"}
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
    "enrolled": "This account is already registered. Reopen the invite with a different account.",
    "invite": "This invite link is no longer valid. Ask for a new one.",
    "revoked": "This account no longer has access.",
    "storage": (
        "Private storage is unavailable. Ask the host to check it. "
        "If you were joining, reopen the original invite to try again."
    ),
    "mismatch": "Confirm with the same account you used to sign in.",
}


@dataclass(frozen=True, repr=False)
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
    player_launcher: str = "off"

    def __post_init__(self):
        player_profile.configured(self.player_launcher)

    @property
    def host(self):
        return urlsplit(self.origin).netloc.lower()

    @property
    def redirect_uri(self):
        return self.origin + "/account/callback"


def load_settings(path=CONFIG / "accounts.json"):
    """Return Settings, or None while player accounts are off (the default)."""
    return parse_settings(read(Path(path)))


def parse_settings(config, *, disabled=False):
    """Return None while accounts are off. An offline check also reads a disabled draft."""
    if not config:
        return None
    if not isinstance(config, dict):
        raise ValueError("Check accounts.json. It must contain a JSON object.")
    if config.get("enabled") is not True and not disabled:
        return None
    origin = config.get("origin", "")
    parts = urlsplit(origin if isinstance(origin, str) else "")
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
    provider = config.get("provider")
    if not isinstance(provider, dict):
        provider = {}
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
        config.get("player_launcher", "off"),
    )


def vm_games(settings, apps, *, config=CONFIG / "library.json"):
    """Only titles that run in a disposable Virtax VM can be isolated per player."""
    return [
        machine.game
        for machine in server.configured_games(settings, apps, config=config)
        if apps[machine.game].kind == "game"
    ]


class PlayerLibrary(Library):
    """A player's view of the host catalog: granted VM games, private favorites."""

    def __init__(self, user, storage, config=CONFIG / "library.json", *, launcher=None):
        super().__init__(config, Path(storage) / identity.SHELF)
        self.user = user
        self.launcher = launcher

    def read_shelf(self):
        with identity.verified(self.state.parent, self.user.id) as folder:
            return identity.shelf_at(folder, self.user.id)

    def write_shelf(self, shelf):
        with identity.verified(self.state.parent, self.user.id) as folder:
            identity.publish_shelf(folder, self.user.id, shelf)

    def load(self):
        # No host shelf, store discovery or imports in the player process.
        settings, apps = self.catalog()
        shelf = self.shelf()
        allowed = set(vm_games(settings, apps, config=self.config)) & set(self.user.games)
        apps = {
            key: replace(
                app,
                via=player_profile.LABEL if self.launcher and key == player_profile.GAME else app.via,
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
                try:
                    return super().edit(change)
                except OSError:
                    raise ValueError(
                        "Could not update your private shelf. Ask the host to check storage."
                    ) from None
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
    """Stop only a unit whose private state confirms the expected owner and game."""
    player = identity.owner(name)
    game = name.removeprefix(f"{identity.PREFIX}{player}-")
    if identity.unit(player, game) != name:
        raise ValueError("Invalid player unit")
    root = RUNTIME / name
    if identity.vm_state(root, player, game) is None:
        if root.exists(follow_symlinks=False):
            raise OSError("Player VM state is unavailable")
        return  # Already released.
    await server.run("systemctl", "--user", "stop", f"{name}.service")
    if root.exists(follow_symlinks=False):
        raise OSError("Player service did not stop")


def player_vms():
    # Admission can be conservative. Orphan cleanup still needs published state.
    return [p.parent.name for p in RUNTIME.glob(f"{identity.PREFIX}*/state.json")]


class Capacity:
    """One host GPU. Admit a new player VM only below the host's limit."""

    def __init__(self, settings, *, count=player_reservations, owner=owner_playing):
        self.settings = settings
        self.accounts = None
        self.count = count
        self.owner = owner
        self.lock = asyncio.Lock()

    @contextlib.asynccontextmanager
    async def admit(self, player, game=None, *, check_access=None):
        # Hold the same lock until the new service has published its state.
        # Count reservations, including paused games, across devices and
        # server restarts. No per-browser counter can track their lifetime.
        async with self.lock:
            if check_access:
                check_access()
            if self.settings.yield_to_owner and self.owner():
                raise ValueError("The host is playing right now. Try again later.")
            machines = self.count()
            if len(machines) >= self.settings.max_vms:
                raise ValueError("Every game machine is in use. Try again later.")
            limit = self.settings.max_vms_per_player
            if self.accounts is not None:
                # Grants may have changed while another service was starting.
                user = self.accounts.user(player)
                if not user or game not in user.games:
                    raise ValueError("This game is no longer available.")
                if user.quota is not None:
                    limit = min(limit if limit is not None else self.settings.max_vms, user.quota)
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

    async def enable(self, *, check_access=None, **kwargs):
        async with self.capacity.admit(self.player, self.game, check_access=check_access):
            await super().enable(**kwargs)


class Tenant:
    """A player's private launcher instance on a loopback port with its own key."""

    def __init__(
        self, user, storage, capacity, *, config=CONFIG / "library.json", standby=None, launcher="off"
    ):
        self.user = user
        self.games = user.games
        self.token = secrets.token_urlsafe(32)
        launcher = player_profile.configured(launcher)
        self.library = PlayerLibrary(user, storage, config, launcher=launcher)
        self.guard = contextlib.ExitStack()
        settings, apps = self.library.catalog()
        allowed = [key for key in vm_games(settings, apps, config=config) if key in user.games]
        if standby:
            make = lambda key: standby(user.id, key)  # noqa: E731
        else:
            make = lambda key: PlayerStandby(user.id, key, capacity, config=config)  # noqa: E731
        self.machines = [make(key) for key in allowed]
        for flight in self.machines:
            if flight.game != player_profile.GAME:
                continue
            if launcher:
                flight.profile = player_profile.Profile(storage, user.id)
            # Old guest builds and all other titles keep the ordinary VM path.
            if settings.get("virtax_slipstream_saves") is True:
                with contextlib.suppress(OSError):
                    if build := flight_save.build_id():
                        flight.saves = flight_save.Slot(Path(storage), user.id, build)
        self.socket = socket.socket()
        self.socket.bind(("127.0.0.1", 0))
        self.port = self.socket.getsockname()[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.actions = {}
        self.app = server.application(
            self.port,
            self.token,
            library=self.library,
            sessions=HostOnly(),
            standby=self.machines,
            authorize=self.authorize,
        )
        self.runner = None
        self.client = None
        self.streams = {}

    async def start(self):
        _, folder = self.guard.enter_context(identity.locked(self.library.state.parent, self.user.id))
        identity.publish_contract(folder, self.user.contract())
        self.runner = web.AppRunner(self.app, access_log=None, shutdown_timeout=2)
        await self.runner.setup()
        await web.SockSite(self.runner, self.socket).start()
        self.client = ClientSession(
            connector=TCPConnector(limit=32),
            timeout=ClientTimeout(total=None, sock_connect=5),
            auto_decompress=False,
        )
        return self

    def authorize(self, request):
        allowed = self.actions.get(request.headers.get(ACTION))
        return allowed is not None and allowed()

    @contextlib.asynccontextmanager
    async def forward(self, request, allowed, *, stream=False, body=None):
        """Tie queued commands to the device until this loopback request exits.

        The private library gets a fresh local reference and its own key.
        The player's cookie, bearer and session ID stay at the gateway.
        """
        headers = {
            "Host": f"127.0.0.1:{self.port}",
            "Origin": self.base,
            "Authorization": f"Bearer {self.token}",
        }
        target = self.base + request.path_qs
        key = None
        if stream or request.method == "POST":
            key = headers[ACTION] = secrets.token_urlsafe(24)
            self.actions[key] = allowed
        try:
            if stream:
                connection = self.client.ws_connect(
                    target, headers=headers, max_msg_size=16 << 20, compress=0, autoping=True
                )
            else:
                headers.update(
                    {k: request.headers[k] for k in ("Content-Type", "Accept") if k in request.headers}
                )
                connection = self.client.request(
                    request.method, target, data=body, headers=headers, allow_redirects=False
                )
            async with connection as upstream:
                yield upstream
        finally:
            if key:
                self.actions.pop(key, None)

    async def close_streams(self, code=4401, message=b"Signed out", only=None):
        targets = [ws for ws, sid in list(self.streams.items()) if only is None or sid in only]
        await asyncio.gather(
            *(ws.close(code=code, message=message) for ws in targets), return_exceptions=True
        )

    async def release(self, allowed=()):
        """End this player's withdrawn games, including paused machines."""
        for machine in self.machines:
            if machine.game in allowed:
                continue
            with contextlib.suppress(ValueError, OSError):
                state = machine.state()
                if state.get("session"):
                    await machine.end(state["session"]["sid"], release=True)
                    state = machine.state()
                if state["phase"] not in ("off", "releasing", "unavailable") and state.get("ticket"):
                    await machine.disable(state["ticket"])

    async def stop(self):
        self.actions.clear()
        try:
            await self.close_streams()
            if self.client:
                await self.client.close()
            if self.runner:
                await self.runner.cleanup()
        finally:
            self.socket.close()
            self.guard.close()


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
    capacity.accounts = accounts
    tenants = {}
    building = {}
    closing = set()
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
            if not match:
                raise web.HTTPUnauthorized()
            token = match[1]
        else:
            token = request.cookies.get(COOKIE, "")
        # Tabs share cookies. A read from an old tab must never use the
        # library or devices of a newer sign-in. Player pages also bind
        # their initial session lookup, in case scripts load after a switch.
        write = request.method != "GET" and route is not start
        bound_read = not authorization and (
            route in (proxy, devices) or (route is whoami and CSRF in request.headers)
        )
        csrf = None
        if write or bound_read or (route is start and CSRF in request.headers):
            values = request.headers.getall(CSRF, [])
            csrf = values[0] if len(values) == 1 else ""
        try:
            session = accounts.resolve(
                token,
                rotate=False,
                native_origin=settings.origin if authorization else None,
                csrf=csrf,
            )
        except AccessDenied:
            if request.method == "GET":
                raise web.HTTPUnauthorized() from None
            raise web.HTTPForbidden() from None
        if (authorization or write) and not session:
            raise web.HTTPUnauthorized()
        request[SESSION] = session
        response = await handler(request)
        # A handler can fail, wait for another tab or lose its connection.
        # Keep the current cookie valid until we have a response to carry
        # its successor. Only a due browser session needs this second check.
        if (
            session
            and session.rotation_due
            and isinstance(response, web.Response)
            and 200 <= response.status < 300
            and not response.prepared
            and COOKIE not in response.cookies
            and request.transport is not None
            and not request.transport.is_closing()
        ):
            # A parallel response, account switch or sign-out wins. If the
            # store is busy, retry on the next request without losing a result.
            with contextlib.suppress(AccessDenied, sqlite3.Error):
                renewed = accounts.resolve(token, csrf=session.csrf, touch=False)
                if renewed and renewed.token:
                    set_session_cookie(response, renewed.token, renewed)
        return response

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

    async def tenant_for(session, *, fresh=False):
        player = session.user.id
        # A bodyless read reaches here directly from resolve() without
        # yielding. Reuse that check only for an already running library.
        if fresh and (current := tenants.get(player)) and current.games == session.user.games:
            return current
        # Read again after body upload or a wait for another build. Do not
        # republish a stale grant or recreate storage after revocation.
        async with building.setdefault(player, asyncio.Lock()):
            if not (user := accounts.session_user(session.id)) or user.id != player:
                raise web.HTTPUnauthorized()
            current = tenants.get(player)
            if current and current.games == user.games:
                return current
            if current:
                await retire(current, user.games)
                if not (user := accounts.session_user(session.id)) or user.id != player:
                    raise web.HTTPUnauthorized()
            try:
                path = storage(player)
            except (OSError, ValueError):
                raise web.HTTPServiceUnavailable() from None
            tenant = Tenant(
                user, path, capacity, config=config, standby=standby, launcher=settings.player_launcher
            )
            try:
                await tenant.start()
                if user != accounts.session_user(session.id):
                    raise web.HTTPUnauthorized()
            except (OSError, ValueError):
                await tenant.stop()
                raise web.HTTPServiceUnavailable() from None
            except BaseException:
                await tenant.stop()
                raise
            tenants[player] = tenant
            return tenant

    async def retire(tenant, allowed):
        tenants.pop(tenant.user.id, None)
        try:
            if allowed:
                await tenant.close_streams(code=4004, message=b"Library changed")
            else:
                await tenant.close_streams()
            await tenant.release(allowed)
        finally:
            await tenant.stop()

    templates = {name: static_file(name).read_text() for name in ("index.html", "account.html")}

    def private_page(name, session):
        # No account labels or login cookies in the HTML. Supply just the
        # page's session check, under the same no-store policy as the API.
        tag = f'<meta name="virtax-session" content="{html.escape(session.csrf)}">'
        return web.Response(
            text=templates[name].replace("</head>", tag + "</head>", 1), content_type="text/html"
        )

    async def index(request):
        if not request[SESSION]:
            return redirect("/signin")
        return private_page("index.html", request[SESSION])

    async def static(request):
        name = request.match_info["file"]
        if name in {"manrope-latin-wght-normal.woff2", "space-grotesk-latin-wght-normal.woff2"}:
            return web.FileResponse(ROOT / "web/fonts" / name)
        if name in ("signin", "invite"):
            return web.FileResponse(static_file("signin.html"))
        if name == "account":
            if not request[SESSION]:
                return redirect("/signin?account=1" if settings.native_pairing else "/signin")
            return private_page("account.html", request[SESSION])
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
            or (reauth and invite is not None)
            or type(remember) is not bool
            or type(reauth) is not bool
            or (invite is not None and not isinstance(invite, str))
        ):
            return server.error("Invalid request.")
        session = request[SESSION]
        if (choose or reauth) and (not session or CSRF not in request.headers):
            raise web.HTTPUnauthorized()
        if reauth:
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
                previous=session.id if session else None,
                reauth=reauth,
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
        # A different tab may have changed or ended this session while
        # the provider was open or its token response was in flight.
        previous = request[SESSION]
        if pending.previous != (previous.id if previous else None) or (
            previous and not accounts.alive(previous.id)
        ):
            return failed("expired")
        issuer, subject = claims["iss"], claims["sub"]
        if pending.reauth:
            if not previous:
                return failed("expired")
            try:
                user = accounts.sign_in(issuer, subject)
                if user.id != previous.user.id:
                    return failed("mismatch")
                # The provider just confirmed a fresh sign-in. Count it from now.
                confirmed = int(clock())
                token = accounts.reauthenticated(previous.id, confirmed)
            except AccessDenied:
                return failed("mismatch")
            except (OSError, sqlite3.Error, ValueError):
                return failed("storage")
            if not token:
                return failed("expired")
            response = redirect("/account?confirmed=1")
            set_session_cookie(response, token, replace(previous, auth_time=confirmed))
            clear_cookie(response, LOGIN)
            return response
        try:
            token, session = accounts.browser_sign_in(
                issuer,
                subject,
                invite=pending.invite,
                previous=previous,
                remember=pending.remember,
                auth_time=claims["auth_time"],
                agent=request.headers.get("User-Agent", ""),
            )
        except SessionEnded:
            return failed("expired")
        except AlreadyEnrolled:
            return failed("enrolled")
        except (OSError, sqlite3.Error, ValueError):
            return failed("storage")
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
        response = redirect("/account" if pending.account else "/")
        set_session_cookie(response, token, session)
        clear_cookie(response, LOGIN)
        if previous:
            close_session_streams({previous.id})
        return response

    def close_session_streams(session_ids):
        # Revocation is committed. Start closing the affected viewers now,
        # but never hold up a browser cookie behind a slow socket. A later
        # sign-in could finish first and have its cookie cleared or replaced.
        pending = asyncio.gather(
            *(t.close_streams(only=session_ids) for t in list(tenants.values())),
            return_exceptions=True,
        )
        closing.add(pending)
        pending.add_done_callback(closing.discard)
        return pending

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
                "expires": session.expires,
                "recent": session.recent(int(clock())),
            }
        )

    async def signout(request):
        session = require(request)
        accounts.end_session(session.id)
        pending = close_session_streams({session.id})
        response = web.json_response({"ok": True})
        if session.native:
            await pending
        else:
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
        # A lost browser can hold the body open across its own removal.
        if not accounts.alive(session.id):
            raise web.HTTPUnauthorized()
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
        close_session_streams(ids)
        response = web.json_response({"ok": True})
        clear_cookie(response, COOKIE)
        return response

    def loss(session, tenant):
        try:
            user = accounts.session_user(session.id)
            if not user or user.id != tenant.user.id:
                return 4401
            if user.games != tenant.games:
                return 4004
        except sqlite3.Error:
            return 4401
        return None

    async def proxy(request):
        session = require(request)
        if request.method == "POST" and request.match_info.get("method") not in PROXIED:
            return server.error("Only the host can do that.", 403)
        body = await request.read() if request.can_read_body else None
        tenant = await tenant_for(session, fresh=body is None and request.method == "GET")
        try:
            async with tenant.forward(
                request, lambda: loss(session, tenant) is None, body=body
            ) as upstream:
                payload = await upstream.read()
                # Even an ordinary read can queue behind other connections.
                if denied := loss(session, tenant):
                    if denied == 4004:
                        return server.error("Your library changed. Refresh and try again.", 409)
                    # The desktop renews and repeats a 401. A write can have
                    # committed before the bearer expired. If the device
                    # still exists, require a fresh read before another try.
                    if (
                        session.native
                        and request.method == "POST"
                        and any(row["id"] == session.id for row in accounts.devices(session.user.id))
                    ):
                        return server.error("Check your library before trying again.", 409)
                    raise web.HTTPUnauthorized()
                response = web.Response(status=upstream.status, body=payload)
                if "Content-Type" in upstream.headers:
                    response.headers["Content-Type"] = upstream.headers["Content-Type"]
                return response
        except ClientError:
            return server.error("Your library is restarting. Try again in a moment.", 503)
        except sqlite3.Error:
            raise web.HTTPServiceUnavailable() from None

    async def stream(request):
        session = require(request)
        tenant = await tenant_for(session)
        ws = web.WebSocketResponse(max_msg_size=512, heartbeat=10, compress=False, timeout=1)
        await ws.prepare(request)
        tenant.streams[ws] = session.id

        code = 1000
        try:
            first = await ws.receive(timeout=5)
            if first.type != WSMsgType.TEXT or not secrets.compare_digest(
                first.data.encode(), session.csrf.encode()
            ):
                await ws.close(code=1008)
                return ws
            if denied := loss(session, tenant):
                await ws.close(code=denied)
                return ws
            async with tenant.forward(
                request, lambda: not ws.closed and loss(session, tenant) is None, stream=True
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
                if upstream.closed and upstream.close_code:
                    code = upstream.close_code
        except (TimeoutError, ConnectionError, ClientError):
            code = 1013
        finally:
            tenant.streams.pop(ws, None)
            if not ws.closed:
                # An operator can stop the VM before the next stream check.
                # A revoked device must not interpret that as a reconnect.
                await ws.close(code=loss(session, tenant) or code)
        return ws

    async def watch(app):
        async def check_streams(tenant, beat):
            live = set(tenant.streams.values())
            if not live:
                return
            try:
                user = accounts.user(tenant.user.id)
                if user and user.games != tenant.games:
                    # Withdraw the viewer lease without discarding a valid device grant.
                    await tenant.close_streams(code=4004, message=b"Library changed")
                    return
                if not user:
                    dead = live
                else:
                    dead = {sid for sid in live if not accounts.alive(sid)}
                    if beat % 60 == 0:
                        for sid in live - dead:
                            accounts.keep_alive(sid)
            except sqlite3.Error:
                dead = live
            if dead:
                await tenant.close_streams(only=dead)

        async def streams():
            beat = 0
            while True:
                await asyncio.sleep(CHECK_STREAMS)
                beat += 1
                await asyncio.gather(*(check_streams(t, beat) for t in list(tenants.values())))

        async def reconcile(player):
            async with building[player]:
                tenant = tenants.get(player)
                current = accounts.user(player)
                allowed = current.games if current else ()
                if tenant and tenant.games != allowed:
                    await retire(tenant, allowed)

        async def sweep():
            # Recover paused services even when expiry or removal happened
            # while offline. Only the initial recovery includes unknown IDs.
            startup, retry = True, set()
            while True:
                try:
                    await asyncio.gather(*(reconcile(p) for p in list(tenants)))
                    retry = await release_orphans(accounts, units, stop, startup=startup, retry=retry)
                    startup = False
                except (OSError, sqlite3.Error, ValueError):
                    # Stream checks continue independently. Retry on next sweep.
                    pass
                await asyncio.sleep(SWEEP_SECONDS)

        tasks = [asyncio.create_task(streams()), asyncio.create_task(sweep())]
        yield
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, *closing, return_exceptions=True)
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


async def release_orphans(accounts, units=player_vms, stop=stop_unit, *, startup=True, only=None, retry=()):
    """Stop withdrawn VM units, returning the names that still need a retry.

    units lists the player units this server owns. Only the host's real server
    may pass the default. Tests and trials with their own account store pass
    their own units, or they would stop every other player's VM on the host.
    """
    grants = accounts.grants()
    pending = set()
    for name in units():
        player = identity.owner(name)
        if not player or not identity.PLAYER.fullmatch(player) or (only and player != only):
            continue
        game = name.removeprefix(f"{identity.PREFIX}{player}-")
        if not identity.ID.fullmatch(game) or identity.unit(player, game) != name:
            continue
        # A failed startup stop must not extend the initial sweep to new
        # unknown players. Retry only the exact units that were present.
        if player not in grants and not startup and name not in retry:
            continue
        if game not in grants.get(player, ()):
            # A previous stop may have taken long enough for a new grant.
            user = accounts.user(player)
            if not user or game not in user.games:
                try:
                    await stop(name)
                except (OSError, ValueError):
                    pending.add(name)
    return pending


def prepare(path, *, disabled=False):
    """Validate everything serve needs without opening a listener or contacting a provider."""
    try:
        config = read(Path(path))
    except ValueError:
        raise ValueError("Check accounts.json. It must be valid UTF-8 JSON.") from None
    settings = parse_settings(config, disabled=disabled)
    if settings is None:
        raise SystemExit("Player accounts are off. See examples/launcher/ACCOUNTS.md to turn them on.")
    tls = player_listener.options(config)
    provider = Provider(
        settings.issuer,
        settings.client_id,
        settings.redirect_uri,
        client_secret=settings.client_secret,
        ca_file=settings.ca_file,
    )
    return config, settings, tls, provider


def check(path, config):
    """Summarize a configuration without accounts, runtime files, addresses or secrets."""
    try:
        draft, settings, tls, _ = prepare(path, disabled=True)
    except OSError:
        raise ValueError(
            "Check that accounts.json and the secret and certificate files it names are readable."
        ) from None
    catalog, apps = Library(config).catalog()
    games = sorted(vm_games(catalog, apps, config=config))
    return {
        "enabled": draft.get("enabled") is True,
        "listener": "tls" if tls else "proxy socket",
        "games": games,
        "max_vms": settings.max_vms,
        "max_vms_per_player": settings.max_vms_per_player,
        "yield_to_owner": settings.yield_to_owner,
        "native_pairing": settings.native_pairing,
        "player_launcher": settings.player_launcher,
        "slipstream_saves": "slipstream" in games and catalog.get("virtax_slipstream_saves") is True,
    }


def serve(path=CONFIG / "accounts.json"):
    mask = os.umask(0o077)
    try:
        _, settings, tls, provider = prepare(path)
        state = Path.home() / ".local/state/virtax-gaming/launcher"
        with player_listener.bind(tls, RUNTIME, state) as address:
            web.run_app(
                application(settings, Accounts(), provider),
                access_log=None,
                print=lambda _: print("Player service ready. Press Ctrl+C to stop.", flush=True),
                shutdown_timeout=3,
                **address,
            )
    except (OSError, sqlite3.Error):
        raise SystemExit(
            "Could not start the player service. Check private storage and the listener. "
            "For a proxy, verify that the runtime directory is private and the socket path is free."
        ) from None
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    finally:
        os.umask(mask)


def invite_file(path, url):
    """Never overwrite a link, follow a symlink or print a secret to a pipe."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    with os.fdopen(os.open(path, flags, 0o600), "w") as output:
        output.write(url + "\n")
        output.flush()
        os.fsync(output.fileno())


def admin(
    argv=None,
    *,
    accounts=None,
    settings_path=CONFIG / "accounts.json",
    config=CONFIG / "library.json",
    # Include reservations with no state so the CLI reports an unconfirmed stop.
    units=player_reservations,
    stop=stop_unit,
    reservations=player_reservations,
):
    import argparse
    import sys

    from tools.launcher.accounts import HOUR

    def seconds(value):
        try:
            return round(float(value) * HOUR)
        except (ValueError, OverflowError):
            raise argparse.ArgumentTypeError("Choose a duration in hours.") from None

    parser = argparse.ArgumentParser(prog="python -m tools.launcher.players")
    commands = parser.add_subparsers(dest="command", required=True)

    def player_command(name, description):
        command = commands.add_parser(name, help=description)
        command.add_argument("player", help="player ID from list")
        return command

    commands.add_parser("serve", help="run the player server (needs accounts.json)")
    commands.add_parser("check", help="validate the configuration without starting anything")
    commands.add_parser("games", help="list the VM game IDs available to grant")
    invite = commands.add_parser("invite", help="create a single-use invite")
    invite.add_argument("--label", required=True, help="a private nickname of up to 40 characters")
    invite.add_argument("--game", action="append", required=True, help="a VM game ID, repeat for more")
    invite.add_argument("--hours", type=seconds, default=24 * HOUR, help="hours to redeem, up to 168")
    invite.add_argument("--access-hours", type=seconds, help="hours of access from redemption")
    invite.add_argument("--max-vms", type=int, help="additional VM limit for this account")
    invite.add_argument("--output", type=Path, help="write the link to a new private file")
    commands.add_parser("list", help="show players and invites")
    cancel = commands.add_parser("cancel-invite", help="cancel an unused invite")
    cancel.add_argument("id")
    player_command("revoke", "remove access and end this player's sessions and VMs")
    grant = player_command("grant", "replace the games a player may play")
    grant.add_argument("--game", action="append", required=True)
    quota = player_command("quota", "limit new VM starts for one player")
    limit = quota.add_mutually_exclusive_group(required=True)
    limit.add_argument("--max-vms", type=int, help="0 to 8, still subject to host limits")
    limit.add_argument("--inherit", action="store_true", help="use the host limits alone")
    expiry = player_command("expire", "set a deadline for an active player")
    expiry.add_argument("--hours", type=seconds, required=True, help="hours of access from now")
    player_command("devices", "list this player's active devices")
    remove = player_command("remove-device", "sign out one lost device")
    remove.add_argument("device", help="device ID from devices")
    player_command("sign-out", "sign a player out on every device")
    purge = player_command("purge", "preview removal of one revoked player and their private files")
    purge.add_argument("--confirm", help="repeat the player ID to permanently delete the data")
    args = parser.parse_args(argv)
    if args.command == "serve":
        return serve(settings_path)

    def show(data):
        print(json.dumps(data, indent=2))

    def active(changed):
        if not changed:
            raise SystemExit("No active player with that ID.")

    try:
        if args.command == "check":
            return show(check(settings_path, config))
        if args.command in ("invite", "grant", "games"):
            isolated = sorted(vm_games(*Library(config).catalog(), config=config))
            if args.command == "games":
                return show(isolated)
            if set(args.game) - set(isolated):
                raise SystemExit("Only IDs shown by the games command can be shared.")
        if args.command == "invite":
            settings = load_settings(settings_path)
            if settings is None:
                raise SystemExit("Turn on player accounts in accounts.json before inviting anyone.")
            if not args.output and not sys.stdout.isatty():
                raise SystemExit("Use --output with a new private file to keep the invite out of logs.")
        # Device removal and revocation also work if the server is disabled.
        accounts = accounts or Accounts()
        if hasattr(args, "player"):
            identity.check(args.player)
        match args.command:
            case "invite":
                code = accounts.invite(
                    args.game,
                    name=args.label,
                    lifetime=args.hours,
                    access=args.access_hours,
                    quota=args.max_vms,
                )
                link = f"{settings.origin}/invite#{code}"
                try:
                    if args.output:
                        invite_file(args.output, link)
                        print("Invite saved. Share it privately and remove the file.")
                    else:
                        print(link, flush=True)
                except BaseException:
                    accounts.revoke_invite(code.partition(".")[0])
                    raise
            case "list":
                show({"players": accounts.users(), "invites": accounts.invites()})
            case "cancel-invite":
                if not accounts.revoke_invite(args.id):
                    raise SystemExit("No open invite with that ID.")
                print("Cancelled.")
            case "revoke" | "grant":
                if args.command == "revoke":
                    active(accounts.revoke_user(args.player))
                else:
                    active(accounts.grant(args.player, args.game))
                try:
                    pending = bool(
                        asyncio.run(release_orphans(accounts, units, stop, startup=False, only=args.player))
                    )
                except (OSError, sqlite3.Error, ValueError):
                    pending = True
                if pending:
                    raise SystemExit(
                        "Access updated. Could not confirm every VM shutdown. "
                        "Check the player's services and retry the command."
                    )
                print("Access updated. Withdrawn games will close.")
            case "quota":
                active(accounts.set_quota(args.player, args.max_vms))
                print("Updated for new starts. Existing machines keep their places.")
            case "expire":
                active(accounts.expire(args.player, args.hours))
                print("Access deadline updated.")
            case "devices":
                active(accounts.user(args.player))
                show(accounts.devices(args.player))
            case "remove-device":
                if not accounts.end_session(args.device, user_id=args.player):
                    raise SystemExit("No such device for that player.")
                print("Device signed out.")
            case "purge":
                from tools.launcher import player_cleanup

                show(
                    player_cleanup.purge(
                        accounts, args.player, reservations=reservations, confirm=args.confirm
                    )
                )
            case "sign-out":
                active(accounts.user(args.player))
                print(f"Ended {accounts.end_all(args.player)} sessions.")
    except (OSError, sqlite3.Error) as exc:
        raise SystemExit(
            "Could not complete the operation. Check private storage and list its status."
        ) from exc
    except ValueError as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    admin()
