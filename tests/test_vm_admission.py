"""Admission is local to the private VM services, independent of room tickets."""

import asyncio
import subprocess
import sys
import tempfile
from contextlib import ExitStack, asynccontextmanager
from itertools import product
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_standby import TICKET, Machine, wait_until

from tools.launcher import admission, standby, vm_service
from tools.launcher.admission import Limits, reserve


@pytest.mark.parametrize(
    "total, kept", [("0", "0"), ("-1", "0"), ("2", "3"), ("1", "-1"), ("huge", "1"), ("65", "1")]
)
def test_reject_invalid_budgets(total, kept, monkeypatch):
    monkeypatch.setenv(admission.TOTAL, total)
    monkeypatch.setenv(admission.KEPT, kept)
    with pytest.raises(ValueError, match="VM limit"):
        admission.configured()


def test_opt_in_and_no_files_without_limits(tmp_path, monkeypatch):
    monkeypatch.delenv(admission.TOTAL, raising=False)
    monkeypatch.delenv(admission.KEPT, raising=False)
    assert admission.configured() is None
    with reserve(tmp_path, None, keep=True) as slot:
        assert slot and not list(tmp_path.iterdir())
    monkeypatch.setenv(admission.KEPT, "1")
    with pytest.raises(ValueError):
        admission.configured()
    monkeypatch.setenv(admission.TOTAL, "3")
    assert admission.configured() == Limits(3, 1)
    monkeypatch.delenv(admission.KEPT)
    assert admission.configured() == Limits(3, 3)


def test_kept_games_leave_space_for_play_and_one_off_can_borrow_it(tmp_path):
    budget = Limits(2, 1)
    with reserve(tmp_path, budget, keep=False) as player:
        assert player
        with reserve(tmp_path, budget, keep=True) as first:
            assert first
            with reserve(tmp_path, budget, keep=False) as full:
                assert not full
        with reserve(tmp_path, budget, keep=False) as borrowed:
            assert borrowed
    with reserve(tmp_path, budget, keep=True) as first:
        assert first
        with reserve(tmp_path, budget, keep=True) as spare:
            assert not spare
        with reserve(tmp_path, budget, keep=False) as player:
            assert player
    with reserve(tmp_path, Limits(1, 0), keep=True) as disabled:
        assert not disabled
    assert all(p.stat().st_size == 0 and p.stat().st_mode & 0o777 == 0o600 for p in tmp_path.iterdir())


