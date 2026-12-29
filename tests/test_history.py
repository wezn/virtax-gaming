"""Retain a test outcome on request, even after its input batch is removed."""

import asyncio
import copy
import json
import shutil
import threading
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import pytest
from test_checks import request, save
from test_http import auth, client
from test_room import reject

from serve import backup, checks, ci, history, library, results, storage


def use(path, monkeypatch):
    monkeypatch.setattr(backup, "LOCAL", path)
    monkeypatch.setattr(library, "LIBRARY", path / "library")
    monkeypatch.setattr(results, "FOLDER", path / "results")
    return path


@pytest.fixture(autouse=True)
def private(tmp_path, monkeypatch):
    storage.directory(use(tmp_path / "host", monkeypatch))


@pytest.fixture
async def run(kit):
    key = await save(kit, 2, 3)
    await kit.command(kit.secret, request(kit, key))
    return kit.check_run


async def test_opt_in_private_reports_survive_result_deletion(studio):
    key = await save(studio, 85, 55)
    await studio.command(studio.secret, request(studio, key))
    run = studio.check_run
    name = run["id"]
    path = "/api/history/" + name
    assert not (results.FOLDER / "checks").exists()
    async with client(studio, private=True) as local, client(studio) as public:
        creator = auth(studio.secret)
        body = {"op": "save-check", "id": name}
        with reject(409):
            await studio.command(studio.secret, body | {"id": "old"})
        for _ in range(2):
            response = await local.post("/api/action", headers=creator, json=body)
            assert (await response.json())["id"] == name
        assert history.read(name) == run
        assert json.loads((history.folder() / (name + ".json")).read_bytes())["format"] == history.FORMAT
        records = await (await local.get("/api/history", headers=creator)).json()
        assert records["runs"] == [history.summary(run)]
        assert "case_ids" not in records["runs"][0]
        detail = await (await local.get(path, headers=creator)).json()
        assert detail["linked"] and detail["retained"] and not detail["comparisons"]
        assert (await local.get(path + "?compare=" + name, headers=creator)).status == 409
        await studio.share("")
        player = studio.room.admit(studio.room.invite, None)
        for url in ("/api/history", path, path + "/junit"):
            assert (await public.get(url, headers=creator)).status == 404
            assert (await local.get(url, headers=auth(player.ticket))).status == 403
            assert (await local.get(url, headers=auth(studio.wall_key))).status == 401
        await studio.end()
        await studio.command(studio.secret, {"op": "forget-results", "id": key, "confirm": key})
        assert studio.check_run is None
        assert not (await (await local.get(path, headers=creator)).json())["linked"]
        xml = await local.get(path + "/junit", headers=creator)
        raw = await xml.read()
        assert raw == ci.junit_bytes(run) and ET.fromstring(raw).get("tests") == "2"
        assert xml.headers["Cache-Control"] == "no-store"
        stored = (history.folder() / (name + ".json")).read_bytes()
        for secret in (
            "Private prompt",
            "Private feedback",
            studio.secret,
            studio.source.name,
            player.ticket,
        ):
            assert secret.encode() not in raw + stored
        remove = {"op": "forget-check", "id": name}
        with reject(400):
            await studio.command(studio.secret, remove)
        await studio.command(studio.secret, remove | {"confirm": name})
        assert (await local.get(path, headers=creator)).status == 404
        assert not history.catalogue()["runs"]


async def test_compare_uses_fixture_identity_across_reordering_and_candidate_changes(kit, run, monkeypatch):
    name = history.save(run)
    old = checks.evaluate

    async def broken(*args):
        result, error = await old(*args)
        if result["observed"] == run["cases"][0]["result"]["observed"]:
            result["observed"]["score"] += 1
            result.update(passed=False, mismatches=["score"])
            return result, "Mismatch in score"
        return result, error

    monkeypatch.setattr(checks, "evaluate", broken)
    await kit.command(kit.secret, request(kit, run["result_id"]))
    other = copy.deepcopy(kit.check_run)
    assert other["failed"] == 1
    other["build"] = "b" * 64
    other["case_ids"].reverse()
    other["cases"].reverse()
    for i, item in enumerate(other["cases"], 1):
        item["name"] = f"replay-{i:02}.json"
    reference = history.save(other)
    report = history.detail(name, reference)
    assert report["before"] == ["failed", "passed"]
    assert history.comparison(name, reference)["tests"][0]["after"] == "passed"
    assert report["comparisons"] == [history.summary(other)]
    for field, changed in (
        ("strict_pixels", True),
        ("engine", "Virtax GPU"),
        ("recorded", "c" * 64),
        ("case_ids", ["a" * 64, "b" * 64]),
    ):
        assert not history.comparable(run, other | {field: changed})
    with reject(409):
        history.detail(name, name)


