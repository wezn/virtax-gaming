"""Invite-only player accounts: identity, sessions, isolation and revocation (offline)."""

import asyncio
import json
import re
import sqlite3
import ssl

import pytest
from yarl import URL

from tools.launcher import players
from tools.launcher.accounts import (
    REMEMBERED,
    ROTATE_AFTER,
    ROTATION_GRACE,
    TEMPORARY,
    AccessDenied,
    Accounts,
)
from tools.launcher.accounts_fixture import Browser, closed, frame, stack
from tools.launcher.library import write


class Clock:
    def __init__(self):
        self.now = 1_800_000_000

    def __call__(self):
        return self.now


def test_player_accounts_are_off_unless_enabled_over_https(tmp_path):
    path = tmp_path / "accounts.json"
    assert players.load_settings(path) is None
    write(path, {"enabled": False, "origin": "https://games.example"})
    assert players.load_settings(path) is None
    provider = {"issuer": "https://id.example", "client_id": "virtax"}
    write(path, {"enabled": True, "origin": "http://games.example", "provider": provider})
    with pytest.raises(ValueError, match="HTTPS"):
        players.load_settings(path)
    write(path, {"enabled": True, "origin": "https://games.example/", "provider": provider})
    settings = players.load_settings(path)
    assert settings.origin == "https://games.example" and settings.max_vms == 1 and settings.yield_to_owner


def test_invites_are_single_use_scoped_and_expire(tmp_path):
    clock = Clock()
    accounts = Accounts(tmp_path / "a.db", players=tmp_path / "p", clock=clock)
    code = accounts.invite(["range"], name="Sam", lifetime=3600)
    assert code.split(".")[1].encode() not in b"".join(p.read_bytes() for p in tmp_path.glob("a.db*"))
    with pytest.raises(AccessDenied, match="invited"):
        accounts.sign_in("https://id", "sam")
    sam = accounts.sign_in("https://id", "sam", invite=code)
    assert sam.role == "player" and sam.games == ("range",) and sam.label == "Sam"
    assert (tmp_path / "p" / sam.id).stat().st_mode & 0o777 == 0o700
    # The same identity returns without an invite. A second identity can't reuse it.
    assert accounts.sign_in("https://id", "sam") == sam
    with pytest.raises(AccessDenied, match="already used"):
        accounts.sign_in("https://id", "other", invite=code)
    # A different issuer with the same subject is a different person.
    with pytest.raises(AccessDenied, match="invited"):
        accounts.sign_in("https://elsewhere", "sam")
    late = accounts.invite(["range"], name="Late", lifetime=60)
    clock.now += 61
    with pytest.raises(AccessDenied, match="expired"):
        accounts.sign_in("https://id", "late", invite=late)
    cancelled = accounts.invite(["range"], name="Gone")
    assert accounts.revoke_invite(cancelled.split(".")[0])
    with pytest.raises(AccessDenied, match="cancelled"):
        accounts.check_invite(cancelled)
    with pytest.raises(AccessDenied, match="incomplete"):
        accounts.check_invite(code.split(".")[0] + ".x" * 22)
    with pytest.raises(ValueError):
        accounts.invite(["range"], name="Long", lifetime=8 * 86400)
    with pytest.raises(ValueError):
        accounts.invite(["range"], name="Admin", role="owner")
    assert [i["state"] for i in accounts.invites()] == ["redeemed", "expired", "revoked"]