def test_same_slot_cannot_be_reused_until_service_exits_even_on_crash(tmp_path):
    program = """
import os, sys
from pathlib import Path
from tools.launcher.admission import reserve, Limits
with reserve(Path(sys.argv[1]), Limits(1, 1), keep=True) as allowed:
    print(allowed, flush=True)
    sys.stdin.read(1)
    os._exit(2)
"""
    with subprocess.Popen(
        [sys.executable, "-c", program, str(tmp_path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as child:
        try:
            assert child.stdout.readline() == b"True\n"
            with reserve(tmp_path, Limits(1, 1), keep=False) as other:
                assert not other
        finally:
            child.stdin.close()
            assert child.wait(timeout=3) == 2
    with reserve(tmp_path, Limits(1, 1), keep=False) as replacement:
        assert replacement


def test_never_follow_a_link_in_the_slot_directory(tmp_path):
    sensitive = tmp_path / "other"
    sensitive.write_bytes(b"untouched")
    (tmp_path / "virtax-game-slot-0.lock").symlink_to(sensitive)
    with pytest.raises(OSError), reserve(tmp_path, Limits(1, 1), keep=False):
        pytest.fail("Followed a symlink")
    assert sensitive.read_bytes() == b"untouched"


@asynccontextmanager
async def unit(runtime, name, *, keep, expected="ready", machine=None):
    client = standby.Standby()
    client.directory = runtime / name
    client.directory.mkdir()
    client.socket = client.directory / "game.sock"
    guest = machine or Machine()
    service = vm_service.VMService(client.directory, TICKET, guest, keep=keep, limits=Limits(2, 1))
    runner = asyncio.create_task(service.run())
    try:
        await wait_until(lambda: service.phase == expected or runner.done())
        if runner.done():
            await runner
        assert service.phase == expected
        yield client, service, guest
    finally:
        service.stop()
        await asyncio.wait_for(runner, timeout=3)
        assert client.state()["phase"] == "off"


async def test_deny_before_start_and_protect_paused_progress_and_reset():
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        async with unit(root, "kept", keep=True) as (kept, _, _):
            await kept.claim(TICKET, 60)
            session = kept.state()["session"]
            async with unit(root, "other", keep=True, expected="failed") as (other, _, denied):
                assert other.state()["full"] and not denied.calls
                denied.prime.assert_not_awaited()
            async with unit(root, "game", keep=False):
                async with unit(root, "third", keep=False, expected="failed"):
                    assert kept.state()["session"] == session and kept.state()["phase"] == "paused"
                await kept.end(session["sid"])
                await wait_until(lambda: kept.state()["phase"] == "ready")
                async with unit(root, "during", keep=False, expected="failed"):
                    assert kept.state()["phase"] == "ready"
            async with unit(root, "later", keep=False):
                assert kept.state()["phase"] == "ready"


async def test_teardown_keeps_the_slot_until_worker_cleanup_completes():
    closing, release = asyncio.Event(), asyncio.Event()

    async def finish():
        closing.set()
        await release.wait()

    guest = Machine()
    guest.close = finish
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        async with unit(root, "old", keep=True, machine=guest) as (_, room, _):
            room.stop()
            try:
                await asyncio.wait_for(closing.wait(), timeout=1)
                with reserve(root, Limits(2, 1), keep=True) as occupied:
                    assert not occupied
            finally:
                release.set()
        with reserve(root, Limits(2, 1), keep=True) as available:
            assert available


@pytest.mark.parametrize("keep", [True, False])
async def test_only_the_launcher_sets_limits_and_reports_full_to_the_owner(tmp_path, monkeypatch, keep):
    monkeypatch.setenv(admission.TOTAL, "2")
    monkeypatch.setenv(admission.KEPT, "1")
    monkeypatch.setattr(standby.secrets, "token_hex", lambda _: TICKET)
    process = AsyncMock(return_value=SimpleNamespace(wait=AsyncMock(return_value=0)))
    monkeypatch.setattr(standby.asyncio, "create_subprocess_exec", process)
    vm = standby.Standby()
    states = iter([{"phase": "off"}, {"ticket": TICKET, "phase": "failed", "full": True}])
    vm.state = lambda: next(states)
    with pytest.raises(ValueError, match="full"):
        await vm.enable(keep=keep)
    args = process.await_args.args
    assert "--setenv=VIRTAX_GAME_VM_LIMIT=2" in args
    assert "--setenv=VIRTAX_GAME_KEEP_LIMIT=1" in args


async def test_denied_slot_still_belongs_to_the_requesting_player():
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        who = "u" + "a" * 12
        other = "u" + "b" * 12
        viewer = standby.Standby(f"virtax-player-{who}-range", player=who)
        stranger = standby.Standby(f"virtax-player-{other}-range", player=other)
        directory = root / viewer.unit
        directory.mkdir()
        viewer.directory = stranger.directory = directory
        guest = Machine()
        room = vm_service.VMService(directory, TICKET, guest, player=who, limits=Limits(1, 1))
        with reserve(root, Limits(1, 1), keep=False) as owner:
            assert owner
            task = asyncio.create_task(room.run())
            try:
                await wait_until(lambda: room.phase == "failed")
                assert viewer.state()["player"] == who and viewer.state()["full"]
                assert stranger.state() == {"phase": "unavailable", "ticket": "", "session": None}
                assert not guest.calls
            finally:
                room.stop()
                await asyncio.wait_for(task, timeout=3)


async def test_cross_process_limit_does_not_raise_the_player_servers_limit(monkeypatch):
    from tools.launcher.players import Capacity, PlayerStandby

    monkeypatch.setenv(admission.TOTAL, "3")
    launch = AsyncMock()
    monkeypatch.setattr(standby.Standby, "enable", launch)
    capacity = Capacity(SimpleNamespace(max_vms=1, yield_to_owner=False), count=lambda: ["running"])
    with pytest.raises(ValueError, match="in use"):
        await PlayerStandby("u" + "a" * 12, "range", capacity).enable()
    launch.assert_not_awaited()


@pytest.mark.parametrize("exiting", [0, 1])
def test_a_kept_game_can_use_either_newly_free_slot(tmp_path, exiting):
    budget = Limits(2, 1)
    with ExitStack() as a, ExitStack() as b:
        players = (a, b)
        for player in players:
            assert player.enter_context(reserve(tmp_path, budget, keep=False))
        players[exiting].close()
        with reserve(tmp_path, budget, keep=True) as offered:
            assert offered
            with reserve(tmp_path, budget, keep=False) as full:
                assert not full
            players[1 - exiting].close()
            with reserve(tmp_path, budget, keep=True) as kept_full:
                assert not kept_full
            with reserve(tmp_path, budget, keep=False) as available:
                assert available


def test_every_departure_order_respects_resident_and_kept_counts(tmp_path):
    # Fill three places in all eligible orders. Any subset can leave first.
    for kept in range(4):
        budget = Limits(3, kept)
        for kinds in product((False, True), repeat=3):
            if sum(kinds) > kept:
                continue
            for staying in product((False, True), repeat=3):
                with ExitStack() as cleanup:
                    holders = [cleanup.enter_context(ExitStack()) for _ in kinds]
                    for player, keep in zip(holders, kinds, strict=True):
                        assert player.enter_context(reserve(tmp_path, budget, keep=keep))
                    for player, stay in zip(holders, staying, strict=True):
                        if not stay:
                            player.close()
                    active_kept = sum(a and b for a, b in zip(kinds, staying, strict=True))
                    for keep in (True, False):
                        expected = sum(staying) < budget.total and (not keep or active_kept < kept)
                        with reserve(tmp_path, budget, keep=keep) as available:
                            assert available == expected


def test_failed_reservation_releases_the_keep_permit(tmp_path):
    budget = Limits(1, 1)
    with reserve(tmp_path, budget, keep=False) as occupied:
        assert occupied
        with reserve(tmp_path, budget, keep=True) as full:
            assert not full
    with reserve(tmp_path, budget, keep=True) as next_game:
        assert next_game
