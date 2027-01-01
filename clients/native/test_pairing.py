import asyncio
import ssl
import time

import aiohttp
import pytest

from tools.launcher import accounts_fixture as fx

from .access import Disconnected, Gateway, Refused, SignedOut
from .desktop import fixture, pairing
from .desktop.pairing import Declined, Device, Expired, Unsupported, pair


async def paired(stack, browser, *, changed=None, approve=True, **options):
    """Pair one device while its player answers in their own browser."""
    tasks = []

    def show(code):
        assert code.page == stack.origin + "/account"
        tasks.append(asyncio.create_task(fixture.decide(browser, code.user_code, approve)))

    device = await pair(stack.origin, show, ca=stack.ca, **options)
    await asyncio.gather(*tasks)
    device.changed = changed
    return device


def devices(stack, browser):
    return [d for d in stack.accounts.devices(browser.user) if d["name"].startswith("Virtax desktop")]


@pytest.fixture
def renewals(monkeypatch):
    """Count the refresh tokens that this app sends."""
    sent, send = [], pairing.send

    async def count(origin, path, form, **options):
        if form["grant_type"] == "refresh_token" if "grant_type" in form else False:
            sent.append(form["refresh_token"])
        return await send(origin, path, form, **options)

    monkeypatch.setattr(pairing, "send", count)
    return sent


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("games.example.org", ("https://games.example.org", "")),
        (" https://games.example.org:8446/ ", ("https://games.example.org:8446", "")),
        ("https://games.example.org/account", ("https://games.example.org", "")),
        (
            "https://games.example.org/invite#0a1b2c3d.x",
            ("https://games.example.org", "https://games.example.org/invite#0a1b2c3d.x"),
        ),
    ],
)
def test_addresses_and_invites(address, expected):
    assert pairing.library(address) == expected


@pytest.mark.parametrize(
    "address", ["", "http://games.example.org", "https://a:b@games.example.org", "https://x/y", "file:///"]
)
def test_other_addresses_are_refused(address):
    with pytest.raises(Refused):
        pairing.library(address)


async def test_a_player_pairs_plays_and_signs_out():
    async with fixture.library() as stack, await fixture.player(stack, games=("range",)) as browser:
        with pytest.raises(aiohttp.ClientConnectorCertificateError):
            await pair(stack.origin, lambda code: pytest.fail("Untrusted library"))
        device = await paired(stack, browser)
        async with Gateway(device=device, ca=stack.ca) as api:
            assert api.ssl.verify_mode == ssl.CERT_REQUIRED
            assert api.me["name"] == "Alice" and api.me["remembered"] is False
            games = await api.games("av1", 60, "balanced")
            assert list(games) == ["range"]
            command = await api.prepare(games["range"])
            async with api.attach(games["range"], command) as (ws, _):
                assert await fx.frame(ws)
                # Renewal keeps the stream and its CSRF value.
                before, csrf = device.token, api.secret
                await device.renew(before)
                assert device.token != before
                assert (await api._api("/account/session"))["csrf"] == csrf
                assert await fx.frame(ws)
            assert len(devices(stack, browser)) == 1
            # The browser pages stay out of reach.
            with pytest.raises(Refused):
                await api._api("/account/devices")
        # Leaving a temporary session removes it from the account.
        assert not devices(stack, browser) and device.lost


async def test_remembered_device_returns_with_one_use_refresh_tokens(renewals):
    async with fixture.library() as stack, await fixture.player(stack) as browser:
        saved = []

        async def changed(value):
            saved.append(value)

        device = await paired(stack, browser, remember=True, changed=changed)
        first = device.refresh
        again = Device(stack.origin, first, ca=stack.ca, changed=changed)
        async with Gateway(device=again, ca=stack.ca, keep=True) as api:
            assert api.me["remembered"] is True
            # Parallel requests share one exchange.
            again.due = 0
            await asyncio.gather(*(api.library() for _ in range(4)))
        assert len(renewals) == len(set(renewals)) == 2
        # It is forgotten before each exchange and saved after it.
        assert saved[0] is None and saved[2] is None
        assert saved[1] not in (first, saved[3]) and saved[3] == again.refresh
        # A copied old token ends the grant for everyone.
        with pytest.raises(SignedOut):
            await Device(stack.origin, first, ca=stack.ca).fresh()
        with pytest.raises(SignedOut):
            await again.renew(again.token)
        assert not devices(stack, browser)


async def test_a_lost_renewal_reply_is_never_repeated(monkeypatch, renewals):
    async with fixture.library() as stack, await fixture.player(stack) as browser:
        saved = []

        async def changed(value):
            saved.append(value)

        device = await paired(stack, browser, remember=True, changed=changed)
        send = pairing.send

        async def drop(*args, **options):
            await send(*args, **options)
            raise aiohttp.ServerDisconnectedError

        monkeypatch.setattr(pairing, "send", drop)
        with pytest.raises(SignedOut):
            await device.renew(device.token)
        monkeypatch.setattr(pairing, "send", send)
        with pytest.raises(SignedOut):
            await device.fresh()
        assert saved == [None] and len(renewals) == 1


