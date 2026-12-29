"""Prepared starting positions are private single checkpoints, separate from live rooms."""

import asyncio
import json
import secrets

import pytest
from test_http import auth, client

from serve import backup, library, results, sources, storage
from serve.admission import Refused


def request(s, which="source", label="Friday's rehearsal"):
    option = next(x for x in s.view(None)[0]["start_options"] if x["which"] == which)
    return {"op": "save-start", "label": label, **option}


def recorder(s, monkeypatch, tmp_path):
    """Use native games. Stand in only for the disk transport of the worker archive."""
    engine = s.engine
    base = storage.directory(tmp_path / "state")
    monkeypatch.setattr(backup, "LOCAL", base)
    monkeypatch.setattr(library, "LIBRARY", base / "library")
    monkeypatch.setattr(results, "FOLDER", base / "results")
    monkeypatch.setattr(engine, "hardware", True)

    async def write(point, path, **_):
        path.write_bytes(point.first.sha.encode())
        return library.digest(path)

    async def load(path):
        return (await engine.capture(None))[0]

    restore = engine.restore

    async def restore_preview(point):
        # Simulate the archive transport, but this is a fresh Mesa process.
        # Only a real Virtax restore retains the guest PID and process nonce.
        with monkeypatch.context() as m:
            m.setattr(engine, "hardware", False)
            return await restore(point)

    monkeypatch.setattr(engine, "restore", restore_preview)
    monkeypatch.setattr(engine, "write_archive", write, raising=False)
    monkeypatch.setattr(engine, "load_archive", load, raising=False)


async def test_preview_has_no_gpu_starts(studio, room):
    assert not sources.start_options(studio)
    with pytest.raises(Refused):
        await studio.command(studio.secret, {"op": "save-start", "which": "shared"})


async def test_save_restore_undo_and_backup_before_anyone_joins(kit, tmp_path, monkeypatch):
    s = kit
    recorder(s, monkeypatch, tmp_path)
    await s.command(s.secret, {"op": "move", "button": 3})
    target = s.source.frame
    before = set(s.engine.points)
    entry = await s.command(s.secret, request(s))
    assert set(s.engine.points) == before
    key = entry["id"]
    saved = library.Archive.read(key)
    assert entry["bytes"] == 64 and saved.start_only
    assert saved.files == {f.name for f in saved.path.iterdir()} == {"run.json", "start.vxpt"}
    assert saved.verify() and saved.meta["start"]["sha"] == target.sha
    assert not {"author", "note", "when", "prompt", "run"} & saved.meta.keys()
    assert library.preview(key, "start") == target.jpeg
    with pytest.raises(ValueError):
        await saved.point(s.engine, "run")
    with pytest.raises(Refused, match="starting position"):
        await s.command(s.secret, {"op": "open-save", "id": key})
    assert not s.saved_session

    snapshot = tmp_path / "backup"
    assert backup.create(snapshot)["saved_starts"] == 1
    library.forget(key)
    assert backup.restore(snapshot, dry_run=True)["new_starts"] == 1
    assert not saved.path.exists()
    assert backup.restore(snapshot)["new_starts"] == 1
    assert backup.restore(snapshot)["new_starts"] == 0
    assert library.preview(key, "start") == target.jpeg
    library.classify(key, "open", "First detour")
    with pytest.raises(ValueError):
        library.classify(key, "fixed", "No report here")
    assert library.Archive.read(key).meta["label"] == "First detour"
    with pytest.raises(ValueError, match="differs"):
        backup.restore(snapshot)
    await s.command(s.secret, {"op": "move", "button": 2})
    later = s.source.frame
    choice = {
        "op": "use-save",
        "id": key,
        "which": "start",
        "source": later.sha,
        "version": s.source_version,
        "frame": target.sha,
    }
    with pytest.raises(Refused):
        await s.command(s.secret, choice | {"which": "run"})
    await s.command(s.secret, choice)
    assert s.source.frame == target and s.source.commands == [("move", 3)]
    assert s.wall()[1][0] == target and s.previous.first == later
    assert s.engine.points == before | {s.previous.name}
    library.forget(key)
    assert not saved.path.exists() and s.source.frame == target
    await s.command(
        s.secret,
        {
            "op": "undo-source",
            "source": target.sha,
            "version": s.source_version,
            "frame": later.sha,
        },
    )
    assert s.source.frame == later and s.engine.points == before


