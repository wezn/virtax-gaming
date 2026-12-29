"""Local saves are opt-in, separate from worker leases and never browsable as files."""

import fcntl
import json

import pytest

from serve import library, storage, virtax
from serve.room import Refused


async def test_atomic_saves_and_deletion(studio, room, monkeypatch, tmp_path):
    monkeypatch.setattr(library, "LIBRARY", tmp_path)
    player = room.admit(room.invite, None)
    await studio.command(player.ticket, {"op": "dash", "power": 85})
    await studio.command(player.ticket, {"op": "report"})
    r = room.reports[player.reported]

    class Recorder:
        bundle = None

        def __init__(self):
            self.fault = True

        async def write_archive(self, point, path, **limits):
            path.write_bytes(b"payload")
            if self.fault and point is r.point:
                raise OSError("full")
            return library.digest(path)

        async def load_archive(self, path):
            assert path.read_bytes() == b"payload"
            return "newname"

    recorder = Recorder()
    with pytest.raises(OSError):
        await library.keep(recorder, room, r)
    assert not list(tmp_path.iterdir())
    recorder.fault = False
    size = await library.keep(recorder, room, r)
    assert size == 14
    r.kept = size
    await studio.command(studio.secret, {"op": "dismiss", "id": r.id})
    assert r.id not in room.reports and r.point.name not in studio.engine.points
    saved = library.Archive.read(r.id)
    assert saved.verify()
    with library.open_saved(r.id):
        with pytest.raises(storage.InUse):
            library.forget(r.id)
        with pytest.raises(storage.InUse):
            library.classify(r.id, "fixed", "New label")
    library.classify(r.id, "investigating", "Run with a bypass")
    current = library.Archive.read(r.id)
    assert current.verify()
    record = library.catalogue()["runs"][0]
    assert record["status"] == "investigating" and record["label"] == "Run with a bypass"
    assert all(field not in record for field in ("start", "run", "archives", "metadata_sha256"))
    with pytest.raises(Refused):
        library.manage("forget-save", {"id": r.id, "confirm": "stale"})
    for part in ("start.vxpt", "run.vxpt"):
        path = saved.path / part
        path.write_bytes(b"altered")
        with pytest.raises(ValueError, match="checksum"):
            current.verify()
        path.write_bytes(b"payload")
    manifest = saved.path / "run.json"
    manifest.write_text(json.dumps(current.meta | {"note": "changed"}))
    assert library.catalogue()["unreadable"] == [r.id]
    with pytest.raises(ValueError, match="checksum"):
        library.Archive.read(r.id)
    legacy = saved.meta | {"format": library.LEGACY}
    del legacy["archives"], legacy["metadata_sha256"]
    manifest.write_text(json.dumps(legacy))
    assert library.Archive.read(r.id).verify() is False
    manifest.write_text(json.dumps(current.meta))
    assert saved.bundle() is None
    assert (await saved.point(recorder, "run")).first == r.point.first
    assert (await saved.point(recorder, "start")).commands == room.point.commands
    assert (await saved.point(recorder, "run")).commands == r.point.commands
    with pytest.raises(ValueError):
        await library.keep(recorder, room, r)
    additional = saved.path / "unrelated"
    additional.touch()
    with pytest.raises(ValueError):
        library.forget(r.id)
    assert additional.exists()
    additional.unlink()
    library.forget(r.id)
    assert not list(tmp_path.iterdir())


async def test_storage_budget_preserves_live_run(studio, room, monkeypatch, tmp_path):
    monkeypatch.setattr(library, "LIBRARY", tmp_path)
    p = room.admit(room.invite, None)
    await studio.command(p.ticket, {"op": "dash", "power": 75})
    await studio.command(p.ticket, {"op": "report"})
    report = room.reports[p.reported]
    monkeypatch.setattr(library, "usage", lambda: {"available": 0})
    with pytest.raises(library.StorageFull):
        await library.keep(studio.engine, room, report)
    assert not list(tmp_path.iterdir())
    assert report.point.name in studio.engine.points
    with storage.locked_dir(tmp_path), pytest.raises(storage.InUse):
        await library.keep(studio.engine, room, report)