async def test_an_unreachable_library_keeps_the_device():
    async with fixture.library() as stack, await fixture.player(stack) as browser:
        saved = []

        async def changed(value):
            saved.append(value)

        device = await paired(stack, browser, remember=True, changed=changed)
        refresh = device.refresh
        await stack.stop()
        with pytest.raises(aiohttp.ClientConnectorError):
            await device.renew(device.token)
        assert saved == [None, refresh] and not device.lost
        await stack.start()
        await device.renew(device.token)
        assert device.refresh == saved[-1] != refresh


async def test_expired_access_is_renewed_once_and_removal_is_final(renewals):
    async with fixture.library() as stack, await fixture.player(stack) as browser:
        device = await paired(stack, browser, remember=True)
        async with Gateway(device=device, ca=stack.ca, keep=True) as api:
            # The computer slept past the token's ten minutes without noticing.
            stack.offset += 601
            games = await api.games("av1", 60, "balanced")
            assert len(renewals) == 1
            command = await api.prepare(games["range"])
            async with api.attach(games["range"], command) as (ws, _):
                assert await fx.frame(ws)
                start = time.monotonic()
                assert stack.accounts.end_session(devices(stack, browser)[0]["id"])
                assert await fx.closed(ws) == 4401
                assert time.monotonic() - start < 3
            with pytest.raises(SignedOut):
                await api.library()
            with pytest.raises((SignedOut, Disconnected, aiohttp.WSServerHandshakeError)):
                async with api.attach(games["range"], command):
                    pytest.fail("A removed device played")
        assert device.lost


@pytest.mark.parametrize(("remember", "days"), [(True, 14), (False, 0.1)])
async def test_an_unused_device_expires(remember, days):
    async with fixture.library() as stack, await fixture.player(stack) as browser:
        device = await paired(stack, browser, remember=remember)
        stack.offset += round(days * 86400) + 60
        with pytest.raises(SignedOut):
            await device.renew(device.token)


async def test_renewal_continues_during_play(monkeypatch, renewals):
    from tools.launcher import device_grants

    monkeypatch.setattr(device_grants, "ACCESS_SECONDS", 1)
    async with fixture.library() as stack, await fixture.player(stack) as browser:
        device = await paired(stack, browser, remember=True)
        async with Gateway(device=device, ca=stack.ca, keep=True):
            await asyncio.sleep(2)
        count = len(renewals)
        assert count >= 2
        await asyncio.sleep(1)
        assert len(renewals) == count


async def test_switching_accounts_never_mixes_them():
    async with (
        fixture.library() as stack,
        await fixture.player(stack, "alice", ("range",)) as alice,
        await fixture.player(stack, "bob", ("slipstream",)) as bob,
    ):
        for browser, name, games in ((alice, "Alice", ["range"]), (bob, "Bob", ["slipstream"])):
            device = await paired(stack, browser, remember=True)
            async with Gateway(device=device, ca=stack.ca, keep=True) as api:
                assert api.me["name"] == name
                assert list(await api.games("av1", 60, "balanced")) == games
                await api.sign_out()
            assert not devices(stack, browser) and device.refresh is None


async def test_refused_and_expired():
    async with fixture.library() as stack, await fixture.player(stack) as browser:
        with pytest.raises(Declined):
            await paired(stack, browser, approve=False)

        async def late(seconds):
            stack.offset += 301

        with pytest.raises(Expired):
            await pair(stack.origin, lambda code: None, ca=stack.ca, sleep=late)


async def test_a_library_without_pairing_is_unsupported():
    async with fixture.library(pairing=False) as stack:
        with pytest.raises(Unsupported):
            await pair(stack.origin, lambda code: None, ca=stack.ca)


@pytest.mark.parametrize(
    "change",
    [
        {"verification_uri": "https://elsewhere.example/account"},
        {"user_code": "<b>"},
        {"interval": "5"},
        {"expires_in": 10**9},
        {"device_code": None},
    ],
)
async def test_bad_pairing_replies_are_refused(monkeypatch, change):
    body = {
        "device_code": "d" * 43,
        "user_code": "ABCD-EFGH",
        "verification_uri": "https://games.example.org/account",
        "expires_in": 600,
        "interval": 5,
        **change,
    }

    async def send(*_, **__):
        return 200, body

    monkeypatch.setattr(pairing, "send", send)
    with pytest.raises(Refused):
        await pair("https://games.example.org", lambda c: pytest.fail("Shown"))


async def test_slow_down_and_network_errors_lengthen_the_wait(monkeypatch):
    waits = []
    answers = iter(
        [
            (
                200,
                {
                    "device_code": "d" * 43,
                    "user_code": "ABCD-EFGH",
                    "verification_uri": "https://g.example/account",
                    "expires_in": 600,
                },
            ),
            (400, {"error": "authorization_pending"}),
            (400, {"error": "slow_down"}),
            TimeoutError(),
            (
                200,
                {
                    "access_token": "a" * 43,
                    "refresh_token": "r" * 43,
                    "token_type": "Bearer",
                    "expires_in": 600,
                    "scope": "play",
                },
            ),
        ]
    )

    async def send(*_, **__):
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr(pairing, "send", send)
    device = await pair("https://g.example", lambda c: None, sleep=sleep)
    assert waits == [5, 5, 10, 20] and device.token == "a" * 43
