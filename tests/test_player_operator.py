"""Player-service operator tests. All credentials, accounts and VM units are synthetic."""

import asyncio
import json
import sqlite3

import pytest

from tools.launcher import accounts_fixture as fx
from tools.launcher import identity, library, players
from tools.launcher.accounts import HOUR, AccessDenied, Accounts
from tools.launcher.device_fixture import Native


@pytest.fixture
def operator(tmp_path):
    store = Accounts(tmp_path / "accounts.db", players=tmp_path / "players")
    settings = tmp_path / "settings.json"
    config = tmp_path / "library.json"
    library.write(
        settings,
        {
            "enabled": True,
            "origin": "https://games.example",
            "provider": {"issuer": "https://login.example", "client_id": "test"},
        },
    )
    library.write(config, {"apps": [], "virtax_range": True, "virtax_slipstream": True})
    units = []
    stopped = []

    async def stop(name):
        stopped.append(name)

    def cli(*args):
        players.admin(
            list(map(str, args)),
            accounts=store,
            config=config,
            settings_path=settings,
            units=lambda: units,
            stop=stop,
        )

    return store, cli, units, stopped


def test_private_invite_deadline_grant_lost_device_and_scoped_revoke(operator, tmp_path, capsys):
    store, cli, units, stopped = operator
    now = 1_700_000_000
    store.clock = lambda: now
    cli("games")
    assert json.loads(capsys.readouterr().out) == ["range", "slipstream"]
    path = tmp_path / "invite"
    cli(
        "invite",
        "--label",
        "A",
        "--game",
        "range",
        "--hours",
        1,
        "--access-hours",
        2,
        "--max-vms",
        1,
        "--output",
        path,
    )
    assert path.stat().st_mode & 0o777 == 0o600
    url, code = path.read_text().strip().split("#")
    assert url == "https://games.example/invite"
    cli("list")
    log = capsys.readouterr()
    assert code not in log.out + log.err and "https://" not in log.out
    now += 20 * 60
    alice = store.sign_in("id", "subject-a", invite=code)
    bob = store.sign_in("id", "subject-b", invite=store.invite(["range"], name="B"))
    assert alice.quota == 1 and store.users()[0]["expires"] == now + 2 * HOUR
    assert "quota" not in alice.contract()
    cli("quota", alice.id, "--max-vms", 0)
    assert store.user(alice.id).quota == 0
    cli("expire", alice.id, "--hours", 3)
    assert store.users()[0]["expires"] == now + 3 * HOUR and store.user(alice.id).quota == 0
    cli("quota", alice.id, "--inherit")
    assert store.user(alice.id).quota is None and store.users()[0]["expires"] == now + 3 * HOUR
    lost, device = store.start_session(alice, remember=True, auth_time=now)
    other, rival = store.start_session(bob, remember=True, auth_time=now)
    capsys.readouterr()
    cli("devices", alice.id)
    output = capsys.readouterr().out
    assert json.loads(output)[0]["id"] == device.id
    assert all(secret not in output for secret in (rival.id, device.csrf, lost, "subject-a"))
    with pytest.raises(SystemExit, match="No such device"):
        cli("remove-device", alice.id, rival.id)
    cli("remove-device", alice.id, device.id)
    assert not store.resolve(lost) and store.resolve(other)
    cli("grant", alice.id, "--game", "range", "--game", "slipstream")
    assert store.user(alice.id).games == ("range", "slipstream")
    run = identity.unit(alice.id, "range")
    units.extend(
        [
            run,
            run + ".service",
            run + "/x",
            "virtax-range",
            identity.unit(bob.id, "range"),
            "virtax-player-unknown-range",
            identity.unit("u000000000000", "range"),
        ]
    )
    cli("grant", alice.id, "--game", "slipstream")
    assert stopped == [run]
    units.append(identity.unit(alice.id, "slipstream"))
    stopped.clear()
    cli("revoke", alice.id)
    assert stopped == [run, units[-1]]
    assert not store.user(alice.id) and store.resolve(other)
    for cmd in (("grant", "--game", "range"), ("expire", "--hours", 2), ("quota", "--inherit")):
        with pytest.raises(SystemExit, match="No active"):
            cli(cmd[0], alice.id, *cmd[1:])


def test_failed_invite_delivery_cancels_only_the_new_code(operator, tmp_path, capsys):
    store, cli, _, _ = operator
    original = store.invite(["range"], name="A")
    path = tmp_path / "existing"
    path.write_text("unchanged")
    dest = tmp_path / "link"
    dest.symlink_to(path)
    args = ("invite", "--label", "B", "--game", "range")
    with pytest.raises(SystemExit, match="--output"):
        cli(*args)
    with pytest.raises(SystemExit, match="private storage"):
        cli(*args, "--output", dest)
    assert path.read_text() == "unchanged"
    assert [t["state"] for t in store.invites()] == ["open", "revoked"]
    assert store.check_invite(original)
    assert "https://" not in capsys.readouterr().out
    cli("cancel-invite", original.split(".")[0])
    assert all(t["state"] == "revoked" for t in store.invites())


