"""OIDC, RFC 8628, renewal and removal against disposable HTTPS servers and simulated VMs."""

import asyncio
import logging
from dataclasses import replace

import pytest
from aiohttp import ClientSession, WSServerHandshakeError

from tools.launcher import accounts_fixture as fx
from tools.launcher import device_grants as grants
from tools.launcher import players
from tools.launcher.accounts import REMEMBERED, TEMPORARY, Accounts
from tools.launcher.device_fixture import Native
from tools.launcher.library import write


def test_opt_in_requires_explicit_boolean(tmp_path):
    path = tmp_path / "accounts.json"
    for value in (False, None, 1, "true", True):
        write(
            path,
            {
                "enabled": True,
                "native_pairing": value,
                "origin": "https://games.example",
                "provider": {"issuer": "https://id.example", "client_id": "example"},
            },
        )
        assert players.load_settings(path).native_pairing is (value is True)
    assert not players.Settings("https://games.example", "issuer", "client").native_pairing


async def test_pairing_is_disabled_by_default():
    async with fx.stack() as s, fx.Browser(s) as alice, Native(s) as app:
        await alice.sign_in("alice", invite=s.invite())
        assert not (await (await alice.refresh()).json())["pairing"]
        assert (await app.form(grants.AUTHORIZE, {"client_id": grants.CLIENT}))[0] == 404
        assert (await app.poll("missing"))[0] == 404
        assert (await alice.post("/account/pair", {})).status == 404


async def test_pending_backoff_denial_expiry_and_one_winner_after_service_restart(caplog):
    caplog.set_level(logging.DEBUG, logger="authlib.oauth2.rfc8628.device_code")
    async with fx.stack(native_pairing=True) as s, fx.Browser(s) as alice, Native(s) as app:
        await alice.sign_in("alice", invite=s.invite(name="Alice"))
        data = await app.request_code()
        assert data["verification_uri"] == s.origin + "/account"
        assert set(data) == {"verification_uri", "user_code", "device_code", "expires_in", "interval"}
        assert grants.CODE.fullmatch(data["user_code"])
        code = data["device_code"]
        s.offset += data["interval"]
        assert await app.poll(code) == (400, {"error": "authorization_pending"})
        assert await app.poll(code) == (400, {"error": "slow_down"})
        s.offset += data["interval"] + 1
        assert await app.poll(code) == (400, {"error": "slow_down"})
        s.offset += data["interval"] + 10
        assert await app.poll(code) == (400, {"error": "authorization_pending"})
        decision = {"code": data["user_code"], "approve": False}
        assert (await alice.post("/account/pair", decision)).status == 200
        assert await app.poll(code) == (400, {"error": "access_denied"})
        second = await app.request_code()
        s.offset += second["expires_in"]
        assert await app.poll(second["device_code"]) == (400, {"error": "expired_token"})
        assert (
            await alice.post("/account/pair", {"code": second["user_code"], "approve": True})
        ).status == 400
        final = await app.request_code()
        approval = {"code": final["user_code"], "approve": True}
        assert (await alice.post("/account/pair", approval)).status == 200
        assert (await alice.post("/account/pair", approval)).status == 400
        await s.stop()
        await s.start()
        answers = await asyncio.gather(*(app.poll(final["device_code"]) for _ in range(3)))
        assert sorted(x[0] for x in answers) == [200, 400, 400]
        tokens = next(data for status, data in answers if status == 200)
        assert {tokens["scope"], tokens["token_type"]} == {"play", "Bearer"}
        assert tokens["expires_in"] == grants.ACCESS_SECONDS
        assert (await app.use(tokens))["name"] == "Alice"
        stored = b"".join(p.read_bytes() for p in s.folder.glob("accounts.sqlite3*"))
        for secret in (
            final["device_code"],
            final["user_code"],
            tokens["access_token"],
            tokens["refresh_token"],
        ):
            assert secret.encode() not in stored and secret not in caplog.text
        assert not s.accounts.resolve(tokens["access_token"])
        assert not s.accounts.resolve(tokens["refresh_token"])
        assert not s.accounts.resolve(tokens["access_token"], native_origin="https://elsewhere.example")
        assert not s.accounts.resolve(tokens["refresh_token"], native_origin=s.origin)


