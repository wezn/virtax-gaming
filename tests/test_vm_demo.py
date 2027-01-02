"""Disposable VM library lifecycle without a display, GPU, user account or game."""

import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import ClientSession

from tools.launcher import standby, vm_demo


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    monkeypatch.setattr(vm_demo, "RUNTIME", tmp_path)
    monkeypatch.setattr(vm_demo, "PLAY", tmp_path / "virtax-play")
    monkeypatch.setattr(standby, "RUNTIME", tmp_path)
    return tmp_path


async def test_disposable_library_is_private_and_cannot_start_a_host_program(runtime):
    async with vm_demo.isolated(["range", "slipstream"], demo=True) as (port, url, units, directory):
        assert directory.parent == runtime
        assert not directory.stat().st_mode & 0o077
        assert all("-demo-" in vm.unit and vm.owner_pid == os.getpid() for vm in units.values())
        origin = f"http://127.0.0.1:{port}"
        async with ClientSession(origin) as client:
            assert (await client.get("/api/library")).status == 401
            headers = {"Authorization": "Bearer " + url.split("#")[1], "Origin": origin}
            state = await (await client.get("/api/library", headers=headers)).json()
            assert {app["id"] for app in state["apps"]} == {"range", "slipstream"}
            assert all(app["vmOnly"] for app in state["apps"]) and not state["session"]
            start = {"id": "range", "height": 1080, "fps": 60}
            assert (await client.post("/api/start", headers=headers, json=start)).status == 400
            assert (
                await client.post(
                    "/api/shelf", headers=headers, json={"favorite": "range", "enabled": True}
                )
            ).status == 200
            assert (directory / "shelf.json").is_file()
    assert not directory.exists()


@pytest.mark.parametrize("path", ["virtax-play/current.json", "virtax-range-demo-abc/state.json"])
def test_demo_leaves_an_existing_session_alone(runtime, path):
    live = runtime / path
    live.parent.mkdir()
    live.write_text("private")
    with pytest.raises(RuntimeError, match="current game"):
        vm_demo.check_idle()
    assert live.read_text() == "private"


async def test_failed_preload_closes_both_disposable_units(runtime, monkeypatch):
    check = Mock(return_value=0)
    monkeypatch.setattr(vm_demo.vm_check, "run", check)
    monkeypatch.setattr(standby.Standby, "enable", AsyncMock(side_effect=[None, ValueError("failed")]))
    release = AsyncMock()
    monkeypatch.setattr(vm_demo, "release", release)
    args = SimpleNamespace(game=None, port=0, no_preload=False, check=False)
    with pytest.raises(ValueError, match="failed"):
        await vm_demo.run(args)
    check.assert_called_once_with(standby.GAMES, probe=False, check_library=False)
    assert {call.args[0].game for call in release.await_args_list} == {"range", "slipstream"}
    assert not list(runtime.iterdir())


@pytest.mark.parametrize(
    "name",
    [
        "virtax-range",
        "virtax-slipstream",
        "virtax-win-abcd",
        "virtax-vm-abcd",
        "virtax-player-uaaaaaaaaaaaa-range",
        "virtax-range-demo-abc",
        "virtax-slipstream-test-abc",
    ],
)
def test_idle_check_includes_units_before_first_state_and_during_cleanup(runtime, name):
    unit = runtime / name
    unit.mkdir()
    with pytest.raises(RuntimeError, match="current game"):
        vm_demo.check_idle()
    assert not list(unit.iterdir())
    unit.rmdir()
    vm_demo.check_idle()


def test_trial_detects_other_starting_services_before_their_first_state(runtime, monkeypatch):
    from tools.launcher import capacity_host as host

    own = "virtax-range-test-abc"
    (runtime / own).mkdir()
    (runtime / "virtax-range-test-unrelated.lock").touch()
    monitor = host.Monitor(runtime, {own})
    monkeypatch.setattr(monitor, "_read", lambda *_: {})
    assert monitor.sample() == {}
    foreign = runtime / "virtax-slipstream-demo-xyz"
    foreign.mkdir()
    with pytest.raises(host.Refused, match="different disposable"):
        monitor.sample()
    foreign.rmdir()
    (runtime / "virtax-player-uaaaaaaaaaaaa-range").mkdir()
    with pytest.raises(host.Refused, match="personal game"):
        monitor.sample()
