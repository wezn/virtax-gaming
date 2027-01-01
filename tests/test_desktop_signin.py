"""Desktop app sign-in against the offline player-account stack."""

import asyncio
import re
import secrets
import sqlite3

import pytest

from tools.launcher import desktop_signin
from tools.launcher.accounts import DAY, HOUR, AccessDenied, Accounts
from tools.launcher.accounts_fixture import Browser, closed, frame, pkce, stack

SPENT = desktop_signin.EXPIRED


def asked(**changes):
    return {
        "challenge": pkce()[1],
        "state": secrets.token_urlsafe(32),
        "port": 45123,
        "system": "linux",
    } | changes


async def approve(browser, challenge, remember=False):
    response = await browser.post(
        "/account/desktop/approve", {"challenge": challenge, "system": "linux", "remember": remember}
    )
    assert response.status == 200
    return (await response.json())["code"]


async def test_an_approved_app_plays_with_its_own_session_and_nothing_more():
    async with stack(b"card") as s, Browser(s) as browser, Browser(s) as app:
        version = await app.get("/account/desktop")
        assert (version.status, await version.json()) == (200, {"desktop": 1, "invite": True})
        await browser.sign_in("alice", invite=s.invite(name="Alice"))
        status, grant = await browser.connect_desktop(app)
        assert status == 200
        assert grant["name"] == "Alice" and grant["scope"] == "desktop" and not grant["remembered"]
        assert grant["token"] != browser.cookie().value and grant["csrf"] != browser.csrf
        me = await (await app.get("/account/session")).json()
        assert me["scope"] == "desktop" and "token" not in me
        status, _, ws = await app.launch("range")
        assert status == 200 and await frame(ws)
        # Account controls, pages and approving another app stay in the browser.
        for path in ("/", "/account", "/desktop", "/account/devices", "/account/callback"):
            assert (await app.get(path)).status == 403, path
        for path, data in (
            ("/account/devices/remove", {"id": "x"}),
            ("/account/signout-everywhere", {}),
            ("/account/start", {"reauth": True}),
            ("/account/desktop/approve", {"challenge": pkce()[1], "system": "linux", "remember": False}),
        ):
            assert (await app.post(path, data)).status == 403, path
        # The CSRF value is still required.
        assert (
            await app.post("/api/shelf", {"favorite": "range", "enabled": True}, csrf=False)
        ).status == 403
        devices = (await (await browser.get("/account/devices")).json())["devices"]
        target = next(d for d in devices if d["name"] == "Desktop app on Linux")
        assert (await browser.post("/account/devices/remove", {"id": target["id"]})).status == 200
        assert await closed(ws) == 4401
        assert (await app.get("/api/library")).status == 401
        assert (await browser.get("/api/library")).status == 200


async def test_codes_work_once_and_any_failure_spends_them():
    async with stack() as s, Browser(s) as browser, Browser(s) as app:
        await browser.sign_in("alice", invite=s.invite(name="Alice"))
        verifier, challenge = pkce()
        code = await approve(browser, challenge)
        assert (await app.exchange(code, pkce()[0])) == (410, {"error": SPENT})
        assert (await app.exchange(code, verifier))[0] == 410
        code = await approve(browser, challenge)
        assert (await app.exchange(code, verifier))[0] == 200
        assert (await app.exchange(code, verifier))[0] == 410
        # A newer approval replaces the browser's earlier one.
        first, second = await approve(browser, challenge), await approve(browser, challenge)
        assert (await app.exchange(first, verifier))[0] == 410
        assert (await app.exchange(second, verifier))[0] == 200
        code = await approve(browser, challenge)
        s.offset = 61
        assert (await app.exchange(code, verifier))[0] == 410
        for code, proof in ((None, verifier), (5, verifier), ("\u00e9", verifier), ("x", None)):
            assert (await app.exchange(code, proof))[0] == 410
        wrong = await app.post(
            "/account/desktop/token", {"code": "x", "verifier": verifier}, origin="https://evil.example"
        )
        assert wrong.status == 403


@pytest.mark.parametrize("ending", ["signout", "everywhere", "revoked"])
async def test_ending_the_approving_session_cancels_an_unused_code(ending):
    async with stack() as s, Browser(s) as browser, Browser(s) as app:
        await browser.sign_in("alice", invite=s.invite(name="Alice"))
        player = (await (await browser.get("/account/session")).json())["player"]
        verifier, challenge = pkce()
        code = await approve(browser, challenge)
        if ending == "signout":
            assert (await browser.post("/account/signout", {})).status == 200
        elif ending == "everywhere":
            s.accounts.end_all(player)
        else:
            s.accounts.revoke_user(player)
        assert (await app.exchange(code, verifier))[0] == 410
        assert s.accounts.devices(player) == []


