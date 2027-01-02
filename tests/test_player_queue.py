"""Revocation after authentication but before a queued player action."""

import asyncio
from contextlib import AsyncExitStack

import pytest
from aiohttp import ClientSession, TCPConnector, TraceConfig

from clients.native import access
from tools.launcher import accounts_fixture as fx
from tools.launcher import device_grants, flight_save, player_acceptance, players
from tools.launcher.device_fixture import Native
from tools.launcher.library import write


class Gate(asyncio.Lock):
    """Signal a real waiter without relying on sleep or on internal lock state."""

    def __init__(self):
        super().__init__()
        self.waiting = asyncio.Event()

    async def acquire(self):
        if self.locked():
            self.waiting.set()
        return await super().acquire()


async def remove_other(alice):
    rows = (await (await alice.get("/account/devices")).json())["devices"]
    (lost,) = [row["id"] for row in rows if not row["current"]]
    assert (await alice.post("/account/devices/remove", {"id": lost})).status == 200


@pytest.mark.parametrize("loss", ["browser", "paired", "expired", "renewed"])
async def test_waiting_for_capacity_does_not_reserve_a_vm_for_a_lost_device(loss):
    async with (
        fx.stack(b"frame", native_pairing=True) as s,
        fx.Browser(s) as alice,
        fx.Browser(s) as bob,
        fx.Browser(s) if loss == "browser" else Native(s) as device,
    ):
        await alice.sign_in("alice", invite=s.invite())
        await bob.sign_in("bob", invite=s.invite())
        if loss == "browser":
            await device.sign_in("alice")
        else:
            tokens = await device.pair(alice)
        # A client cannot pick the reference used inside the loopback server.
        device.http.headers[players.ACTION] = "client-supplied"
        _, state, peer = await bob.launch("range")
        assert await fx.frame(peer)
        gate = s.capacity.lock = Gate()
        try:
            async with gate:
                launch = asyncio.create_task(device.api("standby", {"id": "range", "enabled": True}))
                await asyncio.wait_for(gate.waiting.wait(), 4)
                if loss == "expired":
                    s.offset += device_grants.ACCESS_SECONDS + 1
                elif loss == "renewed":
                    status, renewed = await device.renew(tokens["refresh_token"])
                    assert status == 200
                    await device.use(renewed)
                else:
                    await remove_other(alice)
            status, result = await asyncio.wait_for(launch, 5)
            if loss == "renewed":
                assert status == 200 and len(s.units()) == 2
            else:
                if loss == "expired":
                    assert status == 409 and set(result) == {"error"}
                else:
                    assert status == 401 and not result
                assert len(s.units()) == 1
                assert (await alice.library())[1]["standby"]["range"]["phase"] == "off"
            assert await fx.frame(peer)
            assert (await bob.library())[1]["session"]["sid"] == state["session"]["sid"]
        finally:
            await peer.close()


@pytest.mark.parametrize("command", ["shelf", "move", "stop"])
async def test_device_removal_while_waiting_for_the_player_lock_keeps_the_trusted_viewer(
    monkeypatch, command
):
    gate = Gate()
    host = players.HostOnly()
    host.lock = gate
    monkeypatch.setattr(players, "HostOnly", lambda: host)
    async with fx.stack(b"frame", native_pairing=True) as s, fx.Browser(s) as alice, Native(s) as app:
        await alice.sign_in("alice", invite=s.invite())
        await app.pair(alice)
        _, state, original = await alice.launch("range")
        assert await fx.frame(original)
        _, catalog = await app.library()
        lease = catalog["standby"]["range"]["viewer"]
        sid = state["session"]["sid"]
        try:
            async with gate:
                if command == "move":
                    move = await app.stream("ready")
                    await move.send_json(
                        {"sid": sid, "moveFrom": lease, "fps": 60, "codec": "av1", "quality": "balanced"}
                    )
                else:
                    data = {"sid": sid} if command == "stop" else {"favorite": "range", "enabled": True}
                    pending = asyncio.create_task(app.api(command, data))
                await asyncio.wait_for(gate.waiting.wait(), 4)
                await remove_other(alice)
            if command == "move":
                assert await fx.closed(move) == 4401
            else:
                assert (await asyncio.wait_for(pending, 5))[0] == 401
            # A later edit has to acquire the same lock as the pending action.
            assert (await alice.api("shelf", {"favorite": "slipstream", "enabled": True}))[0] == 200
            info = (await alice.library())[1]
            assert info["favorites"] == ["slipstream"]
            assert info["standby"]["range"]["viewer"] == lease
            assert info["session"]["sid"] == sid and await fx.frame(original)
        finally:
            await original.close()


