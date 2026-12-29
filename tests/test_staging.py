"""Only the local operator can grant, replace or retire a trusted staged build."""

import asyncio
import json
import os
import shutil
import subprocess
import threading
from types import SimpleNamespace

import pytest
from test_games import BOARD, selection
from test_room import reject

from serve import games, staging
from serve.__main__ import claim_port
from serve.admission import new_key
from serve.bundle import Bundle
from serve.game import ROOT, build_id
from serve.library import StorageFull
from serve.storage import InUse


@pytest.fixture
def candidate(tmp_path):
    source = tmp_path / "local-dev"
    shutil.copytree(BOARD, source)
    manifest = source / "moment.json"
    manifest.write_text(manifest.read_text().replace("Startrail", "Night shift"))
    (source / "private.txt").write_text("This belongs on the development machine only.")
    return source


@pytest.fixture
def store(tmp_path):
    return staging.Store(tmp_path, 41985, games.Catalogue.load(None, []))


async def approve(studio, store, **changes):
    with store.prepare(**changes) as body:
        return (await studio.command(studio.secret, body))["build"]


async def test_live_approval_keeps_source_seats_and_credentials_unchanged(studio, store, candidate):
    studio.games, studio.build_store = store.load(), store
    initial = studio.source, studio.secret, studio.wall_key
    key = build_id(Bundle.read(candidate))
    await studio.share("")
    room = studio.room
    player = room.admit(room.invite, None)
    with store.prepare(source=candidate) as body:
        with reject(403):
            await studio.command(studio.secret, body | {"receipt": new_key()})
        with reject(403):
            await studio.command(studio.secret, body | {"path": str(candidate)})
        with reject(400):
            await studio.command(player.ticket, body)
        assert not store.keys()
        assert await studio.command(studio.secret, body) == {"build": key}
        with reject(403):
            await studio.command(studio.secret, body)
        for public in (studio.wall()[0], studio.view(player)[0]):
            assert all(
                value not in json.dumps(public)
                for value in (key, "Night shift", str(candidate), body["receipt"])
            )
    assert (studio.source, studio.secret, studio.wall_key) == initial
    assert studio.room is room and room.players[player.ticket] is player
    assert not store.pending.exists()
    assert await approve(studio, store, source=candidate) == key
    assert store.keys() == [key]
    frozen = store.root / key
    assert {f.name for f in frozen.iterdir()} == set(Bundle.read(candidate).files)
    assert all(not f.stat().st_mode & 0o077 for f in frozen.iterdir())
    assert (frozen / "game").stat().st_ino != (candidate / "game").stat().st_ino
    shutil.rmtree(candidate)
    await studio.command(player.ticket, {"op": "dash", "power": 70})
    await studio.command(studio.secret, {"op": "end"})
    info = studio.view(None)[0]
    assert info["games"][-1]["staged"] and str(store.root) not in json.dumps(info)
    await studio.command(studio.secret, selection(studio, key))
    assert studio.source.build == key and studio.bundle.title == "Night shift"
    with reject(409):
        await approve(studio, store, remove=key[:12])
    await studio.command(studio.secret, {"op": "move", "button": 3})
    await studio.command(studio.secret, selection(studio, initial[0].build))
    stale = selection(studio, key)
    await approve(studio, store, remove=key[:8])
    with reject(400):
        await studio.command(studio.secret, stale)
    assert not frozen.exists() and studio.games == store.configured


def test_restart_port_scope_and_protected_build(store, candidate, tmp_path):
    with store.prepare(source=candidate) as body:
        _, key = store.commit(body["receipt"], None)
    assert len(staging.Store(tmp_path, 41986, store.configured).load().builds) == 2
    loaded = store.load()
    meta = {"switched_from": loaded.default, "point": {"build": key}}
    assert loaded.initial(SimpleNamespace(meta=meta)) == Bundle.read(store.root / key)
    with store.prepare(remove=key) as body, reject(409):
        store.commit(body["receipt"], None, protected=key)
    preview = staging.Store(tmp_path, 41985, store.configured, suspended=key)
    with preview.prepare(remove=key) as body, reject(409):
        preview.commit(body["receipt"], loaded)
    assert store.load() == loaded
    with store.prepare(remove=key) as body:
        store.commit(body["receipt"], None)
    assert store.load() == store.configured
    with pytest.raises(ValueError, match="unavailable"):
        store.load().initial(SimpleNamespace(meta=meta))