def test_sessions_expire_rotate_and_revoke(tmp_path):
    clock = Clock()
    accounts = Accounts(tmp_path / "a.db", players=tmp_path / "p", clock=clock)
    user = accounts.sign_in("https://id", "sam", invite=accounts.invite(["range"], name="Sam"))
    token, session = accounts.start_session(
        user, remember=True, auth_time=clock.now, agent="Firefox/1 Windows"
    )
    assert accounts.resolve(token).id == session.id
    assert accounts.devices(user.id)[0]["name"] == "Firefox on Windows"
    stored = b"".join(p.read_bytes() for p in tmp_path.glob("a.db*"))
    assert token.encode() not in stored and session.csrf.encode() in stored
    # Rotation keeps a short grace period for requests already in flight.
    clock.now += ROTATE_AFTER
    rotated = accounts.resolve(token)
    assert rotated.token and rotated.token != token
    assert accounts.resolve(token).id == session.id
    clock.now += ROTATION_GRACE
    assert accounts.resolve(token) is None
    assert accounts.resolve(rotated.token).id == session.id
    # Idle and absolute limits.
    clock.now += REMEMBERED["idle"]
    assert accounts.resolve(rotated.token) is None
    token, session = accounts.start_session(user, remember=False, auth_time=clock.now)
    for _ in range(int(TEMPORARY["absolute"] / TEMPORARY["idle"]) + 1):
        clock.now += TEMPORARY["idle"] - 60
        current = accounts.resolve(token)
        token = current.token or token if current else token
    assert accounts.resolve(token) is None
    token, session = accounts.start_session(user, remember=True, auth_time=clock.now)
    assert not session.recent(clock.now + 11 * 60)
    assert accounts.end_session(session.id)
    assert accounts.resolve(token) is None
    token, _ = accounts.start_session(user, remember=True, auth_time=clock.now)
    assert accounts.revoke_user(user.id)
    assert accounts.resolve(token) is None
    with pytest.raises(AccessDenied, match="no longer"):
        accounts.sign_in("https://id", "sam")


async def test_invite_sign_in_sets_a_secure_session_and_returns_without_the_invite():
    async with stack() as s, Browser(s) as alice, Browser(s) as bob:
        # Exercise Python 3.13's strict chain checks on 3.12 as well.
        s.client_tls.verify_flags |= ssl.VERIFY_X509_STRICT
        code = s.invite(name="Alice")
        status, location = await alice.sign_in("alice", invite=code)
        assert (status, location) == (302, "/")
        header = next(c for c in alice.set_cookies if c.startswith("__Host-virtax="))
        assert all(part in header for part in ("Secure", "HttpOnly", "SameSite=Lax", "Path=/"))
        assert "Domain" not in header and int(re.search(r"Max-Age=(\d+)", header).group(1)) > 29 * 86400
        assert any(c.startswith("__Host-virtax-login=") and "Max-Age=0" in c for c in alice.set_cookies)
        me = await (await alice.get("/account/session")).json()
        assert me["name"] == "Alice" and me["role"] == "player" and me["remembered"]
        # The invite is spent. A second person can't redeem it.
        assert await bob.sign_in("bob", invite=code) == (
            410,
            "This invite was already used. Sign in with the account that used it.",
        )
        # Alice signs in on another device without any invite.
        async with Browser(s) as laptop:
            assert await laptop.sign_in("alice", remember=False) == (302, "/")
            temporary = next(c for c in laptop.set_cookies if c.startswith("__Host-virtax="))
            assert "Max-Age" not in temporary and "expires" not in temporary.lower()
            assert (await (await laptop.get("/account/session")).json())["player"] == me["player"]
        assert len(s.accounts.users()) == 1


async def test_sign_in_rejects_uninvited_expired_and_replayed_callbacks():
    async with stack() as s, Browser(s) as carol:
        assert await carol.sign_in("carol") == (302, "/signin?error=uninvited")
        assert (await carol.get("/account/session")).status == 401
        short = s.invite(name="Carol", lifetime=60)
        s.offset = 61
        # Expiry is checked before leaving for the provider.
        status, _ = await carol.sign_in("carol", invite=short)
        assert status == 410
        # A callback from a different browser has no matching login cookie.
        start = await carol.post("/account/start", {"remember": False})
        url = (await start.json())["url"]
        page = await carol.http.get(url, ssl=s.client_tls)
        href = re.search(r'id="as-carol" href="([^"]+)"', await page.text()).group(1).replace("&amp;", "&")
        approved = await carol.http.get(s.issuer + href, ssl=s.client_tls, allow_redirects=False)
        async with Browser(s) as attacker:
            replay = await attacker.http.get(
                approved.headers["Location"], ssl=s.client_tls, allow_redirects=False
            )
            assert replay.headers["Location"] == "/signin?error=expired"
        again = await carol.http.get(approved.headers["Location"], ssl=s.client_tls, allow_redirects=False)
        assert again.headers["Location"] == "/signin?error=expired"