async def test_original_room_stays_live_and_only_owner_can_preview_and_save(
    studio, room, tmp_path, monkeypatch
):
    s = studio
    recorder(s, monkeypatch, tmp_path)
    player = room.admit(room.invite, None)
    before = set(s.engine.points)
    stale = request(s)
    await s.command(s.secret, {"op": "pulse"})
    assert s.source.frame != room.point.first
    with pytest.raises(Refused):
        await s.command(s.secret, stale)
    body = request(s, "shared")
    async with client(s, private=True) as local, client(s) as public:
        assert (await public.post("/api/action", json=body, headers=auth(player.ticket))).status == 400
        assert (await public.post("/api/action", json=body, headers=auth(s.secret))).status == 403
        headers = auth(s.secret) | {"Idempotency-Key": secrets.token_hex(16)}
        first, duplicate = await asyncio.gather(
            *(local.post("/api/action", json=body, headers=headers) for _ in range(2))
        )
        assert first.status == duplicate.status == 200
        key = (await first.json())["id"]
        assert (await duplicate.json())["id"] == key
        path = f"/api/library/{key}/start/preview"
        assert (await public.get(path, headers=auth(s.secret))).status == 404
        assert (await local.get(path, headers=auth(player.ticket))).status == 403
        assert (await local.get(path, headers=auth(s.wall_key))).status == 401
        assert (await local.get(path.replace("start", "run"), headers=auth(s.secret))).status == 404
        current = await local.get(path, headers=auth(s.secret))
        assert current.content_type == "image/jpeg" and current.headers["Cache-Control"] == "no-store"
        assert await current.read() == room.point.first.jpeg
        assert library.Archive.read(key).meta["start"]["sha"] != s.source.frame.sha
        assert len(library.catalogue()["runs"]) == 1
        for data in (s.wall()[0], s.view(player)[0]):
            assert body["label"] not in json.dumps(data)
            assert "start_options" not in data
        assert s.engine.points == before and room.active
        await s.command(player.ticket, {"op": "dash", "power": 80})
        assert room.seats[0].game.state["power"] == 80


async def test_failed_start_write_stale_choices_and_corruption_do_not_change_source(
    studio, monkeypatch, tmp_path
):
    s = studio
    recorder(s, monkeypatch, tmp_path)
    current = request(s)
    before = set(s.engine.points), s.source, s.source.frame
    for name, value in (
        ("tick", -1),
        ("frame", "old"),
        ("version", False),
        ("room", "old"),
        ("which", "shared"),
        ("label", " "),
        ("label", "x" * 65),
        ("label", "line\nbreak"),
    ):
        with pytest.raises(Refused):
            await s.command(s.secret, current | {name: value})

    async def full(point, path, **_):
        path.write_bytes(b"partial")
        raise library.StorageFull("Full")

    with monkeypatch.context() as m:
        m.setattr(s.engine, "write_archive", full)
        with pytest.raises(Refused) as error:
            await s.command(s.secret, current)
        assert error.value.status == 507
    assert not list(library.LIBRARY.iterdir())
    assert before == (set(s.engine.points), s.source, s.source.frame)
    key = (await s.command(s.secret, current))["id"]
    saved = library.Archive.read(key)
    (saved.path / "start.vxpt").write_bytes(b"0" * 64)
    with pytest.raises(ValueError, match="checksum"):
        backup.create(tmp_path / "broken")
    with pytest.raises(Refused):
        await s.command(
            s.secret,
            {
                "op": "use-save",
                "id": key,
                "version": s.source_version,
                "which": "start",
                "source": s.source.frame.sha,
                "frame": current["frame"],
            },
        )
    assert before == (set(s.engine.points), s.source, s.source.frame)
    (saved.path / "run.vxpt").write_bytes(b"unexpected")
    with pytest.raises(ValueError, match="additional"):
        library.forget(key)
    assert saved.path.exists()
