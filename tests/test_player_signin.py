"""Account handoff with a disposable HTTPS provider and real signed test responses."""

import asyncio
from urllib.parse import parse_qs, urlsplit

import pytest

from tools.launcher.accounts_fixture import Browser, frame, stack
from tools.launcher.oidc import Provider


async def test_each_explicit_sign_in_requests_fresh_authentication_at_the_provider():
    async with stack(native_pairing=True) as s, Browser(s) as browser:
        invite = s.invite()

        async def check(body, prompt):
            reply = await browser.post("/account/start", body)
            assert reply.status == 200
            url = (await reply.json())["url"]
            assert invite not in url
            query = parse_qs(urlsplit(url).query)
            assert query.get("max_age") == ["0"]
            assert query.get("prompt") == [prompt]
            assert query["code_challenge_method"] == ["S256"] and query["nonce"]

        await check({"invite": invite, "remember": True}, "select_account")
        await check({"remember": False}, "login")
        await browser.sign_in("alice", invite=invite)
        await check({"reauth": True}, "login")
        await check({"choose": True, "account": True}, "select_account")


@pytest.mark.parametrize("age", [None, 86400, 30, -3600])
async def test_missing_or_stale_authentication_cannot_redeem_an_invite_or_resume_a_login(age):
    async with stack() as s, Browser(s) as browser:
        invite = s.invite(["slipstream"], name="Alice")
        s.provider.authentication_age = age
        assert await browser.sign_in("alice", invite=invite) == (302, "/signin?error=provider")
        assert not s.accounts.users() and not browser.cookie()
        assert s.accounts.invites()[0]["state"] == "open"
        s.provider.authentication_age = 0
        assert await browser.sign_in("alice", invite=invite) == (302, "/")
        assert (await browser.post("/account/signout", {})).status == 200
        s.provider.authentication_age = age
        assert await browser.sign_in("alice") == (302, "/signin?error=provider")
        assert not browser.cookie() and (await browser.library())[0] == 401


async def test_an_enrolled_identity_does_not_open_its_library_with_someone_elses_invite():
    async with stack(b"card") as s, Browser(s) as alice, Browser(s) as bob:
        await alice.sign_in("alice", invite=s.invite(["range"], name="Alice"))
        _, _, stream = await alice.launch("range")
        try:
            assert await frame(stream)
            invite = s.invite(["slipstream"], name="Bob")
            assert await bob.sign_in("alice", invite=invite) == (302, "/signin?error=enrolled")
            assert not bob.cookie() and (await bob.library())[0] == 401
            assert await bob.sign_in("bob", invite=invite) == (302, "/")
            assert set((await bob.library())[1]["standby"]) == {"slipstream"}
            assert len(s.accounts.users()) == 2 and await frame(stream)
        finally:
            await stream.close()


@pytest.mark.parametrize("reauth", [False, True])
async def test_a_late_provider_reply_cannot_undo_browser_sign_out(monkeypatch, reauth):
    async with stack() as s, Browser(s) as browser:
        await browser.sign_in("alice", invite=s.invite())
        invite = s.invite()
        entered, release = asyncio.Event(), asyncio.Event()
        finish = Provider.finish

        async def delayed(*args):
            result = await finish(*args)
            entered.set()
            await release.wait()
            return result

        monkeypatch.setattr(Provider, "finish", delayed)
        async with asyncio.timeout(5):
            request = (
                browser.sign_in("alice", reauth=True) if reauth else browser.sign_in("bob", invite=invite)
            )
            callback = asyncio.create_task(request)
            await entered.wait()
            assert (await browser.post("/account/signout", {})).status == 200
            release.set()
            assert await callback == (302, "/signin?error=expired")
        assert (await browser.library())[0] == 401
        assert len(s.accounts.users()) == 1 and s.accounts.check_invite(invite)


async def test_provider_discovery_failure_preserves_invite_and_reports_a_retryable_error():
    async with stack() as s, Browser(s) as browser:
        invite = s.invite()
        s.provider.unavailable = "metadata"
        reply = await browser.post("/account/start", {"invite": invite})
        assert reply.status == 503
        assert (await reply.json()) == {"error": "The sign-in provider is unavailable. Try again later."}
        assert not browser.cookie() and not browser.cookie("__Host-virtax-login")
        assert s.accounts.check_invite(invite)
        s.provider.unavailable = None
        assert await browser.sign_in("alice", invite=invite) == (302, "/")


@pytest.mark.parametrize("endpoint", ["token", "jwks"])
async def test_failed_provider_callback_preserves_invite_and_an_existing_game(endpoint):
    async with stack(b"card") as s, Browser(s) as alice, Browser(s) as bob:
        await bob.sign_in("bob", invite=s.invite(["range"], name="Bob"))
        # Forget the cached provider keys and retain the trusted browser.
        await s.stop()
        await s.start()
        _, _, stream = await bob.launch("range")
        try:
            assert await frame(stream)
            invite = s.invite(["slipstream"], name="Alice")
            s.provider.unavailable = endpoint
            assert await alice.sign_in("alice", invite=invite) == (302, "/signin?error=provider")
            assert not alice.cookie() and not alice.cookie("__Host-virtax-login")
            assert len(s.accounts.users()) == 1 and s.accounts.check_invite(invite)
            assert await frame(stream)
            s.provider.unavailable = None
            assert await alice.sign_in("alice", invite=invite) == (302, "/")
            assert set((await alice.library())[1]["standby"]) == {"slipstream"}
            assert await frame(stream)
        finally:
            await stream.close()