async def test_every_player_request_checks_session_origin_csrf_and_host():
    async with stack() as s, Browser(s) as alice:
        assert (await alice.get("/api/library")).status == 401
        assert (await alice.get("/art/cover.png")).status == 401
        assert (await alice.get("/")).headers["Location"] == "/signin"
        await alice.sign_in("alice", invite=s.invite())
        assert (await alice.get("/api/library")).status == 200
        assert (
            await alice.post("/api/shelf", {"favorite": "range", "enabled": True}, csrf=False)
        ).status == 403
        assert (
            await alice.post(
                "/api/shelf", {"favorite": "range", "enabled": True}, origin="https://evil.example"
            )
        ).status == 403
        bad_host = await alice.http.get(
            alice.url("/api/library"), ssl=s.client_tls, headers={"Host": "attacker.example"}
        )
        assert bad_host.status == 403
        ws = await alice.stream("ready", first="not-the-csrf-token")
        assert await closed(ws) == 1008
        with pytest.raises(Exception):  # noqa: B017
            await alice.http.ws_connect(
                s.origin.replace("https", "wss") + "/stream/ready",
                headers={"Origin": "https://evil.example"},
                ssl=s.client_tls,
            )
        response = await alice.get("/api/library")
        assert (
            response.headers["Strict-Transport-Security"]
            and response.headers["Cache-Control"] == "private, no-store"
        )


async def test_players_see_only_their_granted_vm_games_and_owner_actions_are_refused():
    async with stack() as s, Browser(s) as alice, Browser(s) as bob:
        await alice.sign_in("alice", invite=s.invite(("range", "slipstream", "desk"), name="Alice"))
        await bob.sign_in("bob", invite=s.invite(("range",), name="Bob"))
        _, data = await alice.library()
        assert sorted(a["id"] for a in data["apps"]) == ["range", "slipstream"]
        assert all(a.get("vmOnly") for a in data["apps"]) and not data["discovery"]
        _, data = await bob.library()
        assert [a["id"] for a in data["apps"]] == ["range"] and set(data["standby"]) == {"range"}
        assert (await alice.api("shelf", {"favorite": "slipstream", "enabled": True}))[0] == 200
        assert (await bob.library())[1]["favorites"] == []
        assert (await alice.library())[1]["favorites"] == ["slipstream"]
        for method, body in (
            ("discover", {}),
            ("action", {"sid": "0123456789abcdef"}),
            ("shelf", {"shortcut": "10", "name": "x"}),
            ("shelf", {"remove": "range"}),
        ):
            status, _ = await alice.api(method, body)
            assert status in (403, 409), (method, status)
        assert (await alice.api("start", {"id": "desk", "height": 1080, "fps": 60}))[0] in (404, 409)
        assert (await bob.api("standby", {"id": "slipstream", "enabled": True}))[0] == 400


async def test_cross_player_isolation_of_vms_streams_and_transfers():
    async with stack(b"card") as s, Browser(s) as alice, Browser(s) as bob:
        await alice.sign_in("alice", invite=s.invite(name="Alice"))
        await bob.sign_in("bob", invite=s.invite(name="Bob"))
        status, state, ws = await alice.launch("range")
        assert status == 200 and await frame(ws)
        sid = state["session"]["sid"]
        # Bob's library knows nothing about Alice's machine.
        _, data = await bob.library()
        assert data["standby"]["range"]["phase"] == "off" and not data["session"]
        stolen = await bob.stream(sid)
        assert await closed(stolen) == 4004
        assert (await bob.api("stop", {"sid": sid}))[0] == 409
        _, lease = await alice.library()
        viewer = lease["standby"]["range"]["viewer"]
        move = await bob.stream("ready")
        command = {"sid": sid, "moveFrom": viewer, "fps": 60, "codec": "av1", "quality": "balanced"}
        await move.send_str(json.dumps(command))
        assert await closed(move) == 4004
        assert await frame(ws), "Alice keeps playing"
        # Bob's own copy is a separate VM unit with its own session.
        status, theirs, bob_ws = await bob.launch("range")
        assert status == 200 and theirs["session"]["sid"] != sid and await frame(bob_ws)
        assert sorted(p.parent.name for p in s.vms.glob("*/state.json")) == sorted(
            f"{u['id']}-range" for u in s.accounts.users()
        )
        await ws.close()
        await bob_ws.close()