@pytest.mark.parametrize("end", ["signout", "everywhere", "revoke"])
async def test_grant_requires_a_live_approver_at_exchange(end):
    async with fx.stack(native_pairing=True) as s, fx.Browser(s) as alice, Native(s) as app:
        await alice.sign_in("alice", invite=s.invite())
        device = await app.request_code()
        payload = {"code": device["user_code"], "approve": True}
        assert (await alice.post("/account/pair", payload)).status == 200
        if end == "revoke":
            s.accounts.revoke_user(s.accounts.users()[0]["id"])
        else:
            path = "/account/signout" if end == "signout" else "/account/signout-everywhere"
            assert (await alice.post(path, {})).status == 200
        assert await app.poll(device["device_code"]) == (400, {"error": "access_denied"})


async def test_consent_requires_fresh_browser_csrf_and_same_origin_and_limits_attempts():
    async with fx.stack(native_pairing=True) as s, fx.Browser(s) as alice, Native(s) as app:
        await alice.sign_in("alice", invite=s.invite())
        s.offset += 661
        device = await app.request_code()
        payload = {"code": device["user_code"], "approve": True}
        assert (await alice.post("/account/pair", payload, csrf=False)).status == 403
        assert (
            await alice.post("/account/pair", payload, origin="https://elsewhere.example")
        ).status == 403
        stale = await alice.post("/account/pair", payload)
        assert stale.status == 401 and (await stale.json())["reauth"]
        assert await alice.sign_in("alice", reauth=True) == (302, "/account?confirmed=1")
        for _ in range(grants.MAX_ATTEMPTS):
            assert (await alice.post("/account/pair", {"code": "INVALID"})).status == 400
        assert (await alice.post("/account/pair", payload)).status == 429
        s.offset += 61
        assert (await alice.post("/account/pair", payload)).status == 200


async def test_form_endpoints_reject_cookies_foreign_origins_duplicates_scope_and_unknown_clients():
    async with fx.stack(native_pairing=True) as s, Native(s) as app:
        client = {"client_id": grants.CLIENT}
        for headers in (
            {"Origin": "https://elsewhere.example"},
            {"Cookie": "x=y"},
            {"Authorization": "Bearer wrong"},
            {"Host": "other.example"},
        ):
            assert (await app.form(grants.AUTHORIZE, client, headers=headers))[0] == 403
        assert (await app.form(grants.AUTHORIZE, {"client_id": "other"}))[1] == {"error": "invalid_client"}
        for data in (
            client | {"scope": "play admin"},
            client | {"remember": "1"},
            client | {"redirect_uri": "https://wrong.example"},
            [("client_id", grants.CLIENT)] * 2,
        ):
            assert (await app.form(grants.AUTHORIZE, data))[0] == 400
        assert (await app.form(grants.TOKEN, client | {"grant_type": "password"}))[0] == 400
        assert (await app.form(grants.TOKEN + "?code=invalid", client))[0] == 400
        assert (await app.poll("bad"))[1] == {"error": "invalid_grant"}
        status, reply = await app.form(grants.AUTHORIZE, client, headers={"Origin": s.origin})
        assert status == 200 and reply["user_code"]
        with pytest.MonkeyPatch.context() as m:
            m.setattr(grants, "MAX_PENDING", 1)
            assert (await app.form(grants.AUTHORIZE, client))[0] == 429


async def test_native_scope_mixed_credentials_and_websocket_guards():
    async with fx.stack(native_pairing=True) as s, fx.Browser(s) as alice, Native(s) as app:
        await alice.sign_in("alice", invite=s.invite(["range"], name="Alice"))
        tokens = await app.pair(alice)
        me = await (await app.refresh()).json()
        assert me["scope"] == "play" and me["role"] == "player" and not me["recent"] and not me["pairing"]
        assert app.csrf != alice.csrf
        status, library = await app.library()
        assert status == 200 and set(library["standby"]) == {"range"}
        for path in ("/account", "/account/devices", "/account/callback", "/invite", "/signin"):
            assert (await app.get(path)).status == 403
        for path in (
            "/account/start",
            "/account/devices/remove",
            "/account/pair",
            "/account/signout-everywhere",
            "/api/discover",
        ):
            assert (await app.post(path, {})).status == 403
        assert (await app.post("/api/shelf", {}, csrf=False)).status == 403
        assert (await app.post("/api/shelf", {}, origin="https://elsewhere.example")).status == 403
        assert (await app.get("/api/library", headers={"Cookie": "other=x"})).status == 403
        assert (
            await app.get("/api/library", headers={"Authorization": "Bearer " + alice.cookie().value})
        ).status == 401
        assert (
            await alice.get(
                "/api/library",
                headers={"Origin": s.origin, "Authorization": "Bearer " + tokens["access_token"]},
            )
        ).status == 403
        async with ClientSession(headers={"Authorization": "Bearer " + tokens["access_token"]}) as raw:
            assert (await raw.get(s.origin + "/api/library", ssl=s.client_tls)).status == 403
            with pytest.raises(WSServerHandshakeError):
                await raw.ws_connect(s.origin + "/stream/ready", ssl=s.client_tls)
        bad = await app.stream("ready", first=alice.csrf)
        assert await fx.closed(bad) == 1008
        assert (await app.api("standby", {"id": "slipstream", "enabled": True}))[0] == 400
        assert (await app.post("/account/signout", {})).status == 200
        assert (await app.library())[0] == 401 and (await alice.library())[0] == 200
        assert (await app.renew(tokens["refresh_token"]))[0] == 400


