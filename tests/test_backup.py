"""Run library disaster recovery, with tiny stand-ins for the multi-GiB VM streams."""

import json
import os
import shutil
from types import SimpleNamespace

import pytest
from test_results import save_request, send

from serve import backup, library, results, storage


@pytest.fixture
def switch(monkeypatch):
    def state(path):
        monkeypatch.setattr(backup, "LOCAL", path)
        monkeypatch.setattr(library, "LIBRARY", path / "library")
        monkeypatch.setattr(results, "FOLDER", path / "results")
        return path

    return state


@pytest.fixture
async def original(tmp_path, switch, studio, room):
    src = storage.directory(switch(tmp_path / "source"))
    (src / "credentials").write_bytes(b"private")
    (src / "workers").mkdir()
    (src / "workers" / "ptm-session").write_bytes(b"lease")
    p = await send(studio, 85, "Preserve the note")
    saved = room.reports[p.reported]

    async def write(point, path, **_):
        path.write_bytes(point.first.sha.encode())
        return library.digest(path)

    engine = SimpleNamespace(bundle=None, write_archive=write)
    await library.keep(engine, room, saved)
    key = results.save(results.capture(room, save_request(room)))
    return src, saved.id, key, tmp_path / "snapshot"


def test_copy_verify_and_idempotent_restore(original, switch, tmp_path):
    src, run, key, dest = original
    (src / "library" / ".writing-deadbeef").mkdir()
    (src / "results" / ".tmp-12345678").write_bytes(b"interrupted")
    report = backup.create(dest)
    assert report["runs"] == report["result_sets"] == 1 and not report["legacy_runs"]
    assert set(p.name for p in dest.iterdir()) == {"library", "results", "backup.json"}
    assert set(p.name for p in (dest / "library").iterdir()) == {run}
    assert set(p.name for p in (dest / "results").iterdir()) == {key + ".json"}
    assert report["bytes"] == sum(p.stat().st_size for p in dest.glob("*/**/*") if p.is_file())
    assert all(not p.stat().st_mode & 0o077 for p in dest.rglob("*"))
    assert backup.summary(backup.verified(dest)) == report
    with pytest.raises(ValueError, match="unused"):
        backup.create(dest)
    assert backup.restore(dest)["new_bytes"] == 0
    other = switch(tmp_path / "new")
    plan = backup.restore(dest, dry_run=True)
    assert plan["new_runs"] == plan["new_result_sets"] == 1 and not other.exists()
    assert backup.restore(dest) == plan | {"dry_run": False}
    assert backup.restore(dest)["new_bytes"] == 0
    assert not (other / "workers").exists() and not (other / "credentials").exists()
    assert library.Archive.read(run).verify()
    assert results.read(key)["data"]["reports"][0]["note"] == "Preserve the note"
    library.classify(run, "fixed", "fixed since last save")
    results.forget(key, key)
    with pytest.raises(ValueError, match="differs"):
        backup.restore(dest)
    assert not results.path_for(key).exists()
    assert library.Archive.read(run).meta["status"] == "fixed"
    assert backup.summary(backup.verified(dest)) == report


def test_damage_is_detected_before_any_writes(original, switch, tmp_path):
    src, run, key, dest = original
    backup.create(dest)
    other = switch(tmp_path / "new")
    snapshot = dest / "library" / run
    for part in [
        snapshot / "start.vxpt",
        snapshot / "run.vxpt",
        snapshot / "run.json",
        dest / "results" / (key + ".json"),
        dest / "backup.json",
    ]:
        raw = part.read_bytes()
        part.write_bytes(b"X" + raw[1:])
        with pytest.raises(ValueError):
            backup.restore(dest)
        part.write_bytes(raw)
        part.unlink()
        part.symlink_to(src / "credentials")
        with pytest.raises(ValueError):
            backup.restore(dest)
        part.unlink()
        part.write_bytes(raw)
        part.chmod(0o600)
    os.link(snapshot / "run.vxpt", tmp_path / "linked")
    with pytest.raises(ValueError):
        backup.restore(dest)
    (tmp_path / "linked").unlink()
    (dest / "results" / "unrelated").touch()
    with pytest.raises(ValueError, match="Unexpected"):
        backup.restore(dest)
    (dest / "results" / "unrelated").unlink()
    (dest / "results" / (key + ".json")).unlink()
    with pytest.raises(ValueError, match="manifest"):
        backup.restore(dest)
    assert not other.exists()