async def test_device_transfer_between_one_players_devices():
    async with stack(b"card") as s, Browser(s) as phone, Browser(s) as tv:
        code = s.invite(name="Alice")
        await phone.sign_in("alice", invite=code)
        await tv.sign_in("alice")
        status, state, ws = await phone.launch("range")
        assert status == 200 and await frame(ws)
        _, data = await tv.library()
        command = {
            "sid": state["session"]["sid"],
            "moveFrom": data["standby"]["range"]["viewer"],
            "fps": 60,
            "codec": "av1",
            "quality": "balanced",
        }
        moved = await tv.stream("ready")
        await moved.send_str(json.dumps(command))
        assert await closed(ws) == 4010
        assert (await moved.receive(timeout=5)).type.name == "TEXT" and await frame(moved)
        await moved.close()


async def test_revocation_during_play_closes_the_stream_and_releases_the_vm():
    async with stack(b"card") as s, Browser(s) as alice:
        await alice.sign_in("alice", invite=s.invite(name="Alice"))
        status, state, ws = await alice.launch("range")
        assert status == 200 and await frame(ws)
        assert state["session"]["virtual"]
        me = await (await alice.get("/account/session")).json()
        assert s.accounts.revoke_user(me["player"])
        assert await closed(ws, 4) == 4401
        assert (await alice.get("/api/library")).status == 401
        assert await alice.sign_in("alice") == (302, "/signin?error=revoked")
        async with asyncio.timeout(10):
            while list(s.vms.glob("*/state.json")):  # noqa: ASYNC110
                await asyncio.sleep(0.05)


async def test_device_refresh_reports_current_browser_deadline_separately_from_idle_expiry():
    async with stack() as s, Browser(s) as alice, Browser(s) as bob:
        await alice.sign_in("alice", invite=s.invite(name="Alice"), remember=True)
        await bob.sign_in("bob", invite=s.invite(name="Bob"), remember=True)
        me = await (await alice.get("/account/session")).json()
        listed = await (await alice.get("/account/devices")).json()
        assert listed["expires"] == me["expires"] > listed["devices"][0]["expires"]
        assert s.accounts.expire(me["player"], 7200)
        deadline = s.accounts.resolve(alice.cookie().value).expires
        updated = await (await alice.get("/account/devices")).json()
        assert updated["expires"] == updated["devices"][0]["expires"] == deadline
        assert (await (await bob.get("/account/devices")).json())["expires"] > deadline


async def test_lost_device_removal_and_sign_out_everywhere_need_a_fresh_sign_in():
    async with stack(b"card") as s, Browser(s) as phone, Browser(s) as lost:
        await phone.sign_in("alice", invite=s.invite(name="Alice"))
        await lost.sign_in("alice")
        status, _, lost_ws = await lost.launch("range")
        assert status == 200 and await frame(lost_ws)
        devices = (await (await phone.get("/account/devices")).json())["devices"]
        target = next(d["id"] for d in devices if not d["current"])
        # Ten minutes after sign-in, removing another device needs reauthentication.
        s.offset = 11 * 60
        refused = await phone.post("/account/devices/remove", {"id": target})
        assert refused.status == 401 and (await refused.json())["reauth"]
        # Confirming with a different account never counts.
        assert await phone.sign_in("alice", reauth=True, choose="bob") == (302, "/signin?error=mismatch")
        assert await phone.sign_in("alice", reauth=True) == (302, "/account?confirmed=1")
        removed = await phone.post("/account/devices/remove", {"id": target})
        assert removed.status == 200
        assert await closed(lost_ws) == 4401
        assert (await lost.get("/api/library")).status == 401
        everywhere = await phone.post("/account/signout-everywhere", {})
        assert everywhere.status == 200
        assert (await phone.get("/api/library")).status == 401