async def test_restart_renew_during_play_then_remove_without_interrupting_bob():
    async with (
        fx.stack(b"video", native_pairing=True, max_vms=2) as s,
        fx.Browser(s) as alice,
        fx.Browser(s) as bob,
        Native(s) as first,
    ):
        await alice.sign_in("alice", invite=s.invite(name="Alice"))
        await bob.sign_in("bob", invite=s.invite(name="Bob"))
        original = await first.pair(alice)
        saved = original["refresh_token"]
        old_csrf = first.csrf
        await s.stop()
        await s.start()
        async with Native(s) as app:
            status, replacement = await app.renew(saved)
            assert status == 200 and replacement["refresh_token"] != saved
            assert (await first.library())[0] == 401
            me = await app.use(replacement)
            assert me["csrf"] == old_csrf and me["name"] == "Alice"
            _, a, aws = await app.launch("range")
            _, b, bws = await bob.launch("range")
            try:
                assert a["session"]["sid"] != b["session"]["sid"]
                assert await fx.frame(aws) and await fx.frame(bws)
                s.offset += grants.ACCESS_SECONDS - 40
                status, renewed = await app.renew(replacement["refresh_token"])
                assert status == 200 and (await app.use(renewed))["csrf"] == old_csrf
                s.offset += 45
                await asyncio.sleep(players.CHECK_STREAMS + 0.1)
                assert await fx.frame(aws)
                devices = (await (await alice.get("/account/devices")).json())["devices"]
                native = next(d for d in devices if d["name"].startswith("Virtax desktop"))
                assert not native["current"] and native["remembered"]
                target = {"id": native["id"]}
                assert (await bob.post("/account/devices/remove", target)).status in (401, 404)
                assert await fx.frame(aws)
                assert await alice.sign_in("alice", reauth=True) == (302, "/account?confirmed=1")
                assert (await alice.post("/account/devices/remove", target)).status == 200
                assert await fx.closed(aws, 2) == 4401
                assert (await app.library())[0] == 401
                assert (await app.renew(renewed["refresh_token"]))[1] == {"error": "invalid_grant"}
                assert (
                    await fx.frame(bws)
                    and (await bob.library())[1]["session"]["sid"] == b["session"]["sid"]
                )
                assert (await alice.library())[0] == 200
            finally:
                await aws.close()
                await bws.close()


async def test_spent_refresh_revokes_only_its_device_even_after_several_rotations():
    async with (
        fx.stack(b"video", native_pairing=True) as s,
        fx.Browser(s) as alice,
        Native(s) as app,
        Native(s) as other,
    ):
        await alice.sign_in("alice", invite=s.invite())
        first = await app.pair(alice)
        await other.pair(alice)
        _, second = await app.renew(first["refresh_token"])
        _, last = await app.renew(second["refresh_token"])
        await app.use(last)
        _, _, ws = await app.launch("range")
        assert await fx.frame(ws)
        assert await app.renew(first["refresh_token"]) == (400, {"error": "invalid_grant"})
        assert (await app.library())[0] == 401
        assert await fx.closed(ws, 3) == 4401
        assert (await app.renew(last["refresh_token"]))[0] == 400
        assert (await other.library())[0] == (await alice.library())[0] == 200


