"""Exercise the real-VM harness guards without starting any VMs or hardware probes."""

import fcntl
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tools.launcher import accounts_vm_test, capacity_host, identity, player_trial, standby
from tools.launcher.library import write

ALICE = "u" + "a" * 12
BOB = "u" + "b" * 12


def test_one_unchanged_lock_per_path_through_cleanup(tmp_path, monkeypatch):
    lock = tmp_path / "trial.lock"
    lock.write_text("sentinel")
    events = []

    exclusive = capacity_host.exclusive

    @contextmanager
    def record(*args, **kwargs):
        with exclusive(*args, **kwargs):
            events.append("locked")
            yield
        events.append("released")

    def held():
        with lock.open() as f, pytest.raises(BlockingIOError):
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)

    async def exercise(path):
        held()
        events.append(path)
        return {"page_errors": []}

    monkeypatch.setattr(capacity_host, "exclusive", record)
    monkeypatch.setattr(player_trial.vm_demo, "check_idle", held)
    monkeypatch.setattr(capacity_host, "cpu", lambda: (0, 1))
    monkeypatch.setattr(capacity_host, "host_sample", lambda: ({"load1": 1}, set()))
    monkeypatch.setattr(capacity_host, "check", lambda host, idle: held())
    monkeypatch.setattr(player_trial.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(accounts_vm_test, "trial", exercise)
    args = ["--rounds", "1", "--lock", str(lock)]
    assert accounts_vm_test.main(args) == 0
    assert events == ["locked", "owner", "released", "locked", "player", "released"]
    assert lock.read_text() == "sentinel"
    with lock.open() as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert accounts_vm_test.main(args) == 1
    lock.unlink()
    assert accounts_vm_test.main(args) == 1 and not lock.exists()


async def test_disposable_player_cleanup_refuses_preexisting_and_mismatched_units(tmp_path, monkeypatch):
    monkeypatch.setattr(player_trial, "RUNTIME", tmp_path)
    monkeypatch.setattr(standby, "RUNTIME", tmp_path)
    stack = SimpleNamespace(
        accounts=SimpleNamespace(user=lambda p: p in (ALICE, BOB)), capacity=None, config=None
    )
    units = player_trial.Units(stack, ["slipstream"])
    occupied = tmp_path / identity.unit(BOB, "slipstream")
    occupied.mkdir()
    write(occupied / "state.json", {"player": BOB})
    with pytest.raises(ValueError, match="in use"):
        units.standby(BOB, "slipstream")
    with pytest.raises(ValueError, match="Unexpected"):
        units.standby(ALICE, "range")
    vm = units.standby(ALICE, "slipstream")
    vm.directory.mkdir(mode=0o700)
    write(vm.directory / "state.json", {"player": BOB})
    run = AsyncMock()
    monkeypatch.setattr(player_trial.server, "run", run)
    assert units.running() == [vm.unit]
    with pytest.raises(RuntimeError, match="cleanup"):
        await units.cleanup()
    run.assert_not_awaited()
    write(vm.directory / "state.json", {"player": ALICE, "phase": "ready"})

    def stop(*_):
        (vm.directory / "state.json").unlink()
        vm.directory.rmdir()

    run.side_effect = stop
    await units.cleanup()
    run.assert_awaited_once_with("systemctl", "--user", "stop", vm.unit + ".service")
    assert occupied.exists() and not vm.directory.exists()