@pytest.mark.parametrize("step", ["export", "release"])
async def test_removal_during_save_preserves_the_paused_guest_and_any_committed_flight(monkeypatch, step):
    game = "slipstream"
    build = "a" * 64
    data = flight_save.FLIGHT.pack(1, 3, 121, 0, 0, 0.25, 40, 2, 1, 1, 3.25, b"x" * 16)

    class Guest(fx.Machine):
        save_build = build
        flight = data

    monkeypatch.setattr(fx, "Machine", Guest)
    monkeypatch.setattr(flight_save, "build_id", lambda: build)
    async with fx.stack(b"frame", native_pairing=True) as s, fx.Browser(s) as alice, Native(s) as app:
        write(s.config, {"apps": [], "virtax_slipstream": True, "virtax_slipstream_saves": True})
        await alice.sign_in("alice", invite=s.invite([game]))
        await app.pair(alice)
        player = (await (await alice.refresh()).json())["player"]
        _, state, original = await alice.launch(game)
        assert await fx.frame(original)
        await original.close()
        room, task = s.rooms[player, game]
        async with asyncio.timeout(3):
            while not room.park or room.using.locked():  # noqa: ASYNC110
                await asyncio.sleep(0.01)
        slot = (await app.library())[1]["standby"][game]["progress"]
        assert slot["canSaveAndRelease"]
        tenant = s.app[players.TENANTS][player]
        (machine,) = tenant.machines
        if step == "export":
            request = machine.request

            async def remove_on_export(action, command):
                result = await request(action, command)
                assert action == "export"
                await remove_other(alice)
                return result

            monkeypatch.setattr(machine, "request", remove_on_export)
        else:
            rows = (await (await alice.get("/account/devices")).json())["devices"]
            (lost,) = [row["id"] for row in rows if not row["current"]]

            def remove_on_build_check():
                assert s.accounts.end_session(lost, user_id=player)
                return build

            monkeypatch.setattr(flight_save, "build_id", remove_on_build_check)
        body = {"sid": state["session"]["sid"], "park": slot["park"], "revision": "", "release": True}
        assert (await app.api("save", body))[0] == 401
        assert room.phase == "paused" and not room.stopping and not task.done()
        saved = (await alice.library())[1]["standby"][game]["progress"]
        if step == "export":
            assert saved["status"] == "empty"
        else:
            assert machine.saves.load(saved["revision"]) == data
        assert not tenant.actions


@pytest.mark.parametrize("loss", ["device", "game"])
async def test_a_long_status_wait_does_not_return_a_reservation_after_withdrawal(monkeypatch, loss):
    monkeypatch.setattr(players, "SWEEP_SECONDS", 60)
    async with fx.stack(native_pairing=True) as s, fx.Browser(s) as alice, Native(s) as app:
        await alice.sign_in("alice", invite=s.invite())
        await app.pair(alice)
        assert (await app.library())[0] == 200
        player = (await (await alice.refresh()).json())["player"]
        tenant = s.app[players.TENANTS][player]
        (vm,) = [m for m in tenant.machines if m.game == "range"]
        entered, ready = asyncio.Event(), asyncio.Event()

        def state():
            entered.set()
            return {"phase": "ready" if ready.is_set() else "booting", "ticket": "private", "session": None}

        monkeypatch.setattr(vm, "state", state)
        response = asyncio.create_task(app.get("/api/status?watch=range&phase=booting"))
        await asyncio.wait_for(entered.wait(), 3)
        if loss == "device":
            await remove_other(alice)
        else:
            assert s.accounts.grant(player, ["slipstream"])
        ready.set()
        reply = await asyncio.wait_for(response, 3)
        assert reply.status == (401 if loss == "device" else 409)
        assert b"private" not in await reply.read() and not tenant.actions