@pytest.mark.parametrize("remember", [True, False])
async def test_missing_renewal_ends_play_and_idle_or_absolute_expiry_ends_the_grant(remember):
    async with fx.stack(b"frame", native_pairing=True) as s, fx.Browser(s) as alice, Native(s) as app:
        await alice.sign_in("alice", invite=s.invite())
        tokens = await app.pair(alice, remember=remember)
        me = await (await app.refresh()).json()
        limits = REMEMBERED if remember else TEMPORARY
        assert me["remembered"] is remember
        assert abs(me["expires"] - s.clock() - limits["absolute"]) < 2
        _, _, ws = await app.launch("range")
        assert await fx.frame(ws)
        s.offset += grants.ACCESS_SECONDS + 1
        assert (await app.library())[0] == 401
        assert await fx.closed(ws, 3) == 4401
        status, renewed = await app.renew(tokens["refresh_token"])
        assert status == 200
        s.offset += limits["idle"] + 1
        assert (await app.renew(renewed["refresh_token"]))[0] == 400
        s.offset = 0
        fresh = await app.pair(alice, remember=remember)
        while s.offset < limits["absolute"] - 60:
            s.offset = min(s.offset + limits["idle"] - 10, limits["absolute"] - 60)
            status, fresh = await app.renew(fresh["refresh_token"])
            assert status == 200
        assert 55 <= fresh["expires_in"] <= 60
        s.offset += 61
        assert (await app.renew(fresh["refresh_token"]))[0] == 400


async def test_additive_schema_preserves_an_existing_browser_login_and_disabling_pairing_closes_access():
    async with fx.stack(native_pairing=True) as s, fx.Browser(s) as alice, Native(s) as app:
        await alice.sign_in("alice", invite=s.invite())
        await s.stop()
        with s.accounts.connect() as db:
            for table in ("refreshes", "native_devices", "pairing_attempts", "pairing"):
                db.execute("DROP TABLE " + table)
        await s.start()
        restored = Accounts(s.accounts.path, players=s.accounts.players)
        assert restored.resolve(alice.cookie().value)
        tokens = await app.pair(alice)
        await s.stop()
        s.settings = replace(s.settings, native_pairing=False)
        await s.start()
        assert (await app.library())[0] == 403
        assert (await app.renew(tokens["refresh_token"]))[0] == 404
        assert (await alice.library())[0] == 200


async def test_parallel_refresh_replay_revokes_the_successor_and_browser_logout_all_reaches_other_apps():
    async with (
        fx.stack(native_pairing=True) as s,
        fx.Browser(s) as alice,
        Native(s) as first,
        Native(s) as second,
    ):
        await alice.sign_in("alice", invite=s.invite())
        original = await first.pair(alice)
        other = await second.pair(alice)
        a, b = await asyncio.gather(*(first.renew(original["refresh_token"]) for _ in range(2)))
        assert sorted((a[0], b[0])) == [200, 400]
        successor = a[1] if a[0] == 200 else b[1]
        assert (await first.renew(successor["refresh_token"]))[0] == 400
        assert (await second.library())[0] == 200
        assert (await alice.post("/account/signout-everywhere", {})).status == 200
        assert (await second.library())[0] == 401
        assert (await second.renew(other["refresh_token"]))[0] == 400


async def test_desktop_needs_a_current_lease_to_take_a_browser_stream_and_cannot_steal_bobs():
    async with (
        fx.stack(b"test", native_pairing=True) as s,
        fx.Browser(s) as alice,
        fx.Browser(s) as bob,
        Native(s) as app,
    ):
        await alice.sign_in("alice", invite=s.invite())
        await bob.sign_in("bob", invite=s.invite())
        await app.pair(alice)
        _, state, original = await alice.launch("range")
        _, other, other_ws = await bob.launch("range")
        assert await fx.frame(original) and await fx.frame(other_ws)
        _, lib = await app.library()
        lease = lib["standby"]["range"]["viewer"]
        options = {"sid": state["session"]["sid"], "fps": 60, "codec": "av1", "quality": "balanced"}

        async def attach(**request):
            ws = await app.stream("ready")
            await ws.send_json(options | request)
            return ws

        assert await fx.closed(await attach()) == 4009
        assert await fx.closed(await attach(moveFrom="0" * 16)) == 4004
        assert await fx.closed(await attach(sid=other["session"]["sid"], moveFrom=lease)) == 4004
        assert await fx.frame(original) and await fx.frame(other_ws)
        moved = await attach(moveFrom=lease)
        assert await fx.closed(original) == 4010 and await fx.frame(moved)
        assert (await app.post("/account/signout", {})).status == 200
        assert await fx.closed(moved) == 4401 and await fx.frame(other_ws)
        await other_ws.close()


