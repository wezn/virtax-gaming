"""Pair this app with a player's account, as in examples/launcher/PLAYER-INTERFACES.md.

The player signs in with their own browser, which this app only opens. They type
a short code there and approve this device. The app never sees a password, cookie
or browser profile. Access tokens stay in memory. The refresh token is replaced
on every use and never sent twice.
"""

import asyncio
import re
import ssl
import time
from contextlib import suppress
from dataclasses import dataclass

import aiohttp
from yarl import URL

from ..access import Refused, SignedOut, document, no_redirect

CLIENT = "virtax-native"
SECRET = re.compile(r"[\x21-\x7e]{20,1024}")
CODE = re.compile(r"[A-Za-z0-9-]{4,20}")
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
# The request can't have reached the library, so nothing was spent.
UNSENT = (aiohttp.ClientConnectorError, aiohttp.ConnectionTimeoutError)


class Declined(Refused):
    """The player refused this device in the browser."""


class Expired(Refused):
    """The code ran out. Ask before starting again."""


class Unsupported(Refused):
    """A library without device pairing."""


@dataclass(frozen=True, repr=False)
class Code:
    user_code: str
    page: str
    expires: float


def library(address):
    """Accept an address, or a pasted library or invite link. Return origin and invite link."""
    address = address.strip()
    if address and "://" not in address:
        address = "https://" + address
    try:
        url = URL(address)
        if url.scheme != "https" or not url.host or url.user or url.password or not url.port:
            raise ValueError
        origin = str(url.origin())
    except (ValueError, UnicodeError):
        raise Refused("Enter your library's web address. It starts with https://") from None
    if url.path not in ("", "/", "/invite", "/signin", "/account") or url.query_string:
        raise Refused("Enter only the library's web address, or a whole invite link.")
    return origin, str(url) if url.path == "/invite" and url.raw_fragment else ""


async def send(origin, path, form, *, ca=None):
    """POST one form without cookies or redirects. Return the status and a small JSON object."""
    context = ssl.create_default_context(cafile=ca)
    context.keylog_filename = None
    trace = aiohttp.TraceConfig()
    trace.on_request_redirect.append(no_redirect)
    async with (
        aiohttp.ClientSession(
            cookie_jar=aiohttp.DummyCookieJar(),
            trace_configs=[trace],
            timeout=aiohttp.ClientTimeout(total=20, sock_connect=8),
            trust_env=False,
        ) as http,
        http.post(
            origin + path,
            data=form,
            ssl=context,
            headers={"Origin": origin},
            allow_redirects=False,
        ) as response,
    ):
        if response.content_type != "application/json":
            return response.status, {}
        raw = await response.content.read(65536)
        return response.status, document(raw)


class Device:
    """One paired device. changed receives each new refresh token, or None to forget it."""

    def __init__(self, origin, refresh, *, token=None, lifetime=0, ca=None, changed=None):
        self.origin, self.refresh, self.token, self.ca = origin, refresh, token, ca
        self.changed = changed
        self.due = time.time() + lifetime * 0.8
        self.lost = False
        self.task = None

    async def store(self, value):
        if self.changed:
            await self.changed(value)

    async def fresh(self):
        """Return a usable access token, renewing it well before it expires."""
        if self.lost:
            raise SignedOut("This device is signed out. Pair it again.")
        if not self.token or time.time() >= self.due:
            await self.renew(self.token)
        return self.token

    async def renew(self, used):
        """Replace both tokens once, however many requests ask for it together."""
        if self.lost:
            raise SignedOut("This device is signed out. Pair it again.")
        if used != self.token:
            return
        if not self.task or self.task.done():
            self.task = asyncio.create_task(self._renew())
        # Closing a page must not interrupt an exchange that spends the token.
        await asyncio.shield(self.task)

    async def _renew(self):
        refresh = self.refresh
        # Forget the token before sending it. If the app stops halfway, the
        # next start pairs again and never replays a token that may be spent.
        await self.store(None)
        form = {"grant_type": "refresh_token", "client_id": CLIENT, "refresh_token": refresh}
        try:
            status, reply = await send(self.origin, "/oauth/token", form, ca=self.ca)
        except UNSENT:
            await self.store(refresh)
            raise
        except BaseException as exc:
            self.lost = True
            raise SignedOut("The connection dropped during sign-in. Pair this device again.") from exc
        try:
            self.accept(status, reply)
        except SignedOut:
            self.lost = True
            raise
        await self.store(self.refresh)

    def accept(self, status, reply):
        token, refresh, lifetime = (reply.get(k) for k in ("access_token", "refresh_token", "expires_in"))
        if (
            status != 200
            or not all(isinstance(v, str) and SECRET.fullmatch(v) for v in (token, refresh))
            or str(reply.get("token_type")).lower() != "bearer"
            or reply.get("scope", "play") != "play"
            or type(lifetime) is not int
            or not 0 < lifetime <= 86400
        ):
            raise SignedOut("This device is no longer signed in. Pair it again.")
        self.token, self.refresh = token, refresh
        self.due = time.time() + lifetime * 0.8
        return self

    async def keep(self):
        """Renew during play. A stream stays open across renewals."""
        while not self.lost:
            await asyncio.sleep(min(15, max(0.05, self.due - time.time())))
            with suppress(aiohttp.ClientError, TimeoutError, OSError, Refused):
                await self.fresh()

    async def forget(self):
        self.lost = True
        self.token = self.refresh = None
        await self.store(None)


async def pair(origin, show, *, remember=False, ca=None, sleep=asyncio.sleep):
    """Ask for a code, show it and wait until the player approves it in their browser."""
    form = {"client_id": CLIENT, "scope": "play", "remember": "true" if remember else "false"}
    status, reply = await send(origin, "/oauth/device_authorization", form, ca=ca)
    if status == 404:
        raise Unsupported("This library doesn't support the desktop app. Play in your browser.")
    if status == 429:
        raise Refused("Too many sign-in attempts. Wait a minute and try again.")
    device, user, page = (reply.get(k) for k in ("device_code", "user_code", "verification_uri"))
    lifetime, interval = reply.get("expires_in"), reply.get("interval", 5)
    if (
        status != 200
        or not isinstance(device, str)
        or not SECRET.fullmatch(device)
        or not isinstance(user, str)
        or not CODE.fullmatch(user)
        or page != origin + "/account"
        or type(lifetime) is not int
        or not 0 < lifetime <= 3600
        or type(interval) is not int
        or not 0 <= interval <= 60
    ):
        raise Refused("The library sent an invalid sign-in reply.")
    end = time.monotonic() + lifetime
    show(Code(user, page, end))
    poll = {"grant_type": DEVICE_GRANT, "client_id": CLIENT, "device_code": device}
    while time.monotonic() + interval < end:
        await sleep(interval)
        try:
            status, reply = await send(origin, "/oauth/token", poll, ca=ca)
        except aiohttp.ClientConnectorCertificateError:
            raise
        except (aiohttp.ClientError, TimeoutError, OSError):
            interval = min(60, max(1, interval) * 2)
            continue
        error = reply.get("error")
        if status == 200:
            return Device(origin, None, ca=ca).accept(status, reply)
        if error == "slow_down":
            interval += 5
        elif error == "access_denied":
            raise Declined("This computer was refused. If you have many devices, remove an old one first.")
        elif error == "expired_token":
            break
        elif error != "authorization_pending" and status < 500:
            raise Refused("The library refused this sign-in. Try again.")
    raise Expired("The code expired. Get a new one to try again.")