def test_changed_copies_and_incomplete_builds_fail_closed(store, candidate, tmp_path, monkeypatch):
    key = build_id(Bundle.read(candidate))
    with store.prepare(source=candidate) as body:
        (store.pending / "candidate/board.frag").write_text("incomplete")
        with pytest.raises(ValueError, match="verification"):
            store.commit(body["receipt"], store.load())
    assert not store.pending.exists() and not store.keys()
    with store.prepare(source=candidate) as body:
        staging.reap(tmp_path)
        assert store.pending.exists()
        with pytest.raises(InUse), store.prepare(source=candidate):
            pass
        with monkeypatch.context() as m:
            m.setattr(staging, "MAX_GAMES", 2)
            with reject(409):
                store.commit(body["receipt"], store.load())
    with monkeypatch.context() as m:
        m.setattr(staging.shutil, "disk_usage", lambda _: SimpleNamespace(free=0))
        with pytest.raises(StorageFull), store.prepare(source=candidate):
            pass
    assert not store.pending.exists() and not store.keys()
    with store.prepare(source=candidate) as body:
        store.commit(body["receipt"], store.load())
    frozen = store.root / key
    (frozen / "board.frag").write_text("changed")
    with pytest.raises(ValueError, match="verification"):
        store.load()
    with store.prepare(remove=key) as body:
        store.commit(body["receipt"], None)
    store.pending.mkdir(mode=0o700)
    (store.pending / "abandoned").write_text("partial")
    staging.reap(tmp_path)
    assert not store.pending.exists() and not store.keys()
    (candidate / "board.frag").unlink()
    (candidate / "board.frag").symlink_to(BOARD / "board.frag")
    with pytest.raises(ValueError, match="regular file"), store.prepare(source=candidate):
        pass


@pytest.mark.parametrize("removing", (False, True))
async def test_disk_error_during_rename_reverts_publication(
    studio, store, candidate, monkeypatch, removing
):
    studio.games, studio.build_store = store.load(), store
    if removing:
        key = await approve(studio, store, source=candidate)
    before = studio.games
    change = {"remove": key} if removing else {"source": candidate}
    write = staging.sync_dir

    def fail_once(folder):
        if folder == store.root:
            monkeypatch.setattr(staging, "sync_dir", write)
            raise OSError("Cannot commit rename")
        write(folder)

    with store.prepare(**change) as body:
        monkeypatch.setattr(staging, "sync_dir", fail_once)
        with reject(503):
            await studio.command(studio.secret, body)
    assert studio.games == store.load() == before and not studio.busy


async def test_disconnected_cli_does_not_release_serialization_mid_commit(
    studio, store, candidate, monkeypatch
):
    studio.games, studio.build_store = store.load(), store
    entering, release = threading.Event(), threading.Event()
    commit = store.commit

    def slow(*args, **kwargs):
        entering.set()
        assert release.wait(5)
        return commit(*args, **kwargs)

    monkeypatch.setattr(store, "commit", slow)
    with store.prepare(source=candidate) as body:
        task = asyncio.create_task(studio.command(studio.secret, body))
        assert await asyncio.to_thread(entering.wait, 3)
        task.cancel()
        await asyncio.sleep(0)
        assert studio.busy == "apply-build"
        with reject(409):
            await studio.command(studio.secret, {"op": "share"})
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert not studio.busy and studio.games == store.load() and len(studio.games.staged) == 1


def test_offline_cli_obeys_the_studio_port_lock(tmp_path, monkeypatch, candidate):
    from serve import __main__ as main

    monkeypatch.setattr(main, "LOCAL", tmp_path)
    env = dict(os.environ, PTM_STATE_DIR=str(tmp_path))
    args = [ROOT / "ptm", "stage-game", "--offline", "--port", "41985", candidate]
    with claim_port(41985):
        result = subprocess.run(args, capture_output=True, text=True, env=env, timeout=20)
        assert result.returncode == 2 and "running or still closing" in result.stderr
    key = build_id(Bundle.read(candidate))
    assert key in subprocess.check_output(args, text=True, env=env, timeout=20)
    assert key in subprocess.check_output([ROOT / "ptm", "staged", "--port", "41985"], text=True, env=env)
    assert not subprocess.check_output([ROOT / "ptm", "staged", "--port", "41986"], text=True, env=env)