def test_configured_storage_requires_private_directories(tmp_path, monkeypatch):
    owned = tmp_path / "app"
    owned.mkdir(mode=0o700)
    assert storage.directory(owned) == owned
    elsewhere = tmp_path / "redirect"
    elsewhere.symlink_to(owned)
    monkeypatch.setattr(library, "LIBRARY", elsewhere)
    with pytest.raises(ValueError):
        library.folder("a" * 10)
    with pytest.raises(ValueError):
        library.reap_incomplete()
    owned.chmod(0o755)
    with pytest.raises(ValueError, match="0700"):
        storage.directory(owned)
    assert owned.stat().st_mode & 0o777 == 0o755
    monkeypatch.setenv("PTM_LIBRARY_GIB", "0")
    with pytest.raises(ValueError):
        storage.gib_setting("PTM_LIBRARY_GIB", 64)


@pytest.mark.parametrize("key", ["", None, "../anything", "0" * 9, "a" * 11, "fffffffffg"])
def test_only_local_ids(key):
    with pytest.raises(ValueError):
        library.folder(key)


async def test_unrelated_workers_live_leases_and_malformed_resources_are_never_reaped(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(virtax, "OWNERS", tmp_path)
    v = virtax.Virtax(tmp_path)
    v.lock = (tmp_path / v.prefix).open("x+")
    with v.lock:
        fcntl.flock(v.lock, fcntl.LOCK_EX)
        v.reserve("s")
        v.reserve("p")
        await virtax.Virtax.reap(tmp_path)
        # Replace a temp file with incomplete contents, simulating an interrupted write.
        (tmp_path / (v.prefix + ".tmp")).write_text("{")
        spec = tmp_path / (v.prefix + ".json")
        assert json.loads(spec.read_bytes())["points"] == sorted(v.points)
        v.machines.add("other")
        v.save()
    await virtax.Virtax.reap(tmp_path / "other-worker")
    with pytest.raises(RuntimeError, match="Unexpected resource"):
        await virtax.Virtax.reap(tmp_path)


async def test_stale_worker_lease_is_reaped_by_verified_identity(monkeypatch, tmp_path):
    monkeypatch.setattr(virtax, "OWNERS", tmp_path)
    v = virtax.Virtax(tmp_path)
    v.net_serial = "expected"
    with (tmp_path / v.prefix).open("x+") as v.lock:
        v.reserve("s")
        v.reserve("p")
        v.save()

    class Client:
        async def close(self):
            pass

    async def connect(self):
        self.client = Client()

    changes = []
    serial = "replacement"

    async def api(self, path="inventory", data=None, **kwargs):
        if path == "inventory":
            return {
                "networks": [{"name": v.prefix, "serial": serial}],
                "points": [],
                "machines": [],
                "disks": [],
            }
        changes.append(path)
        assert kwargs["delete"] is True
        return {}

    monkeypatch.setattr(virtax.Virtax, "connect", connect)
    monkeypatch.setattr(virtax.Virtax, "api", api)
    with pytest.raises(RuntimeError, match="ownership"):
        await virtax.Virtax.reap(tmp_path)
    assert not changes
    serial = "expected"
    await virtax.Virtax.reap(tmp_path)
    assert changes == ["networks/" + v.prefix]
    assert not list(tmp_path.iterdir())


def test_cleanup_only_discards_unlocked_interrupted_saves(tmp_path, monkeypatch):
    import os

    monkeypatch.setattr(library, "LIBRARY", tmp_path)
    staging = tmp_path / ".writing-12345678"
    staging.mkdir()
    file = staging / "run.vxpt"
    file.write_bytes(b"temp")
    fd = os.open(staging, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        library.reap_incomplete()
        assert file.exists()
    finally:
        os.close(fd)
    note = staging / "my-notes.txt"
    note.touch()
    library.reap_incomplete()
    assert file.exists() and note.exists()
    note.unlink()
    library.reap_incomplete()
    assert not staging.exists()


def test_link_key_lifetime_and_crash_cleanup(tmp_path):
    import contextlib

    from serve.__main__ import publish_key, reap_keys
    from tools.walkthrough import port_pair

    p, q = port_pair()
    live = tmp_path / f"studio-{p}.key"
    old = tmp_path / f"studio-{q}.key"
    old.write_text("old")
    with contextlib.ExitStack() as final:
        replace = publish_key(final, live, "sensitive")
        reap_keys(tmp_path)
        assert live.read_text() == "sensitive" and not old.exists()
        assert live.stat().st_mode & 0o077 == 0
        ino = live.stat().st_ino
        replace("new key")
        reap_keys(tmp_path)
        assert live.read_text() == "new key" and live.stat().st_ino != ino
        assert live.stat().st_mode & 0o077 == 0
    assert not live.exists()