@pytest.mark.parametrize(
    "field,value",
    [
        ("--max-vms", -1),
        ("--max-vms", 9),
        ("--hours", 0),
        ("--access-hours", 9000),
        ("--access-hours", "nan"),
    ],
)
def test_invalid_terms_never_create_a_code(operator, tmp_path, field, value):
    store, cli, _, _ = operator
    with pytest.raises(SystemExit):
        cli("invite", "--label", "A", "--game", "range", "--output", tmp_path / "ticket", field, value)
    assert not store.invites()


def test_no_discovery_desktop_launchers_or_shelf_leak(operator, tmp_path, monkeypatch, capsys):
    store, cli, _, _ = operator
    config = tmp_path / "library.json"
    library.write(
        config,
        {
            "apps": [
                {"id": "range", "name": "Store", "kind": "launcher", "command": ["/bin/false"]},
                {"id": "steam", "name": "Launcher", "kind": "launcher", "command": ["/bin/false"]},
            ],
            "virtax_range": True,
            "virtax_slipstream": True,
        },
    )
    monkeypatch.setattr(library, "installed", lambda *a, **k: pytest.fail("scanned host discovery"))
    cli("games")
    assert json.loads(capsys.readouterr().out) == ["slipstream"]
    for key in ("range", "steam", "win-guess", "virtax_range"):
        with pytest.raises(SystemExit, match="games command"):
            cli("invite", "--label", "A", "--game", key, "--output", tmp_path / "ticket")
    user = store.sign_in("issuer", "A", invite=store.invite(["range", "steam", "slipstream"], name="A"))
    private = players.PlayerLibrary(user, store.storage(user.id), config)
    assert [a["id"] for a in private.describe()["apps"]] == ["slipstream"]


def test_failed_setup_keeps_the_invite_and_restart_retains_deadlines(operator, tmp_path, monkeypatch):
    store, _, _, _ = operator
    ticket = store.invite(["range"], name="A", quota=1, access=60)
    with monkeypatch.context() as patch:

        def fail(*args, **kwargs):
            raise OSError("out of space")

        patch.setattr(store, "storage", fail)
        with pytest.raises(OSError):
            store.sign_in("issuer", "A", invite=ticket)
    assert store.users() == [] and store.check_invite(ticket)
    alice = store.sign_in("issuer", "A", invite=ticket)
    token, session = store.start_session(alice, remember=True, auth_time=store.now())
    rest = Accounts(store.path, clock=lambda: session.expires, players=store.players)
    assert not rest.resolve(token) and not rest.alive(session.id) and not rest.user(alice.id)
    assert rest.users()[0]["expired"] and not rest.devices(alice.id)
    assert not rest.expire(alice.id, 3600) and not rest.set_quota(alice.id, 2)
    with pytest.raises(AccessDenied):
        rest.sign_in("issuer", "A")
    with pytest.raises(AccessDenied):
        rest.start_session(alice, remember=True, auth_time=rest.now())
    assert rest.revoke_user(alice.id)


async def test_deadline_during_native_play_and_recovery_leave_bob_online(monkeypatch):
    monkeypatch.setattr(players, "SWEEP_SECONDS", 0.05)
    async with (
        fx.stack(b"card", native_pairing=True) as s,
        fx.Browser(s) as alice,
        Native(s) as app,
        fx.Browser(s) as bob,
    ):
        ticket = s.accounts.invite(["range"], name="A", access=180)
        await alice.sign_in("alice", invite=ticket)
        await bob.sign_in("bob", invite=s.invite())
        tokens = await app.pair(alice)
        assert 170 <= tokens["expires_in"] <= 180
        _, _, aws = await app.launch("range")
        _, _, bws = await bob.launch("range")
        assert await fx.frame(aws) and await fx.frame(bws)
        s.offset += 90
        status, new = await app.renew(tokens["refresh_token"])
        assert status == 200 and 80 <= new["expires_in"] <= 90
        await app.use(new)
        s.offset += 91
        assert await fx.closed(aws) == 4401
        assert (await app.renew(new["refresh_token"]))[0] == 400
        assert (await alice.library())[0] == 401
        assert await alice.sign_in("alice") == (302, "/signin?error=revoked")
        assert await fx.frame(bws) and (await bob.library())[0] == 200
        await bws.close()