async def test_staying_signed_in_needs_a_recent_sign_in_and_keeps_its_limits():
    async with stack() as s, Browser(s) as browser, Browser(s) as app, Browser(s) as brief:
        await browser.sign_in("alice", invite=s.invite(name="Alice"))
        s.offset = 11 * 60
        status, refused = await browser.connect_desktop(app, remember=True)
        assert status == 401 and refused["reauth"]
        assert (await browser.connect_desktop(brief))[0] == 200
        assert await browser.sign_in("alice", reauth=True) == (302, "/account?confirmed=1")
        status, grant = await browser.connect_desktop(app, remember=True)
        assert status == 200 and grant["remembered"] and not grant["recent"]
        # The app outlives the browser that approved it.
        assert (await browser.post("/account/signout", {})).status == 200
        s.offset += 3 * HOUR
        assert (await brief.get("/api/library")).status == 401
        s.offset += 2 * DAY
        rotated = await app.get("/account/session")
        assert rotated.status == 200 and "__Host-virtax=" in rotated.headers["Set-Cookie"]
        assert app.cookie().value != grant["token"]
        assert (await rotated.json())["scope"] == "desktop"
        s.offset += 15 * DAY
        assert (await app.get("/account/session")).status == 401


async def test_signing_in_returns_to_the_same_app_request():
    async with stack() as s, Browser(s) as browser:
        page = await browser.get("/desktop")
        assert page.status == 200 and "Connect the desktop app" in await page.text()
        s.accounts.sign_in(s.issuer, "sub-alice-0001", invite=s.invite(name="Alice"))
        request = asked()
        for reauth in (False, True):
            body = {"desktop": request} | ({"reauth": True} if reauth else {})
            start = await browser.post("/account/start", body)
            assert start.status == 200
            # The request stays on this server. The provider never sees it.
            url = (await start.json())["url"]
            assert request["challenge"] not in url and request["state"] not in url
            text = await (await browser.http.get(url, ssl=s.client_tls)).text()
            link = re.search(r'id="as-alice" href="([^"]+)"', text).group(1).replace("&amp;", "&")
            approved = await browser.http.get(s.issuer + link, ssl=s.client_tls, allow_redirects=False)
            back = await browser.http.get(
                approved.headers["Location"], ssl=s.client_tls, allow_redirects=False
            )
            assert back.headers["Location"] == desktop_signin.page(request)
            await browser.refresh()


@pytest.mark.parametrize(
    "change",
    [
        {"port": 80},
        {"port": 65536},
        {"port": True},
        {"port": "45123"},
        {"port": "45123@evil.example"},
        {"state": "short"},
        {"challenge": "x" * 44},
        {"challenge": "x" * 42 + "\n"},
        {"system": "beos"},
        {"next": "https://evil.example"},
    ],
)
async def test_malformed_requests_are_refused(change):
    with pytest.raises(ValueError, match="Start again"):
        desktop_signin.request(asked(**change))


def test_existing_databases_gain_browser_scope_and_keep_their_sessions(tmp_path):
    path = tmp_path / "accounts.sqlite3"
    accounts = Accounts(path, players=tmp_path / "players")
    user = accounts.sign_in("https://id.example", "sub", invite=accounts.invite(["range"], name="Sam"))
    token, _ = accounts.start_session(user, remember=True, auth_time=accounts.now())
    with sqlite3.connect(path) as db:
        db.execute("ALTER TABLE sessions DROP COLUMN scope")
    upgraded = Accounts(path, players=tmp_path / "players")
    session = upgraded.resolve(token)
    assert session.scope == "browser" and session.recent(upgraded.now())
    with sqlite3.connect(path) as db:
        db.execute("UPDATE sessions SET scope = 'future'")
    assert Accounts(path, players=tmp_path / "players").resolve(token).scope == "desktop"


def test_an_approval_from_another_player_is_refused(tmp_path):
    accounts = Accounts(tmp_path / "a.sqlite3", players=tmp_path / "players")
    sam, kim = (
        accounts.sign_in("https://id.example", name, invite=accounts.invite(["range"], name=name))
        for name in ("sam", "kim")
    )
    _, session = accounts.start_session(sam, remember=False, auth_time=accounts.now())
    with pytest.raises(AccessDenied):
        accounts.start_session(
            kim, remember=False, auth_time=accounts.now(), desktop="Linux", approved_by=session.id
        )
    assert accounts.devices(kim.id) == []


async def test_parallel_exchanges_give_one_session():
    async with stack() as s, Browser(s) as browser, Browser(s) as one, Browser(s) as two:
        await browser.sign_in("alice", invite=s.invite(name="Alice"))
        verifier, challenge = pkce()
        code = await approve(browser, challenge)
        results = await asyncio.gather(one.exchange(code, verifier), two.exchange(code, verifier))
        assert sorted(status for status, _ in results) == [200, 410]