@pytest.mark.parametrize("stream", [False, True])
async def test_lost_device_cannot_attach_or_edit_recents_after_a_slow_vm_claim(monkeypatch, stream):
    monkeypatch.setattr(players, "CHECK_STREAMS", 60)
    async with fx.stack(b"frame", native_pairing=True) as s, fx.Browser(s) as alice, Native(s) as app:
        await alice.sign_in("alice", invite=s.invite(["range"]))
        await app.pair(alice)
        player = (await (await alice.refresh()).json())["player"]
        assert (await app.api("standby", {"id": "range", "enabled": True}))[0] == 200
        (vm,) = s.app[players.TENANTS][player].machines
        rows = (await (await alice.get("/account/devices")).json())["devices"]
        (lost,) = [row["id"] for row in rows if not row["current"]]
        claim = vm.claim

        async def remove_during_claim(*args):
            await claim(*args)
            assert s.accounts.end_session(lost, user_id=player)

        monkeypatch.setattr(vm, "claim", remove_during_claim)
        command = {
            "id": "range",
            "ticket": vm.state()["ticket"],
            "height": 1080,
            "fps": 60,
            "codec": "av1",
            "quality": "balanced",
        }
        if stream:
            ws = await app.stream("ready")
            await ws.send_json(command)
            assert await fx.closed(ws) == 4401
        else:
            assert (await app.api("start", command))[0] == 401
        info = (await alice.library())[1]
        assert info["recent"] == [] and info["standby"]["range"]["phase"] == "paused"
        assert s.rooms[player, "range"][0].machine.streams == 0
        resumed = await alice.stream(info["session"]["sid"])
        try:
            assert await fx.frame(resumed)
        finally:
            await resumed.close()


async def test_removed_device_cannot_read_a_library_queued_behind_another_screen():
    queued = asyncio.Event()
    trace = TraceConfig()

    async def waiting(*args):
        queued.set()

    trace.on_connection_queued_start.append(waiting)
    async with fx.stack(b"frame", native_pairing=True) as s, fx.Browser(s) as alice, Native(s) as app:
        await alice.sign_in("alice", invite=s.invite())
        await app.pair(alice)
        assert (await app.library())[0] == 200
        player = (await (await alice.refresh()).json())["player"]
        tenant = s.app[players.TENANTS][player]
        # Use a single connection so the trusted viewer occupies the whole pool.
        await tenant.client.close()
        tenant.client = ClientSession(connector=TCPConnector(limit=1), trace_configs=[trace])
        _, _, viewer = await alice.launch("range")
        try:
            assert await fx.frame(viewer)
            read = asyncio.create_task(app.get("/api/library"))
            await asyncio.wait_for(queued.wait(), 3)
            await remove_other(alice)
            tenant.library.edit({"favorite": "slipstream", "enabled": True})
        finally:
            await viewer.close()
        reply = await asyncio.wait_for(read, 3)
        assert reply.status == 401 and b"slipstream" not in await reply.read()
        assert (await alice.library())[1]["favorites"] == ["slipstream"]


async def test_desktop_does_not_repeat_a_write_if_its_bearer_expires_after_commit(monkeypatch):
    monkeypatch.setattr(device_grants.Authorization, "INTERVAL", 0)
    async with fx.stack(b"frame", native_pairing=True) as s, AsyncExitStack() as cleanup:
        alice = await cleanup.enter_async_context(fx.Browser(s))
        vm = await player_acceptance.private_signin(alice, "alice", "slipstream")
        app = await player_acceptance.desktop_client(cleanup, alice, vm)
        library = s.app[players.TENANTS][vm.player].library
        edit = library.edit
        writes = []

        def expire_at_commit(change):
            edit(change)
            writes.append(change)
            if len(writes) == 1:
                s.offset += device_grants.ACCESS_SECONDS + 1

        monkeypatch.setattr(library, "edit", expire_at_commit)
        with pytest.raises(access.Refused) as err:
            await app.favorite("slipstream", True)
        assert not isinstance(err.value, access.SignedOut)
        assert len(writes) == 1
        assert (await app.library())["favorites"] == ["slipstream"]