async def test_switching_accounts_in_one_browser_ends_the_previous_session():
    async with stack() as s, Browser(s) as shared:
        await shared.sign_in("alice", invite=s.invite(name="Alice"))
        alice_csrf = shared.csrf
        old = shared.cookie().value
        await shared.api("shelf", {"favorite": "range", "enabled": True})
        await shared.sign_in("bob", invite=s.invite(name="Bob"))
        me = await (await shared.get("/account/session")).json()
        assert me["name"] == "Bob" and shared.csrf != alice_csrf
        assert (await shared.library())[1]["favorites"] == []
        async with Browser(s) as stale:
            stale.http.cookie_jar.update_cookies({"__Host-virtax": old}, response_url=URL(s.origin))
            assert (await stale.get("/api/library")).status == 401


async def test_an_old_tab_cannot_read_or_change_the_new_players_library_or_devices():
    async with stack(b"card") as s, Browser(s) as shared:
        await shared.sign_in("alice", invite=s.invite(["range"], name="Alice"))
        previous = shared.csrf
        await shared.sign_in("bob", invite=s.invite(["slipstream"], name="Bob"))
        current = shared.csrf
        assert previous != current
        _, game, stream = await shared.launch("slipstream")
        try:
            assert await frame(stream)
            shared.csrf = previous
            for path in (
                "/api/library",
                "/api/status",
                "/api/keyboards",
                "/art/card.png",
                "/account/devices",
            ):
                for headers in (
                    {},
                    {players.CSRF: previous},
                    [(players.CSRF, current), (players.CSRF, current)],
                ):
                    reply = await shared.http.get(shared.url(path), ssl=s.client_tls, headers=headers)
                    assert reply.status == 401, path
                    assert "Set-Cookie" not in reply.headers
            assert (await shared.get("/account/session", headers={players.CSRF: previous})).status == 401
            assert (await shared.post("/account/signout", {})).status == 403
            assert (await shared.api("shelf", {"favorite": "slipstream", "enabled": True}))[0] == 403
            shared.csrf = current
            info = (await shared.library())[1]
            assert not info["favorites"] and info["session"]["sid"] == game["session"]["sid"]
            assert (await shared.get("/account/devices")).status == 200
            assert await frame(stream)
        finally:
            await stream.close()


async def test_stale_tab_cannot_rotate_the_current_players_cookie():
    async with stack() as s, Browser(s) as browser:
        await browser.sign_in("alice", invite=s.invite())
        s.offset += ROTATE_AFTER + 1
        stale = await browser.get("/api/library", headers={players.CSRF: "stale"})
        assert "Set-Cookie" not in stale.headers and stale.status == 401
        assert (await browser.post("/account/signout", {}, csrf=False)).status == 403
        s.offset += ROTATION_GRACE + 1
        assert "Set-Cookie" in (await browser.get("/api/library")).headers
        assert (await browser.library())[0] == 200


async def test_only_private_pages_bootstrap_the_session_check():
    async with stack() as s, Browser(s) as browser:
        await browser.sign_in("alice", invite=s.invite(name="Test player"))
        for path in ("/", "/account", "/signin", "/invite", "/session.js"):
            reply = await browser.get(path)
            assert reply.status == 200 and reply.headers["Cache-Control"] == "private, no-store"
            body = await reply.text()
            assert browser.cookie().value not in body and "Test player" not in body
            assert (browser.csrf in body) == (path in ("/", "/account"))
        for path in ("/index.html", "/account.html"):
            assert (await browser.get(path)).status == 404


async def test_paused_games_and_sessions_survive_a_player_server_restart():
    async with stack(b"card") as s, Browser(s) as alice:
        await alice.sign_in("alice", invite=s.invite(name="Alice"))
        status, state, ws = await alice.launch("range")
        assert status == 200 and await frame(ws)
        await ws.close()
        await s.stop()
        await s.start()
        _, data = await alice.library()
        session = data["standby"]["range"]["session"]
        assert session["sid"] == state["session"]["sid"]
        resumed = await alice.stream(session["sid"])
        assert await frame(resumed)
        await resumed.close()
        assert len(s.provider.issued) == 1


async def test_capacity_limits_player_vms_across_accounts():
    async with stack(b"card", max_vms=1) as s, Browser(s) as alice, Browser(s) as bob:
        await alice.sign_in("alice", invite=s.invite(name="Alice"))
        await bob.sign_in("bob", invite=s.invite(name="Bob"))
        assert (await alice.api("standby", {"id": "range", "enabled": True}))[0] == 200
        status, data = await bob.api("standby", {"id": "range", "enabled": True})
        assert status == 409 and "in use" in data["error"]


