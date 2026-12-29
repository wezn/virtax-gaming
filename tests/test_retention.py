"""The private warning follows writer capacity without changing game admission."""

import asyncio
import json
import threading
from types import SimpleNamespace

import pytest
from test_results import save_request, send
from test_room import reject

from serve import history, library, lobby, results, retention, storage
from serve.storage import GIB


@pytest.fixture(autouse=True)
def state(monkeypatch, tmp_path):
    root = storage.directory(tmp_path / "state")
    monkeypatch.setattr(results, "FOLDER", root / "results")
    monkeypatch.setattr(library, "LIBRARY", root / "library")
    monkeypatch.setenv("PTM_RESERVE_GIB", "4")
    monkeypatch.setenv("PTM_LIBRARY_GIB", "64")
    return root


def test_checks_are_read_only_and_respect_different_filesystems(state, monkeypatch):
    available = {state: 20 * GIB}
    monkeypatch.setattr(retention.shutil, "disk_usage", lambda path: SimpleNamespace(free=available[path]))
    empty = retention.Capacity.measure(4 * GIB, True)
    assert not list(state.iterdir())
    assert empty.batches.slots == results.MAX_SETS and empty.checks.slots == history.MAX_RUNS
    assert empty.batches.space == empty.checks.space == empty.archives == 16 * GIB
    assert not (empty.batches.warning or empty.checks.warning or empty.archive_warning)
    available[history.folder()] = 4 * GIB + history.MAX_SIZE - 1
    available[results.FOLDER] = 4 * GIB + results.MAX_SIZE
    available[storage.directory(library.LIBRARY)] = 100 * GIB
    measured = retention.Capacity.measure(4 * GIB, True)
    assert "Insufficient" in measured.checks.warning and "Low disk" in measured.batches.warning
    assert measured.archives == 64 * GIB
    available[library.LIBRARY] = 5 * GIB
    available[results.FOLDER] = 3 * GIB
    measured = retention.Capacity.measure(4 * GIB, True)
    assert measured.archive_warning and measured.archives == GIB
    assert measured.batches.space == 0 and "Insufficient" in measured.batches.warning


def test_only_json_entries_use_slots_and_unrecognized_files_still_count(state):
    checks = history.folder()
    for folder, maximum, threshold in (
        (results.FOLDER, results.MAX_SETS, 8),
        (checks, history.MAX_RUNS, 4),
    ):
        for n in range(maximum - threshold - 1):
            (folder / f"{n:016x}.json").write_text("unreadable")
        (folder / ".tmp-partial").touch()
    before = retention.Capacity.measure(4 * GIB, False)
    assert not before.batches.warning and not before.checks.warning
    for folder in (results.FOLDER, checks):
        (folder / "not-an-id.json").touch()
    after = retention.Capacity.measure(4 * GIB, False)
    assert after.batches.slots == 8 and "8 more batches" in after.batches.warning
    assert after.checks.slots == 4 and "4 more reports" in after.checks.warning
    assert after.archives is None and not after.archive_warning


async def test_private_warning_tracks_writes_retries_and_admission(studio, room, monkeypatch):
    monkeypatch.setattr(results, "MAX_SETS", 1)
    await studio.ops.probe()
    assert "1 more batch" in studio.view(None)[0]["storage_warnings"]["results"]
    p = await send(studio, 85, "private storage note")
    save = save_request(room)
    key = (await studio.command(studio.secret, save))["id"]
    assert studio.ops.stats()["results_slots_free"] == 0
    assert studio.ops.stats()["results_capacity_low"]
    assert not studio.ops.reason and not studio.view(None)[0]["warning"]
    assert "full" in studio.view(None)[0]["storage_warnings"]["results"]
    assert (await studio.command(studio.secret, save))["id"] == key
    await studio.command(studio.secret, {"op": "lobby", "action": "open"})
    await studio.command(
        studio.secret,
        {
            "op": "lobby",
            "action": "list",
            "room": room.access.id,
            "lobby": studio.lobby.id,
            "invite": room.invite,
        },
    )
    for data in (studio.wall()[0], studio.view(p)[0], lobby.view(room)):
        assert "storage_warnings" not in data and "storage is full" not in json.dumps(data)
    assert not lobby.view(room)["room"]["paused"]
    await send(studio, 65, "still plays")
    with reject(507):
        await studio.command(studio.secret, save_request(room))
    assert len(room.reports) == 2
    metrics = studio.ops.prometheus().decode()
    assert "ptm_results_slots_free 0.0" in metrics and "ptm_results_capacity_low 1.0" in metrics
    for value in (key, "private storage note", room.invite, p.name):
        assert value not in metrics and value not in json.dumps(studio.ops.summary())
    await studio.command(studio.secret, {"op": "forget-results", "id": key, "confirm": key})
    assert studio.ops.stats()["results_slots_free"] == 1
    assert "1 more batch" in studio.ops.storage_warnings["results"]
    monkeypatch.setattr(results, "MAX_SETS", 256)
    await studio.ops.probe()
    assert not studio.ops.storage_warnings


async def test_probe_reports_unavailable_storage_without_exposing_paths_or_affecting_play(
    studio, state, tmp_path
):
    outside = storage.directory(tmp_path / "elsewhere")
    (outside / "private.json").touch()
    results.FOLDER.symlink_to(outside)
    await studio.ops.probe()
    assert not studio.ops.reason and studio.ops.reachable
    assert studio.ops.stats()["results_slots_free"] is None
    assert studio.ops.stats()["history_slots_free"] is None
    assert studio.ops.storage_warnings.keys() == {"results", "history"}
    assert "ptm_results_slots_free NaN" in studio.ops.prometheus().decode()
    assert str(state) not in json.dumps(studio.ops.summary())
    assert not (outside / "checks").exists()
    results.FOLDER.unlink()
    checks = history.folder()
    checks.chmod(0o755)
    await studio.ops.probe()
    assert studio.ops.storage_warnings.keys() == {"history"}
    assert studio.ops.stats()["results_slots_free"] == results.MAX_SETS
    checks.chmod(0o700)
    await studio.ops.probe()
    assert not studio.ops.storage_warnings


async def test_slow_probe_does_not_block_health_or_replace_a_newer_capacity(studio, monkeypatch):
    await studio.ops.probe()
    entered, resume = threading.Event(), threading.Event()
    original = retention.Capacity.measure

    def delayed(*args):
        value = original(*args)
        entered.set()
        assert resume.wait(5)
        return value

    monkeypatch.setattr(retention.Capacity, "measure", delayed)
    first = asyncio.create_task(studio.ops.refresh_capacity())
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        assert studio.ops.summary()["results_slots_free"] == results.MAX_SETS
        assert "ptm_results_slots_free 256.0" in studio.ops.prometheus().decode()
        (storage.directory(results.FOLDER) / "occupied.json").touch()
        second = asyncio.create_task(studio.ops.refresh_capacity())
        await asyncio.sleep(0)
        assert not second.done()
    finally:
        resume.set()
    await asyncio.gather(first, second)
    assert studio.ops.stats()["results_slots_free"] == results.MAX_SETS - 1
