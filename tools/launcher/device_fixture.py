"""Cookie-free native test client, only for disposable account stacks."""

from aiohttp import ClientSession, DummyCookieJar
from authlib.oauth2.rfc8628 import DEVICE_CODE_GRANT_TYPE

from tools.launcher import accounts_fixture as fx
from tools.launcher import device_grants as grants


class Native(fx.Browser):
    """Reuse the VM commands in the test browser with a separate bearer transport."""

    def __init__(self, stack):
        self.stack = stack
        self.http = ClientSession(cookie_jar=DummyCookieJar(), headers={"Origin": stack.origin})
        self.csrf = None

    async def form(self, path, data, **options):
        async with (
            ClientSession(cookie_jar=DummyCookieJar()) as client,
            client.post(
                self.url(path), ssl=self.stack.client_tls, data=data, allow_redirects=False, **options
            ) as reply,
        ):
            assert "Set-Cookie" not in reply.headers
            assert "no-store" in reply.headers["Cache-Control"]
            body = await reply.json() if reply.content_type == "application/json" else {}
            return reply.status, body

    async def request_code(self, *, remember=True):
        status, body = await self.form(
            grants.AUTHORIZE,
            {"client_id": grants.CLIENT, "scope": "play", "remember": str(remember).lower()},
        )
        if status != 200:
            raise RuntimeError("Test pairing failed")
        return body

    async def poll(self, code):
        return await self.form(
            grants.TOKEN,
            {"client_id": grants.CLIENT, "grant_type": DEVICE_CODE_GRANT_TYPE, "device_code": code},
        )

    async def renew(self, refresh):
        return await self.form(
            grants.TOKEN,
            {"client_id": grants.CLIENT, "grant_type": "refresh_token", "refresh_token": refresh},
        )

    async def use(self, tokens):
        self.http.headers["Authorization"] = "Bearer " + tokens["access_token"]
        response = await self.refresh()
        if response.status != 200:
            raise RuntimeError("Test grant rejected")
        return await response.json()

    async def pair(self, browser, *, remember=True):
        device = await self.request_code(remember=remember)
        reply = await browser.post("/account/pair", {"code": device["user_code"], "approve": True})
        if reply.status != 200:
            raise RuntimeError("Test approval failed")
        status, tokens = await self.poll(device["device_code"])
        if status != 200:
            raise RuntimeError("Test exchange failed")
        await self.use(tokens)
        return tokens
