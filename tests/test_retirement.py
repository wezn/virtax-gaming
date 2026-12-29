"""An unavailable worker must never redirect cleanup to a live game or a new owner."""

import asyncio
import json
import threading
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest

from serve import recovery, retirement, virtax


@pytest.fixture
def owned(tmp_path, monkeypatch):
    monkeypatch.setattr(virtax, "OWNERS", tmp_path)
    v = virtax.Virtax(tmp_path)
    v.net_serial = "initial"
    vm = v.reserve("v")
    point = v.reserve("p")
    inv = {
        "networks": [{"name": v.prefix, "serial": "initial"}],
        "machines": [{"name": vm, "disk": vm, "network": v.prefix, "phase": "running"}],
        "disks": [{"name": vm, "machine": vm}],
        "points": [{"name": point, "network": v.prefix, "network_serial": "initial"}],
    }
    return v, vm, point, inv


@pytest.mark.parametrize(
    ("group", "field"),
    [
        ("networks", "serial"),
        ("machines", "network"),
        ("machines", "disk"),
        ("disks", "machine"),
        ("points", "network_serial"),
        ("points", "network"),
    ],
)
async def test_worker_identity_checked_on_every_delete(owned, group, field):
    v, vm, point, inv = owned
    inv[group][0][field] = "different"
    writes = []

    async def api(path="inventory", *args, **kwargs):
        if path != "inventory":
            writes.append(path)
        return inv

    v.api = api
    with pytest.raises(RuntimeError, match="ownership"):
        await v.remove(vm)
    with pytest.raises(RuntimeError, match="ownership"):
        await v.discard(point)
    assert not writes and vm in v.machines and point in v.points


async def test_lost_delete_response_checks_the_point_and_updates_lease(owned, tmp_path):
    v, _, point, inv = owned
    deleted = False

    async def api(path="inventory", **kwargs):
        if path == "inventory":
            return inv
        assert path == "points/" + point and kwargs["delete"]
        if deleted:
            inv["points"].clear()
        raise OSError("Lost response")

    v.api = api
    with pytest.raises(OSError, match="Lost"):
        await v.discard(point)
    assert point in v.points
    deleted = True
    await v.discard(point)
    assert point not in v.points
    assert not json.loads((tmp_path / (v.prefix + ".json")).read_bytes())["points"]


def test_reservations_cannot_collide_or_grow_when_cleanup_is_stalled(owned, monkeypatch):
    v, vm, _, _ = owned
    values = iter((vm[-6:], "abcdef", "fedcba"))
    monkeypatch.setattr(virtax.secrets, "token_hex", lambda _: next(values))
    assert v.reserve("v") != vm
    v.retired.pending.update(dict.fromkeys(range(retirement.LIMIT), False))
    with pytest.raises(RuntimeError, match="cleanup"):
        v.reserve("p")


async def test_old_game_failure_does_not_undo_retry_reset_or_verification(studio, room, monkeypatch):
    p = room.admit(room.invite, None)
    engine = studio.engine
    retired = engine.retired
    prior = room.seats[0].game
    source = studio.source
    await studio.command(p.ticket, {"op": "dash", "power": 85})

    async def unavailable(_):
        raise ConnectionError("Worker busy")

    with monkeypatch.context() as m:
        m.setattr(engine, "remove", unavailable)
        await studio.command(p.ticket, {"op": "retry"})
        assert room.seats[0].game is not prior and prior.dead
        await studio.command(studio.secret, {"op": "reset"})
        assert studio.source is not source and source.dead
        await studio.command(p.ticket, {"op": "dash", "power": 85})
        await studio.command(p.ticket, {"op": "report"})
        await studio.command(studio.secret, {"op": "take", "id": p.reported})
        await studio.command(studio.secret, {"op": "test", "id": p.reported})
        assert room.reports[p.reported].results["patched"]["passed"]
        assert len(retired.pending) == studio.ops.stats()["cleanup_pending"] == 4
        assert b"ptm_cleanup_pending 4.0" in studio.ops.prometheus()
        retired.retry_at = 0
        await retired.retry()
        assert retired.retry_at > time.monotonic() and len(retired.pending) == 4
    live = {studio.source.name, studio.inspection.name, *(s.game.name for s in room.seats)}
    assert not live.intersection(retired.pending)
    await retired.retry()
    assert len(retired.pending) == 4
    retired.retry_at = 0
    await retired.retry()
    assert live == set(engine.machines) and not retired.pending
    assert studio.ops.stats()["cleanup_pending"] == 0