@pytest.mark.parametrize("limit", [True, None, -1, 0, 9, 1.0, "1"])
def test_invalid_player_limit_fails_closed(tmp_path, limit):
    path = tmp_path / "accounts.json"
    config = {
        "enabled": True,
        "origin": "https://games.example",
        "provider": {"issuer": "https://id.example", "client_id": "sample"},
        "max_vms": 2,
        "max_vms_per_player": limit,
    }
    write(path, config)
    with pytest.raises(ValueError, match="max_vms_per_player"):
        players.load_settings(path)
    write(path, config | {"max_vms_per_player": 1})
    assert players.load_settings(path).max_vms_per_player == 1
    del config["max_vms_per_player"]
    write(path, config)
    assert players.load_settings(path).max_vms_per_player is None


async def test_per_player_limit_counts_paused_games_across_devices_and_restarts():
    async with (
        stack(b"card", max_vms=2, max_vms_per_player=1) as s,
        Browser(s) as first,
        Browser(s) as second,
        Browser(s) as other,
    ):
        await first.sign_in("alice", invite=s.invite(name="Alice"))
        await second.sign_in("alice")
        await other.sign_in("bob", invite=s.invite(name="Bob"))
        status, state, ws = await first.launch("range")
        assert status == 200 and await frame(ws)
        sid = state["session"]["sid"]
        await ws.close()
        async with asyncio.timeout(3):
            while (await second.library())[1]["standby"]["range"]["phase"] != "paused":  # noqa: ASYNC110
                await asyncio.sleep(0.02)
        await s.stop()
        await s.start()
        status, data = await second.api("standby", {"id": "slipstream", "enabled": True, "keep": False})
        assert status == 409 and "Your VM limit" in data["error"]
        status, _, other_ws = await other.launch("range")
        assert status == 200 and await frame(other_ws)
        # The existing machine can still resume even with both places occupied.
        resumed = await second.stream(sid)
        assert await frame(resumed)
        assert len(list(s.vms.glob("*/state.json"))) == 2
        await resumed.close()
        await other_ws.close()


async def test_releasing_a_preload_returns_the_players_place():
    async with stack(b"card", max_vms=2, max_vms_per_player=1) as s, Browser(s) as user:
        await user.sign_in("alice", invite=s.invite(name="Alice"))
        assert (await user.api("standby", {"id": "range", "enabled": True}))[0] == 200
        ready = await user.ready("range")
        claim = {"id": "slipstream", "enabled": True}
        assert (await user.api("standby", claim))[0] == 409
        release = {"id": "range", "enabled": False, "ticket": ready["ticket"]}
        assert (await user.api("standby", release))[0] == 200
        async with asyncio.timeout(3):
            while list(s.vms.glob("*/state.json")):  # noqa: ASYNC110
                await asyncio.sleep(0.02)
        assert (await user.api("standby", claim))[0] == 200


async def test_competing_starts_check_the_limit_after_the_first_state_is_published():
    settings = players.Settings("https://games.example", "id", "app", max_vms=2, max_vms_per_player=1)
    machines = []
    policy = players.Capacity(settings, count=lambda: list(machines), owner=lambda: False)
    entered, release = asyncio.Event(), asyncio.Event()

    async def first():
        async with policy.admit("abc"):
            entered.set()
            await release.wait()
            machines.append("virtax-player-abc-range")

    async def second():
        async with policy.admit("abc"):
            pytest.fail("Exceeded the account limit during boot")

    async with asyncio.timeout(3):
        starting = asyncio.create_task(first())
        await entered.wait()
        waiting = asyncio.create_task(second())
        await asyncio.sleep(0)
        assert not waiting.done()
        release.set()
        await starting
        with pytest.raises(ValueError, match="Your VM limit"):
            await waiting
    # Only the exact identity matches, including the unit separator.
    async with policy.admit("ab"):
        pass
    policy.owner = lambda: True
    with pytest.raises(ValueError, match="host is playing"):
        async with policy.admit("another"):
            pytest.fail("Lost the owner's priority")