def test_locks_storage_and_bad_sources(original, monkeypatch, switch, tmp_path):
    src, run, _, dest = original
    for path in (src / "library", src / "results", src / "library" / run):
        with storage.locked_dir(path), pytest.raises(storage.InUse):
            backup.create(dest)
    with pytest.raises(ValueError, match="separate"):
        backup.create(src / "backup")
    alias = tmp_path / "symlink"
    alias.symlink_to(src / "library")
    with pytest.raises(ValueError):
        backup.create(alias / "indirect")
    junk = src / "library" / run / "unexpected"
    junk.touch()
    with pytest.raises(ValueError, match="Unexpected"):
        backup.create(dest)
    junk.unlink()
    with monkeypatch.context() as m:
        m.setattr(shutil, "disk_usage", lambda _: SimpleNamespace(free=0))
        with pytest.raises(library.StorageFull, match="RESERVE"):
            backup.create(dest)
    assert not dest.exists() and not list(tmp_path.glob(".ptm-backup-*"))
    backup.create(dest)
    other = switch(tmp_path / "new")
    with monkeypatch.context() as m:
        m.setattr(results, "MAX_SETS", 0)
        with pytest.raises(library.StorageFull, match="result set"):
            backup.restore(dest, dry_run=True)
    with monkeypatch.context() as m:
        m.setattr(backup, "gib_setting", lambda *_: 1)
        with pytest.raises(library.StorageFull, match="LIBRARY"):
            backup.restore(dest)
    assert not list((other / "library").iterdir()) and not list((other / "results").iterdir())
    with storage.locked_dir(other / "results"), pytest.raises(storage.InUse):
        backup.restore(dest)


def test_failed_restore_is_retryable(original, monkeypatch, switch, tmp_path):
    _, run, key, dest = original
    backup.create(dest)
    other = switch(tmp_path / "new")
    stamp = backup.stamp

    def broken_copy(path, target=None):
        if target and path.name == "start.vxpt":
            raise OSError("Interrupted")
        return stamp(path, target)

    with monkeypatch.context() as m:
        m.setattr(backup, "stamp", broken_copy)
        with pytest.raises(OSError, match="Interrupted"):
            backup.restore(dest)
    assert not list((other / "library").iterdir()) and not list((other / "results").iterdir())

    def interrupt(*_):
        raise OSError("Full")

    with monkeypatch.context() as m:
        m.setattr(backup, "atomic_bytes", interrupt)
        with pytest.raises(OSError, match="Full"):
            backup.restore(dest)
    assert library.Archive.read(run).verify() and not results.path_for(key).exists()
    report = backup.restore(dest)
    assert report["new_runs"] == 0 and report["new_result_sets"] == 1


def test_legacy_pair_has_an_explicit_limitation(original, switch, tmp_path):
    src, run, _, dest = original
    p = src / "library" / run / "run.json"
    old = json.loads(p.read_bytes()) | {"format": library.LEGACY}
    del old["archives"], old["metadata_sha256"]
    storage.atomic_json(p, old)
    assert backup.create(dest)["legacy_runs"] == 1
    switch(tmp_path / "new")
    assert backup.restore(dest)["legacy_runs"] == 1
    assert library.Archive.read(run).verify() is False
    (dest / "library" / run / "run.vxpt").write_bytes(b"a" * 64)
    with pytest.raises(ValueError, match="manifest"):
        backup.verified(dest)


def test_results_only_and_empty_backups(original, switch, tmp_path):
    _, run, key, dest = original
    library.forget(run)
    assert backup.create(dest)["runs"] == 0
    switch(tmp_path / "new")
    assert backup.restore(dest)["new_result_sets"] == 1
    results.forget(key, key)
    with pytest.raises(ValueError, match="No saved"):
        backup.create(tmp_path / "empty")
    assert not (tmp_path / "empty").exists()


