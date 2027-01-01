"""Offline coverage of the invitation and VM ownership boundary."""

import os
from contextlib import AsyncExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from tools.launcher import (
    accounts_fixture,
    accounts_test,
    players,
    standby,
    vm_capacity,
    vm_capacity_accounts,
)
from tools.launcher.players import PlayerStandby

USER = "u0123456789ab"
OTHER = "u0123456789ac"


def test_temporary_player_is_bound_to_current_test_and_identity(tmp_path, monkeypatch):
    monkeypatch.setattr(standby, "RUNTIME", tmp_path)
    live = PlayerStandby(USER, "range", None)
    assert live.unit == f"virtax-player-{USER}-range"
    vm = PlayerStandby(USER, "range", None, owner_pid=os.getpid())
    assert vm.unit == f"virtax-range-test-player-{USER}"
    assert vm.directory != live.directory
    for name, game, pid in [
        (USER, "range", os.getpid() + 1),
        (USER, "other", os.getpid()),
        ("../unknown", "range", os.getpid()),
    ]:
        with pytest.raises(ValueError):
            PlayerStandby(name, game, None, owner_pid=pid)
    with pytest.raises(ValueError):
        standby.Standby(vm.unit, player=OTHER, owner_pid=os.getpid())
    with pytest.raises(ValueError):
        standby.Standby(vm.unit, player=USER)
    with pytest.raises(ValueError):
        standby.Standby(live.unit, player=USER, owner_pid=os.getpid())
    vm.directory.mkdir()
    (vm.directory / "state.json").write_text('{"player":"' + OTHER + '","phase":"ready"}')
    assert vm.state()["phase"] == "unavailable"
    assert live.state()["phase"] == "off"


async def test_invited_pages_get_distinct_owners_and_disposable_units(tmp_path, monkeypatch):
    monkeypatch.setattr(standby, "RUNTIME", tmp_path)
    monkeypatch.setattr(players, "RUNTIME", tmp_path)
    monkeypatch.setattr(players, "PLAY", tmp_path / "play")
    monkeypatch.setattr(vm_capacity.vm_demo, "RUNTIME", tmp_path)
    monkeypatch.setattr(vm_capacity.vm_demo, "PLAY", tmp_path / "play")
    browser = Mock()
    browser.new_page = AsyncMock(
        side_effect=lambda **_: Mock(locator=Mock(return_value=AsyncMock()), evaluate=AsyncMock())
    )
    monitor = SimpleNamespace(units=set())

    async def sign_in(page, site, code, alias):
        async with accounts_fixture.Browser(site) as client:
            status, _ = await client.sign_in(alias, invite=code)
            assert status in (302, 303)
            status, library = await client.library()
            assert status == 200 and list(library["standby"]) == ["range"]
            page.evaluate.return_value = (await (await client.refresh()).json())["player"]

    monkeypatch.setattr(accounts_test, "redeem", sign_in)
    monkeypatch.setattr(accounts_test, "library_ready", AsyncMock())
    async with AsyncExitStack() as stack:
        rooms = await vm_capacity_accounts.invited_rooms(stack, browser, "range", 4, monitor)
        assert len({vm.player for _, vm in rooms}) == len(monitor.units) == 4
        for page, vm in rooms:
            assert vm.player == page.evaluate.return_value
            assert vm.owner_pid == os.getpid() and vm.unit in monitor.units
            assert vm.capacity.settings.max_vms_per_player == 1
            assert vm.capacity.count() == []
            reservation = tmp_path / "virtax-range"
            reservation.mkdir()
            with pytest.raises(ValueError, match="host is playing"):
                async with vm.capacity.admit(vm.player):
                    pytest.fail("A host reservation must prevent a trial")
            reservation.rmdir()
            vm.directory.mkdir()
            assert vm.capacity.count() == [players.identity.unit(vm.player, vm.game)]
            with pytest.raises(ValueError, match="Your VM limit"):
                async with vm.capacity.admit(vm.player):
                    pytest.fail("Missing reservation while the service starts")
            vm.directory.rmdir()
            with pytest.raises(ValueError, match="requires capacity limits"):
                await vm.enable()
            assert vm.state()["phase"] == "off"
    assert not list(tmp_path.iterdir())


def test_invited_requires_game_hardware_trial():
    args = ["--hardware", "--out", "out", "--lock", "lock", "--invited"]
    assert vm_capacity.arguments(args).invited
    for bad in [["--invited"], [*args, "--compute-only"]]:
        with pytest.raises(SystemExit):
            vm_capacity.arguments(bad)