async def test_runtime_reservation_counts_even_if_the_service_has_not_published(tmp_path, monkeypatch):
    # systemd creates RuntimeDirectory before starting the worker and
    # removes it after shutdown. A restarted server can see either interval.
    monkeypatch.setattr(players, "RUNTIME", tmp_path)
    alice, bob = "u" + "a" * 12, "u" + "b" * 12
    alice_unit = tmp_path / players.identity.unit(alice, "range")
    bob_unit = tmp_path / players.identity.unit(bob, "range")
    alice_unit.mkdir()
    (tmp_path / "virtax-player-unrelated.lock").touch()
    settings = players.Settings("https://games.example", "id", "app", max_vms=2, max_vms_per_player=1)
    policy = players.Capacity(settings, owner=lambda: False)
    with pytest.raises(ValueError, match="Your VM limit"):
        async with policy.admit(alice):
            pytest.fail("A starting VM already owns this player's place")
    async with policy.admit(bob):
        bob_unit.mkdir()
    with pytest.raises(ValueError, match="Every game machine"):
        async with policy.admit("u" + "c" * 12):
            pytest.fail("The pool is full")
    # A directory alone can block admission but must never become a stop target.
    assert not players.player_vms()
    alice_unit.rmdir()
    async with policy.admit(alice):
        pass


async def test_test_stacks_never_stop_the_hosts_player_vms(tmp_path, monkeypatch):
    # A real player's VM on this host, unknown to the stack's empty account store.
    unit = players.identity.unit("u" + "a" * 12, "range")
    (tmp_path / unit).mkdir(mode=0o700)
    write(tmp_path / unit / "state.json", {"player": "u" + "a" * 12, "phase": "ready"})
    monkeypatch.setattr(players, "RUNTIME", tmp_path)
    stopped = []

    async def record(*args):
        stopped.append(args)
        return 0

    monkeypatch.setattr(players.server, "run", record)
    async with stack(b"card") as s:
        await asyncio.sleep(0.2)
        assert s.units() == []
    assert stopped == []
    # The host's own server still releases players it doesn't know.
    await players.release_orphans(Accounts(tmp_path / "a.sqlite3", players=tmp_path / "p"))
    assert stopped == [("systemctl", "--user", "stop", f"{unit}.service")]


@pytest.mark.parametrize("failure", ["bookmark", "media", "body", "storage"])
async def test_failed_first_request_does_not_strand_a_remembered_browser(monkeypatch, failure):
    async with stack() as s, Browser(s) as alice, Browser(s) as bob:
        await alice.sign_in("alice", invite=s.invite(name="Alice"))
        await bob.sign_in("bob", invite=s.invite(name="Bob"))
        first = alice.cookie().value
        s.offset += ROTATE_AFTER + 1
        if failure == "bookmark":
            response = await alice.get("/old-bookmark")
            assert response.status == 404
        elif failure == "media":
            response = await alice.post("/account/start", {}, headers={"Content-Type": "text/plain"})
            assert response.status == 415
        elif failure == "body":
            response = await alice.post("/account/start", {"remember": "no"})
            assert response.status == 400
        else:

            def unavailable(*args):
                raise OSError("test storage unavailable")

            with monkeypatch.context() as patch:
                patch.setattr(Accounts, "storage", unavailable)
                await s.stop()
                await s.start()
                response = await alice.get("/api/library")
                assert response.status == 503
        assert players.COOKIE not in response.cookies
        await s.stop()
        s.offset += ROTATION_GRACE + 1
        await s.start()
        returned = await alice.get("/api/library")
        assert returned.status == 200 and players.COOKIE in returned.cookies
        assert (await (await alice.refresh()).json())["name"] == "Alice"
        assert (await (await bob.refresh()).json())["name"] == "Bob"
        s.offset += ROTATION_GRACE + 1
        assert s.accounts.resolve(first) is None and (await alice.library())[0] == 200