def test_small_backups_skip_vm_storage_and_still_check_private_records(original, switch, tmp_path):
    src, run, key, dest = original
    with storage.locked_dir(src / "library"), storage.locked_dir(src / "library" / run):
        report = backup.create(dest, results_only=True)
    assert report["runs"] == 0 and report["result_sets"] == 1
    assert not list((dest / "library").iterdir())
    assert report["bytes"] == (dest / "results" / (key + ".json")).stat().st_size
    with storage.locked_dir(src / "results"), pytest.raises(storage.InUse):
        backup.create(tmp_path / "locked", results_only=True)
    results.forget(key, key)
    with pytest.raises(ValueError, match="No saved results"):
        backup.create(tmp_path / "empty", results_only=True)
    assert library.Archive.read(run).verify()
    other = switch(tmp_path / "fresh")
    plan = backup.restore(dest, dry_run=True, digest=report["metadata_sha256"])
    assert not other.exists() and plan["new_bytes"] == report["bytes"]
    assert backup.restore(dest) == plan | {"dry_run": False}
    assert results.read(key)["data"]["reports"][0]["note"] == "Preserve the note"
    assert not (other / "library").exists()


def test_exact_selection_verifies_all_sources_but_touches_only_chosen_stores(original, switch, tmp_path):
    _, run, key, dest = original
    library.classify(run, "fixed", "private label")
    report = backup.create(dest)
    digest = report["metadata_sha256"]
    items = backup.inventory(dest, backup.verified(dest, digest=digest))
    assert items["runs"][0]["id"] == run and items["runs"][0]["kind"] == "run"
    assert items["result_sets"][0]["id"] == key and items["result_sets"][0]["reports"] == 1
    assert not items["checks"]
    assert all(
        value not in json.dumps(items)
        for value in ("Preserve the note", "private label", "author", "prompt", "note")
    )
    fresh = switch(tmp_path / "fresh")
    for invalid in (
        {"run_ids": [run, key]},
        {"result_ids": [key[:8]]},
        {"check_ids": [key]},
        {"run_ids": ["../" + run]},
        {"result_ids": [key], "results_only": True},
        {"digest": "0" * 64},
    ):
        with pytest.raises(ValueError):
            backup.restore(dest, **invalid)
        assert not fresh.exists()
    plan = backup.restore(dest, result_ids=[key, key], dry_run=True)
    assert plan["selected_runs"] == plan["new_runs"] == plan["selected_checks"] == 0
    assert plan["selected_result_sets"] == plan["new_result_sets"] == 1
    assert plan["selected_bytes"] == plan["new_bytes"] < report["bytes"]
    assert not fresh.exists()
    assert backup.restore(dest, digest=digest, results_only=True) == plan | {"dry_run": False}
    assert not (fresh / "library").exists()
    with storage.locked_dir(fresh / "results"):
        restored = backup.restore(dest, run_ids=[run])
    assert restored["new_runs"] == 1 and restored["selected_result_sets"] == 0
    assert library.Archive.read(run).verify()
    library.classify(run, "open", "different label")
    with storage.locked_dir(fresh / "library"):
        assert backup.restore(dest, result_ids=[key])["new_bytes"] == 0
    assert library.Archive.read(run).meta["label"] == "different label"
    results.forget(key, key)
    (dest / "library" / run / "start.vxpt").write_bytes(b"damaged unselected archive")
    with pytest.raises(ValueError):
        backup.restore(dest, result_ids=[key])
    assert not results.path_for(key).exists()


def test_results_only_never_falls_back_to_restoring_games(original, switch, tmp_path):
    _, run, key, dest = original
    results.forget(key, key)
    assert backup.create(dest)["runs"] == 1
    fresh = switch(tmp_path / "fresh")
    with pytest.raises(ValueError, match="No saved results"):
        backup.restore(dest, results_only=True)
    assert not fresh.exists()
    assert backup.restore(dest, run_ids=[run])["new_runs"] == 1
    assert not (fresh / "results").exists()