async def test_incomplete_or_damaged_reports_and_capped_storage(kit, run, monkeypatch):
    name = run["id"]
    for status in ("running", "stopped", "stopping"):
        with reject(409):
            history.save(run | {"status": status})
    for changed in (
        {"passed": 99},
        {"case_ids": [run["case_ids"][0]] * 2},
        {"note": "Unexpected field"},
        {"result_id": "../invalid"},
        {"total": 99},
        {"started": "2026-02-04"},
        {
            "cases": [
                {**item, "result": item["result"] | {"note": "Unexpected private field"}}
                for item in run["cases"]
            ]
        },
    ):
        with pytest.raises(ValueError):
            history.save(run | changed)
    body = {"op": "save-check", "id": name}
    with storage.locked_dir(results.FOLDER), reject(409):
        await kit.command(kit.secret, body)
    with monkeypatch.context() as m:
        m.setattr(shutil, "disk_usage", lambda _: SimpleNamespace(free=0))
        with reject(507):
            await kit.command(kit.secret, body)
    assert history.save(run) == name
    with monkeypatch.context() as m:
        m.setattr(history, "MAX_RUNS", 1)
        assert history.save(run) == name
        with pytest.raises(library.StorageFull):
            history.save(run | {"id": "b" * 16})
    with pytest.raises(ValueError, match="already in use"):
        history.save(run | {"elapsed_ms": run["elapsed_ms"] + 1})
    path = history.folder() / (name + ".json")
    path.chmod(0o644)
    with pytest.raises(ValueError):
        history.read(name)
    path.chmod(0o600)
    path.write_bytes(path.read_bytes().replace(b"Startrail", b"Starlight"))
    with pytest.raises(ValueError, match="checksum"):
        history.read(name)
    path.unlink()
    path.symlink_to(results.path_for(run["result_id"]))
    assert history.catalogue()["unreadable"] == [name]
    with pytest.raises(ValueError):
        history.save(run)
    assert results.read(run["result_id"])


async def test_saved_replay_errors_have_no_worker_details(kit, run, monkeypatch):
    async def error(*args):
        raise RuntimeError("sensitive worker info")

    monkeypatch.setattr(checks, "evaluate", error)
    await kit.command(kit.secret, request(kit, run["result_id"]))
    report = history.read(history.save(kit.check_run))
    assert report["errors"] == 2 and report["status"] == "error"
    assert "sensitive" not in json.dumps(report)


async def test_private_history_rechecks_access_after_read(kit, run, monkeypatch):
    name = history.save(run)
    started = asyncio.Event()
    finish = threading.Event()
    loop = asyncio.get_running_loop()
    old = history.read

    def slow(identifier):
        data = old(identifier)
        loop.call_soon_threadsafe(started.set)
        assert finish.wait(10)
        return data

    monkeypatch.setattr(history, "read", slow)
    async with client(kit, private=True) as local:
        pending = asyncio.create_task(local.get(f"/api/history/{name}/junit", headers=auth(kit.secret)))
        try:
            await asyncio.wait_for(started.wait(), 3)
            kit.secret = "new"
        finally:
            finish.set()
        assert (await pending).status == 401


async def test_selective_report_restore_requires_explicit_consent_for_notes(run, tmp_path, monkeypatch):
    name = history.save(run)
    target = tmp_path / "backup"
    report = backup.create(target, results_only=True)
    assert report["result_sets"] == report["checks"] == 1
    items = backup.inventory(target, backup.verified(target))
    assert items["checks"][0]["id"] == name
    assert items["checks"][0]["result_ids"] == [run["result_id"]]
    fresh = use(tmp_path / "restored", monkeypatch)
    plan = backup.restore(target, check_ids=[name], dry_run=True)
    assert plan["selected_checks"] == 1 and plan["selected_result_sets"] == 0 and not fresh.exists()
    assert backup.restore(target, check_ids=[name]) == plan | {"dry_run": False}
    assert not history.detail(name)["linked"] and not results.path_for(run["result_id"]).exists()
    added = backup.restore(target, check_ids=[name], result_ids=[run["result_id"]])
    assert added["new_result_sets"] == 1 and added["new_checks"] == 0
    assert history.detail(name)["linked"] and not (fresh / "library").exists()


@pytest.mark.parametrize("keep", [True, False])
async def test_history_backup_restore_conflicts_and_dry_run(run, tmp_path, monkeypatch, keep):
    name = history.save(run)
    if not keep:
        results.forget(run["result_id"], run["result_id"])
    target = tmp_path / "backup"
    report = backup.create(target)
    assert report["checks"] == 1 and report["result_sets"] == int(keep)
    restored = use(tmp_path / "restored", monkeypatch)
    dry = backup.restore(target, dry_run=True)
    assert dry["new_checks"] == 1 and dry["new_bytes"] == report["bytes"] and not restored.exists()
    with monkeypatch.context() as m:
        m.setattr(history, "MAX_RUNS", 0)
        with pytest.raises(library.StorageFull, match="test report"):
            backup.restore(target, dry_run=True)
    assert backup.restore(target) == dry | {"dry_run": False}
    assert history.read(name) == run and history.detail(name)["linked"] == keep
    assert backup.restore(target)["new_bytes"] == 0
    if keep:
        results.forget(run["result_id"], run["result_id"])
    history.forget(name, name)
    history.save(run | {"elapsed_ms": run["elapsed_ms"] + 1})
    with pytest.raises(ValueError, match="differ"):
        backup.restore(target)
    assert not results.path_for(run["result_id"]).exists()
    (target / "checks" / (name + ".json")).write_bytes(b"{}")
    with pytest.raises(ValueError):
        backup.verified(target)