async def test_quota_and_scope_fail_closed_without_minting_extra_devices(monkeypatch):
    monkeypatch.setattr(grants, "MAX_DEVICES", 1)
    async with fx.stack(native_pairing=True) as s, fx.Browser(s) as alice, Native(s) as app:
        await alice.sign_in("alice", invite=s.invite())
        first = await app.pair(alice)
        fields = {
            "client_id": grants.CLIENT,
            "grant_type": "refresh_token",
            "refresh_token": first["refresh_token"],
        }
        assert await app.form(grants.TOKEN, fields | {"scope": "accounts"}) == (
            400,
            {"error": "invalid_scope"},
        )
        next_code = await app.request_code()
        assert (
            await alice.post("/account/pair", {"code": next_code["user_code"], "approve": True})
        ).status == 200
        assert await app.poll(next_code["device_code"]) == (400, {"error": "access_denied"})
        assert (await app.library())[0] == 200
        assert (await app.renew(first["refresh_token"]))[0] == 200


async def test_refresh_history_is_bounded_by_the_device_lifetime_and_budget(monkeypatch):
    monkeypatch.setattr(grants, "MAX_ROTATIONS", 1)
    async with fx.stack(native_pairing=True) as s, fx.Browser(s) as alice, Native(s) as app:
        await alice.sign_in("alice", invite=s.invite())
        first = await app.pair(alice)
        status, second = await app.renew(first["refresh_token"])
        assert status == 200
        await app.use(second)
        assert await app.renew(second["refresh_token"]) == (400, {"error": "invalid_grant"})
        assert (await app.library())[0] == 401
        with s.accounts.connect() as db:
            assert db.execute("SELECT count(*) FROM refreshes").fetchone()[0] == 2


async def test_an_incomplete_request_cannot_write_after_revocation(monkeypatch):
    async with fx.stack(native_pairing=True) as s, fx.Browser(s) as alice, Native(s) as app:
        await alice.sign_in("alice", invite=s.invite())
        await app.pair(alice)
        checked, resume = asyncio.Event(), asyncio.Event()
        original = Accounts.resolve

        def signal(*args, **kwargs):
            result = original(*args, **kwargs)
            if result and result.native:
                checked.set()
            return result

        monkeypatch.setattr(Accounts, "resolve", signal)

        async def delayed():
            yield b'{"favorite":"range",'
            await resume.wait()
            yield b'"enabled":true}'

        async with asyncio.timeout(4):
            write = asyncio.create_task(
                app.http.post(
                    s.origin + "/api/shelf",
                    data=delayed(),
                    ssl=s.client_tls,
                    headers={"Content-Type": "application/json", "X-Virtax-CSRF": app.csrf},
                )
            )
            await checked.wait()
            assert (await alice.post("/account/signout-everywhere", {})).status == 200
            resume.set()
            assert (await write).status == 401
        await alice.sign_in("alice")
        assert not (await alice.library())[1]["favorites"]


@pytest.mark.parametrize("remember", [True, False])
async def test_consent_identifies_the_current_players_shorter_deadline(remember):
    async with (
        fx.stack(native_pairing=True) as s,
        fx.Browser(s) as alice,
        fx.Browser(s) as bob,
        Native(s) as app,
    ):
        # The approving browser can have a shorter lifetime than the desktop.
        await alice.sign_in("alice", invite=s.invite(), remember=False)
        await bob.sign_in("bob", invite=s.invite())
        player = (await (await alice.refresh()).json())["player"]
        request = await app.request_code(remember=remember)
        payload = {"code": request["user_code"]}
        regular = {"remember": remember, "scope": "play"}
        assert await (await alice.post("/account/pair", payload)).json() == regular
        assert s.accounts.expire(player, 3600)
        deadline = next(row["expires"] for row in s.accounts.users() if row["id"] == player)
        assert await (await alice.post("/account/pair", payload)).json() == {
            **regular,
            "access_until": deadline,
        }
        assert await (await bob.post("/account/pair", payload)).json() == regular
        assert s.accounts.expire(player, 60 * 86400)
        assert await (await alice.post("/account/pair", payload)).json() == regular
        assert (await alice.post("/account/pair", {**payload, "approve": False})).status == 200
