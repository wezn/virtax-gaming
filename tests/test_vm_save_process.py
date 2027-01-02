"""Lose a real disposable player server in mid-stream. The guest is simulated."""

import asyncio
import secrets
import signal
from types import SimpleNamespace

import pytest

from tools.launcher import accounts_fixture as fx
from tools.launcher import flight_save, identity, vm_demo, vm_save_test
from tools.launcher.library import write


def test_backup_trial_only_damages_its_disposable_second_generation(tmp_path):
    owner = "u" + "2" * 12
    players = tmp_path / "players"
    slot = flight_save.Slot(players / owner, owner, "a" * 64)
    identity.provision(players, {"player": owner, "role": "player", "games": ["slipstream"]})
    data = flight_save.FLIGHT.pack(1, 5, 80, 3, 0, 0.2, 40, 1, 1, 1, 2.5, secrets.token_bytes(16))
    revision = slot.save(data, "")
    (original,) = (slot.storage / "saves").iterdir()
    before = original.read_bytes()
    stack = SimpleNamespace(folder=tmp_path / "elsewhere", accounts=SimpleNamespace(players=players))
    with pytest.raises(ValueError, match="disposable"):
        vm_save_test.damage_newer_test_copy(stack, slot, revision, data)
    assert list(original.parent.iterdir()) == [original] and original.read_bytes() == before
    stack.folder = tmp_path
    invalid = vm_save_test.damage_newer_test_copy(stack, slot, revision, data)
    assert slot.describe()["status"] == "backup" and slot.load(revision) == data
    with pytest.raises(ValueError, match="changed"):
        slot.load(invalid)
    assert original.read_bytes() == before
    fresh = slot.save(data, revision)
    assert slot.describe()["status"] == "saved" and slot.load(fresh) == data
    assert original.read_bytes() == before


async def test_termination_unwinds_the_account_trial_and_restores_the_handler(monkeypatch):
    events = []
    loop = asyncio.get_running_loop()
    original = signal.getsignal(signal.SIGTERM)
    monkeypatch.setattr(loop, "add_signal_handler", lambda sig, action: loop.call_soon(action))
    monkeypatch.setattr(loop, "remove_signal_handler", lambda sig: events.append(sig))

    async def trial():
        with vm_save_test.cancel_on_termination():
            try:
                await asyncio.sleep(1)
            finally:
                events.append("cleanup")

    with pytest.raises(asyncio.CancelledError):
        await asyncio.create_task(trial())
    assert events == ["cleanup", signal.SIGTERM]
    assert signal.getsignal(signal.SIGTERM) == original


async def test_lost_player_process_keeps_the_same_session_and_guest():
    game = "slipstream"
    async with fx.stack(b"frame") as stack, fx.Browser(stack) as viewer:
        write(stack.config, {"apps": [], "virtax_slipstream": True})
        assert (await viewer.sign_in("alice", invite=stack.invite([game])))[0] in (302, 303)
        status, info, original = await viewer.launch(game, 1080)
        assert status == 200 and await fx.frame(original)
        sid = info["session"]["sid"]
        owner = (await (await viewer.refresh()).json())["player"]
        vm = stack.standby(owner, game)
        room, task = stack.rooms[owner, game]
        await original.close()
        await vm_demo.wait_for(vm, "paused", seconds=4)
        await stack.stop()
        async with vm_save_test.disposable_server(stack, vm):
            assert (await (await viewer.refresh()).json())["player"] == owner
            assert (await viewer.library())[1]["session"]["sid"] == sid
            stream = await viewer.stream(sid)
            assert await fx.frame(stream) and room.phase == "playing"
        async with asyncio.timeout(5):
            assert await fx.frame(stream) is None
            await stream.close()
            await vm_demo.wait_for(vm, "paused")
        assert not task.done() and room.machine.streams == 2
        await stack.start()
        assert (await viewer.library())[1]["session"]["sid"] == sid
        again = await viewer.stream(sid)
        try:
            assert await fx.frame(again) and room.machine.streams == 3
        finally:
            await again.close()