@pytest.mark.parametrize("action", ["read", "sign-out", "switch"])
async def test_delayed_response_cannot_overwrite_a_newer_browser_cookie(monkeypatch, action):
    async with stack() as s, Browser(s) as shared:
        await shared.sign_in("alice", invite=s.invite(name="Alice"))
        entered, release = asyncio.Event(), asyncio.Event()
        begin = players.Provider.begin

        async def delayed(*args, **kwargs):
            if not entered.is_set():
                entered.set()
                await release.wait()
            return await begin(*args, **kwargs)

        monkeypatch.setattr(players.Provider, "begin", delayed)
        s.offset += ROTATE_AFTER + 1
        async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
            waiting = tasks.create_task(shared.post("/account/start", {"remember": True}))
            await entered.wait()
            if action == "read":
                fast = await shared.get("/account/session")
            elif action == "sign-out":
                fast = await shared.post("/account/signout", {})
            else:
                switch = await shared.sign_in("bob", invite=s.invite(name="Bob"))
            release.set()
        assert waiting.result().status == 200
        assert players.COOKIE not in waiting.result().cookies
        s.offset += ROTATION_GRACE + 1
        if action == "switch":
            assert switch == (302, "/")
            assert (await (await shared.refresh()).json())["name"] == "Bob"
        elif action == "sign-out":
            assert fast.status == 200 and not shared.cookie()
            assert (await shared.refresh()).status == 401
        else:
            assert fast.status == 200 and players.COOKIE in fast.cookies
            assert (await (await shared.refresh()).json())["name"] == "Alice"


@pytest.mark.parametrize("action", ["signout", "signout-everywhere", "self-removal", "switch"])
async def test_slow_stream_close_cannot_clear_or_replace_a_later_sign_in(monkeypatch, action):
    async with stack(b"test") as s, Browser(s) as shared:
        await shared.sign_in("alice", invite=s.invite(name="Alice"))
        _, _, old = await shared.launch("range")
        assert await frame(old)
        original = players.Tenant.close_streams
        waiting, release = asyncio.Event(), asyncio.Event()

        async def delayed(*args, **kwargs):
            if not waiting.is_set():
                waiting.set()
                await release.wait()
            await original(*args, **kwargs)

        monkeypatch.setattr(players.Tenant, "close_streams", delayed)
        if action == "switch":
            change = shared.sign_in("carol", invite=s.invite(name="Carol"))
        elif action == "self-removal":
            devices = (await (await shared.get("/account/devices")).json())["devices"]
            change = shared.post("/account/devices/remove", {"id": devices[0]["id"]})
        else:
            change = shared.post("/account/" + action, {})
        try:
            async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
                first = tasks.create_task(change)
                await waiting.wait()
                await shared.refresh()
                assert await shared.sign_in("bob", invite=s.invite(name="Bob")) == (302, "/")
                assert (await (await shared.refresh()).json())["name"] == "Bob"
                release.set()
            if action == "switch":
                assert first.result() == (302, "/")
            else:
                assert first.result().status == 200
            assert (await shared.refresh()).status == 200
            assert (await (await shared.refresh()).json())["name"] == "Bob"
            assert await closed(old) == 4401
        finally:
            release.set()
            await old.close()


async def test_cookie_rotation_retries_after_a_busy_store_without_repeating_the_action(monkeypatch):
    async with stack() as s, Browser(s) as alice:
        await alice.sign_in("alice", invite=s.invite())
        s.offset += ROTATE_AFTER + 1
        original = Accounts.resolve
        attempts = 0

        def busy_once(store, *args, **options):
            nonlocal attempts
            if options.get("rotate", True):
                attempts += 1
                if attempts == 1:
                    raise sqlite3.OperationalError("busy")
            return original(store, *args, **options)

        monkeypatch.setattr(Accounts, "resolve", busy_once)
        asset = await alice.get("/session.js")
        assert asset.status == 200 and players.COOKIE not in asset.cookies and not attempts
        await asset.read()
        saved = await alice.post("/api/shelf", {"favorite": "range", "enabled": True})
        assert saved.status == 200 and players.COOKIE not in saved.cookies and attempts == 1
        s.offset += ROTATION_GRACE + 1
        current = await alice.get("/api/library")
        assert current.status == 200 and players.COOKIE in current.cookies and attempts == 2
        assert (await current.json())["favorites"] == ["range"]