async def test_one_broken_seat_does_not_block_the_rest_of_the_queue(studio, room, monkeypatch):
    a, b, _, waiting = [room.admit(room.invite, None) for _ in range(4)]
    await studio.command(a.ticket, {"op": "dash", "power": 70})
    a.until = b.until = time.monotonic() - 1

    async def unavailable(_):
        raise OSError("Unable to restore first game")

    monkeypatch.setattr(studio.engine, "restore", unavailable)
    with pytest.raises(OSError):
        await room.expire()
    assert room.seats[0].op == "offline"
    assert waiting.seat == 2 and room.seats[1].player is waiting
    assert a.ticket not in room.players and b.ticket not in room.players


async def test_dismiss_cannot_republish_a_missing_protected_point(studio, room, monkeypatch):
    durable = []

    class Journal:
        async def write(self, _, reports):
            durable[:] = [r.id for r in reports]

        def clear(self):
            durable.clear()

    studio.journal = Journal()
    p = room.admit(room.invite, None)
    await studio.command(p.ticket, {"op": "dash", "power": 85})
    await studio.command(p.ticket, {"op": "report"})
    assert durable == [p.reported]
    engine = studio.engine
    point = room.reports[p.reported].point.name
    original = engine.discard

    async def lost(name):
        await original(name)
        raise OSError("Reply lost")

    with monkeypatch.context() as m:
        m.setattr(engine, "discard", lost)
        await studio.command(studio.secret, {"op": "dismiss", "id": p.reported})
    assert not room.reports and not durable
    assert point not in engine.points and engine.retired.pending == {point: True}
    engine.retired.retry_at = 0
    await engine.retired.retry()
    assert not engine.retired.pending and room.point.name in engine.points


async def test_uncertain_durable_commit_is_kept_until_the_journal_is_cleared(studio, room):
    class Journal:
        async def write(self, _, reports):
            raise recovery.UncertainWrite("sync failed")

        def clear(self):
            assert room.unaccepted[0].name in studio.engine.points

    studio.journal = Journal()
    p = room.admit(room.invite, None)
    await studio.command(p.ticket, {"op": "dash", "power": 85})
    with pytest.raises(recovery.UncertainWrite):
        await studio.command(p.ticket, {"op": "report"})
    assert len(room.unaccepted) == 1 and not p.reported and not room.reports
    point = room.unaccepted[0].name
    await studio.end()
    assert point not in studio.engine.points


async def test_directory_sync_retry_and_cancellation_cannot_resurrect_a_journal(
    studio, room, tmp_path, monkeypatch
):
    prefix = "ptm-0123456789"
    await studio.command(studio.secret, {"op": "pulse"})
    source = SimpleNamespace(
        engine=SimpleNamespace(prefix=prefix, home=tmp_path),
        studio=SimpleNamespace(begin=replace(studio.begin, name=prefix + "-p000001"), games=None),
        prompt="test",
        count=1,
        runs=1,
        point=replace(await studio.source.capture(), name=prefix + "-p000002"),
    )
    path = tmp_path / (prefix + ".room")
    journal = recovery.Journal(path, 7850)
    write = recovery.atomic_json

    def fail_after_rename(file, data):
        write(file, data)
        raise OSError("sync failed")

    monkeypatch.setattr(recovery, "atomic_json", fail_after_rename)
    await journal.write(source, [])
    assert recovery.Snapshot.read(path).meta["runs"] == 1

    def fail_sync(_):
        raise OSError("Still unavailable")

    with monkeypatch.context() as m:
        m.setattr(recovery, "sync_dir", fail_sync)
        with pytest.raises(recovery.UncertainWrite):
            await journal.write(source, [])
    started, release = threading.Event(), threading.Event()

    def delayed(file, data):
        started.set()
        assert release.wait(5)
        write(file, data)

    monkeypatch.setattr(recovery, "atomic_json", delayed)
    task = asyncio.create_task(journal.write(source, []))
    assert await asyncio.to_thread(started.wait, 2)
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    journal.clear()
    assert not path.exists()
    # Remove only the extra preview capture made by this test.
    for name in studio.engine.points - {studio.begin.name, room.point.name}:
        await studio.engine.discard(name)