def test_service_requires_the_exact_trial_owner_game_and_player():
    from tools.launcher import identity

    unit = identity.trial_unit(USER, "range")
    env = {
        identity.ENV: USER,
        "VIRTAX_CAPACITY_TRIAL": "1",
        "VIRTAX_GAME_TEMPORARY_OWNER": str(os.getpid()),
    }
    assert identity.from_environment(unit, "range", env) == USER
    assert identity.owner(unit) is None
    for key, value in [
        (identity.ENV, OTHER),
        (identity.ENV, ""),
        ("VIRTAX_CAPACITY_TRIAL", ""),
        ("VIRTAX_GAME_TEMPORARY_OWNER", ""),
        ("VIRTAX_GAME_TEMPORARY_OWNER", "1"),
    ]:
        with pytest.raises(ValueError):
            identity.from_environment(unit, "range", {**env, key: value})
    with pytest.raises(ValueError):
        identity.from_environment(unit, "slipstream", env)
    with pytest.raises(ValueError):
        identity.from_environment(unit, "slipstream", {})
    with pytest.raises(ValueError):
        identity.from_environment(identity.unit(OTHER, "range"), "range", env)
    assert identity.from_environment(identity.unit(USER, "range"), "range", env) == USER


async def test_trial_never_launches_without_resource_limits(monkeypatch, tmp_path):
    from tools.launcher import identity

    monkeypatch.setattr(standby, "RUNTIME", tmp_path)
    child = AsyncMock(return_value=SimpleNamespace(wait=AsyncMock(return_value=1)))
    monkeypatch.setattr(standby.asyncio, "create_subprocess_exec", child)
    vm = standby.Standby(identity.trial_unit(USER, "range"), player=USER, owner_pid=os.getpid())
    with pytest.raises(ValueError, match="limits"):
        await vm.enable()
    child.assert_not_awaited()
    with pytest.raises(ValueError, match="prepare"):
        await vm.enable(capacity=True)
    args = child.await_args.args
    assert f"--setenv={identity.ENV}={USER}" in args
    assert "--property=RuntimeMaxSec=180" in args and "--property=MemoryMax=8G" in args
    assert "--setenv=VIRTAX_CAPACITY_TRIAL=1" in args


@pytest.mark.parametrize("player", [None, USER])
async def test_cleanup_matches_only_a_unit_of_this_process(tmp_path, monkeypatch, player):
    demo = vm_capacity.vm_demo
    monkeypatch.setattr(demo, "RUNTIME", tmp_path)
    expected = "virtax-range-test-" + ("ab01234567" if not player else f"player-{player}")
    vm = SimpleNamespace(
        game="range",
        owner_pid=os.getpid(),
        player=player,
        unit=expected,
        directory=tmp_path / expected,
    )
    show = AsyncMock(return_value=SimpleNamespace(communicate=AsyncMock(return_value=(b"inactive", b""))))
    monkeypatch.setattr(vm_capacity.asyncio, "create_subprocess_exec", show)
    for changes in (
        {"unit": f"virtax-player-{USER}-win-test-fake"},
        {"unit": f"virtax-range-test-player-{OTHER}"},
        {"unit": expected + "-extra"},
        {"owner_pid": os.getpid() + 1},
        {"game": "slipstream"},
        {"directory": tmp_path / "not-the-selected-unit"},
    ):
        data = vars(vm) | changes
        if "unit" in changes:
            data["directory"] = tmp_path / data["unit"]
        with pytest.raises(vm_capacity.host.Refused, match="cleanup target"):
            await vm_capacity.cleanup_one(SimpleNamespace(**data))
    show.assert_not_awaited()
    await vm_capacity.cleanup_one(vm)
    show.assert_awaited_once()
    assert show.await_args.args[:4] == ("systemctl", "--user", "show", expected + ".service")


@pytest.mark.parametrize("game", ["range", "slipstream"])
@pytest.mark.parametrize("disposable", [True, False])
async def test_invited_service_uses_the_prepared_start_without_a_personal_save(
    game, disposable, tmp_path, monkeypatch
):
    import asyncio
    from contextlib import nullcontext

    from tools.launcher import flight_save, identity, vm_service

    unit = (identity.trial_unit if disposable else identity.unit)(USER, game)
    directory = tmp_path / unit
    monkeypatch.setenv("RUNTIME_DIRECTORY", str(directory))
    monkeypatch.setenv(identity.ENV, USER)
    monkeypatch.setenv("VIRTAX_CAPACITY_TRIAL", "1")
    monkeypatch.setenv("VIRTAX_GAME_TEMPORARY_OWNER", str(os.getpid()))
    monkeypatch.setenv("VIRTAX_SHARED_SHADERS", "off")
    monkeypatch.setenv(flight_save.ENV, "a" * 64)
    monkeypatch.setattr(
        vm_service.sys, "argv", ["service", game, "once", "ticket", "av1", "60", "balanced"]
    )
    monkeypatch.setattr(vm_service.os, "umask", Mock())
    follow = Mock(return_value=nullcontext())
    monkeypatch.setattr(vm_service, "follow_process", follow)
    monkeypatch.setattr(asyncio.get_running_loop(), "add_signal_handler", Mock())

    async def check(room):
        assert room.player == USER and room.directory == directory
        assert room.machine.prepared_only is disposable
        if game == "range":
            assert room.machine.markers is disposable
        else:
            assert room.save_build == (None if disposable else "a" * 64)

    monkeypatch.setattr(vm_service.VMService, "run", check)
    await vm_service.main()
    if disposable:
        follow.assert_called_once()
        assert follow.call_args.args[0] == os.getpid()
    else:
        follow.assert_not_called()