async def test_withdrawn_grant_closes_stream_without_polling_and_stops_paused_unit_after_restart(
    monkeypatch,
):
    monkeypatch.setattr(players, "SWEEP_SECONDS", 0.1)
    async with fx.stack(b"card") as s, fx.Browser(s) as alice, fx.Browser(s) as bob:
        await alice.sign_in("alice", invite=s.invite())
        await bob.sign_in("bob", invite=s.invite())
        who = (await (await alice.get("/account/session")).json())["player"]
        _, _, aws = await alice.launch("range")
        _, _, bws = await bob.launch("range")
        assert await fx.frame(aws) and await fx.frame(bws)
        assert s.accounts.grant(who, ["slipstream"])
        assert await fx.closed(aws) == 4004
        assert await fx.frame(bws)
        assert set((await alice.library())[1]["standby"]) == {"slipstream"}
        assert (await alice.api("standby", {"id": "range", "enabled": True}))[0] == 400
        _, _, play = await alice.launch("slipstream")
        assert await fx.frame(play)
        await play.close()
        await bws.close()
        await s.stop()
        assert s.accounts.grant(who, ["range"])
        await s.start()
        async with asyncio.timeout(3):
            while any(identity.owner(u) == who for u in s.units()):  # noqa: ASYNC110
                await asyncio.sleep(0.02)
        assert len(s.units()) == 1 and (await bob.library())[1]["session"]["app"] == "range"


async def test_queued_admission_rechecks_grant_and_quota_and_cannot_raise_the_host_limit():
    async with fx.stack(max_vms=4, max_vms_per_player=1) as s:
        store, policy = s.accounts, s.capacity
        person = store.sign_in("id", "one", invite=s.invite())

        async def queued():
            async with policy.admit(person.id, "range"):
                pytest.fail("Started after access changed")

        async with policy.lock:
            start = asyncio.create_task(queued())
            await asyncio.sleep(0)
            assert store.set_quota(person.id, 0)
        with pytest.raises(ValueError, match="Your VM limit"):
            await start
        assert store.set_quota(person.id, 8)
        policy.count = lambda: [identity.unit(person.id, "slipstream")]
        with pytest.raises(ValueError, match="Your VM limit"):
            await queued()
        policy.count = lambda: []
        async with policy.lock:
            start = asyncio.create_task(queued())
            await asyncio.sleep(0)
            assert store.grant(person.id, ["slipstream"])
        with pytest.raises(ValueError, match="no longer"):
            await start


async def test_stream_watch_survives_an_unavailable_store(monkeypatch):
    monkeypatch.setattr(players, "CHECK_STREAMS", 0.05)
    async with fx.stack(b"video") as s, fx.Browser(s) as alice:
        await alice.sign_in("alice", invite=s.invite())
        _, _, first = await alice.launch("range")
        assert await fx.frame(first)
        with monkeypatch.context() as patch:

            def fail(*args):
                raise sqlite3.OperationalError("failed read")

            patch.setattr(Accounts, "alive", fail)
            assert await fx.closed(first) == 4401
        async with asyncio.timeout(3):
            while (await alice.library())[1]["standby"]["range"]["phase"] != "paused":  # noqa: ASYNC110
                await asyncio.sleep(0.01)
        _, _, second = await alice.launch("slipstream")
        assert await fx.frame(second)
        s.accounts.end_all(s.accounts.users()[0]["id"])
        assert await fx.closed(second) == 4401


async def test_operator_stop_beating_the_stream_watch_still_signals_revocation(monkeypatch):
    monkeypatch.setattr(players, "CHECK_STREAMS", 60)
    monkeypatch.setattr(players, "SWEEP_SECONDS", 60)
    async with fx.stack(b"card") as s, fx.Browser(s) as alice:
        await alice.sign_in("alice", invite=s.invite())
        _, _, ws = await alice.launch("range")
        assert await fx.frame(ws)
        player = s.accounts.users()[0]["id"]
        s.accounts.revoke_user(player)
        await players.release_orphans(s.accounts, s.units, s.stop_unit, only=player, startup=False)
        assert await fx.closed(ws) == 4401


async def test_a_removed_browser_cannot_finish_dropping_another_device(monkeypatch):
    async with fx.stack() as s, fx.Browser(s) as primary, fx.Browser(s) as lost:
        await primary.sign_in("alice", invite=s.invite())
        await lost.sign_in("alice")
        owner = s.accounts.resolve(primary.cookie().value)
        other = s.accounts.resolve(lost.cookie().value)
        received, release = asyncio.Event(), asyncio.Event()
        resolve = Accounts.resolve

        def checked(*args, **kwargs):
            session = resolve(*args, **kwargs)
            if session and session.id == other.id:
                received.set()
            return session

        async def delayed():
            yield b'{"id":'
            await release.wait()
            yield json.dumps(owner.id).encode() + b"}"

        monkeypatch.setattr(Accounts, "resolve", checked)
        async with asyncio.timeout(4):
            request = asyncio.create_task(
                lost.http.post(
                    s.origin + "/account/devices/remove",
                    data=delayed(),
                    ssl=s.client_tls,
                    headers={
                        "Origin": s.origin,
                        "Content-Type": "application/json",
                        "X-Virtax-CSRF": lost.csrf,
                    },
                )
            )
            await received.wait()
            assert (await primary.post("/account/devices/remove", {"id": other.id})).status == 200
            release.set()
            assert (await request).status == 401
        assert (await primary.library())[0] == 200
