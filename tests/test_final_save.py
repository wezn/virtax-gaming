"""An expired protected room must never offer seats again while its last batch is pending."""

import asyncio
import json
import time
from types import SimpleNamespace

import pytest
from aiohttp import WSMsgType
from aiohttp.test_utils import TestClient, TestServer
from test_collection import finish, setting
from test_http import auth, client
from test_results import send
from test_room import reject

from serve import collection, library, recovery, results, storage
from serve.http import Gateway
from serve.preview import Preview
from serve.room import Studio


@pytest.fixture
async def protected(tmp_path, monkeypatch):
    monkeypatch.setattr(results, "FOLDER", storage.directory(tmp_path / "results"))
    monkeypatch.setattr(library, "LIBRARY", tmp_path / "library")
    async with Preview(fast=True) as engine:
        # Exercise the real journal on disk. The preview worker only needs
        # to adopt the GPU worker's checkpoint name format for this test.
        engine.prefix = "ptm-0123456789"
        engine.recovery_file = tmp_path / (engine.prefix + ".room")
        engine.home = tmp_path
        sequence = iter(range(100))

        async def capture(_):
            name = f"{engine.prefix}-p{next(sequence):06x}"
            engine.points.add(name)
            return name, {}

        monkeypatch.setattr(engine, "capture", capture)
        studio = Studio(engine, recovery_port=7850)
        await studio.boot()
        await studio.share("Try this position")
        yield studio


@pytest.mark.parametrize("automatic", [False, True])
async def test_no_seats_after_expiry_and_verified_retry_is_idempotent(protected, automatic):
    studio = protected
    room = studio.room
    if automatic:
        await studio.command(studio.secret, setting(room))
    p = await send(studio, 85, "Do not drop this")
    await studio.command(studio.secret, {"op": "take", "id": p.reported})
    await studio.command(studio.secret, {"op": "test", "id": p.reported})
    batch = results.capture(room, collection.selection(room))
    assert batch["reports"][0]["verification"] == "fixed"
    assert not recovery.Snapshot.read(studio.journal.path).final
    room.until = time.monotonic() - 1
    with storage.locked_dir(results.FOLDER), reject(409):
        await studio.command(studio.secret, finish(room))
    snap = recovery.Snapshot.read(studio.journal.path)
    assert snap.final and room.collection.final_recorded
    assert not room.players and not room.seats
    for secret in (p.ticket, room.invite, studio.secret, studio.wall_key):
        assert secret not in snap.path.read_text()
    # The process may stop even after committing the batch and before
    # clearing the journal. Recovery must resolve to the same content ID.
    key = results.save_verified(batch)
    await studio.source.close()
    studio.finish()
    new = Studio(studio.engine, recovery_port=7850)
    await new.boot(resume=snap)
    waiting = new.room
    assert waiting.collection.holding and waiting.recovered and waiting.collection.enabled is automatic
    assert not waiting.preparing and not waiting.active and not waiting.seats and not waiting.until
    assert not new.ops.startup_issue and new.ops.reason == "Expired room awaiting results storage"
    assert new.ops.stats()["unsaved_results"] == 1 and len(new.engine.machines) == 1
    assert not new.wall()[0]["room"]
    with reject(410):
        waiting.admit(room.invite, None)
    async with client(new, private=True) as studio_http, client(new) as public:
        assert (await public.get("/ready")).status == 503
        assert (await studio_http.get("/api/state", headers=auth(new.secret))).status == 200
        assert (await studio_http.get("/api/state", headers=auth(studio.secret))).status == 401
    with storage.locked_dir(results.FOLDER), reject(409):
        await new.maintain_room()
    assert recovery.Snapshot.read(studio.journal.path) == snap and new.room is waiting
    waiting.collection.retry_at = 0
    await new.maintain_room()
    assert not new.room and not new.journal.path.exists()
    assert results.read(key)["data"] == batch and len(results.catalogue()["sets"]) == 1
    assert new.engine.points == {new.begin.name} and not new.ops.reason


async def test_impossible_final_records_are_refused(protected):
    studio = protected
    room = studio.room
    p = await send(studio, 85, "This is private")
    with pytest.raises(ValueError):
        await studio.journal.write(room, room.reports.values(), final=True)
    room.until = time.monotonic() - 1
    with pytest.raises(ValueError):
        await studio.journal.write(room, [], final=True)
    await studio.journal.write(room, room.reports.values(), final=True)
    snap = recovery.Snapshot.read(studio.journal.path)
    assert snap.final and snap.meta["reports"][0]["id"] == p.reported
    for malformed in ([], [snap.meta["reports"][0] | {"verification": "unknown"}]):
        data = snap.meta | {"reports": malformed}
        data["metadata_sha256"] = library.fingerprint(data)
        snap.path.write_text(json.dumps(data))
        with pytest.raises(ValueError):
            recovery.Snapshot.read(snap.path)


async def test_journal_unwritable_still_allows_save_and_retry(protected, monkeypatch):
    studio = protected
    room = studio.room
    await studio.command(studio.secret, setting(room))
    await send(studio, 55, "Try again")
    room.until = time.monotonic() - 1

    async def unavailable(*args, **kwargs):
        raise OSError("Unavailable")

    with monkeypatch.context() as m:
        m.setattr(studio.journal, "write", unavailable)
        with storage.locked_dir(results.FOLDER), reject(409):
            await studio.maintain_room()
        assert room.collection.holding and not room.collection.final_recorded
        assert recovery.Snapshot.read(studio.journal.path).meta["reports"]
    with storage.locked_dir(results.FOLDER), reject(409):
        await studio.command(studio.secret, finish(room))
    assert room.collection.final_recorded and recovery.Snapshot.read(studio.journal.path).final
    await studio.command(studio.secret, finish(room))
    assert not studio.room and not studio.journal.path.exists()
    assert len(results.catalogue()["sets"]) == 1


async def test_shutdown_waits_for_inflight_feedback_in_manual_mode(protected, monkeypatch):
    studio = protected
    room = studio.room
    p = room.admit(room.invite, None)
    await studio.command(p.ticket, {"op": "dash", "power": 85})
    writing, resume, stop = asyncio.Event(), asyncio.Event(), asyncio.Event()
    write = studio.journal.write

    async def slow(*args):
        writing.set()
        await resume.wait()
        await write(*args)

    monkeypatch.setattr(studio.journal, "write", slow)
    gateway = Gateway(studio, origins=set(), stop=stop)
    async with TestClient(TestServer(gateway.app)) as web:
        gateway.origins.add(str(web.make_url("/")).rstrip("/"))
        pending = asyncio.create_task(studio.command(p.ticket, {"op": "report", "note": "Still writing"}))
        try:
            await asyncio.wait_for(writing.wait(), 3)
            for op in ("stop", "suspend"):
                reply = await web.post("/api/" + op, headers=auth(studio.secret))
                assert reply.status == 409
            assert not studio.ops.draining and not studio.discard_on_exit and not stop.is_set()
        finally:
            resume.set()
            await pending
        assert (await web.post("/api/suspend", headers=auth(studio.secret))).status == 200
        await asyncio.wait_for(stop.wait(), 2)
        studio.finish()
        snap = recovery.Snapshot.read(studio.journal.path)
        assert snap.meta["reports"][0]["note"] == "Still writing" and not snap.final


async def test_stop_and_suspend_guard_all_creator_and_saved_review_writes(protected):
    studio = protected
    stop = asyncio.Event()
    gate = Gateway(studio, origins=set(), stop=stop)
    async with TestClient(TestServer(gate.app)) as web:
        gate.origins.add(str(web.make_url("/")).rstrip("/"))
        for op in ("save-start", "switch-game", "save-check", "run-tests", "use-save", "private-review"):
            if op == "private-review":
                studio.saved_session = SimpleNamespace(busy="move")
            else:
                studio.busy = op
            for path in ("/api/stop", "/api/suspend"):
                reply = await web.post(path, headers=auth(studio.secret))
                assert reply.status == 409
            assert not studio.ops.draining and not studio.discard_on_exit and not stop.is_set()
            studio.busy = ""
            studio.saved_session = None
        assert (await web.post("/api/suspend", headers=auth(studio.secret))).status == 200
        await asyncio.wait_for(stop.wait(), 2)


async def test_request_still_reading_when_shutdown_starts_cannot_join_or_mutate(protected, monkeypatch):
    studio = protected
    room = studio.room
    p = room.admit(room.invite, None)
    waiting = asyncio.Event()
    resume = asyncio.Event()
    stop = asyncio.Event()
    gate = Gateway(studio, origins=set(), stop=stop)
    keys = []
    gate.publish_key = keys.append
    await studio.command(studio.secret, {"op": "lobby", "action": "open"})
    reads = 0

    async def slow(req):
        nonlocal reads
        reads += 1
        if reads == 4:
            waiting.set()
        await resume.wait()
        if req.path == "/api/rekey":
            return {"scope": "all"}
        return {"op": "dash", "power": 85}

    monkeypatch.setattr("serve.http.payload", slow)
    async with TestClient(TestServer(gate.app)) as web:
        gate.origins.add(str(web.make_url("/")).rstrip("/"))
        wall = await web.ws_connect("/api/wall")
        requests = [
            asyncio.create_task(web.post("/api/join", headers=auth(room.invite))),
            asyncio.create_task(web.post("/api/action", headers=auth(p.ticket))),
            asyncio.create_task(web.post("/api/rekey", headers=auth(studio.secret))),
            asyncio.create_task(web.post("/api/lobby/enter", headers=auth(studio.lobby.token))),
        ]
        try:
            await asyncio.wait_for(waiting.wait(), 3)
            assert (await web.post("/api/stop", headers=auth(studio.secret))).status == 200
        finally:
            resume.set()
            replies = await asyncio.gather(*requests)
        assert all(reply.status == 503 for reply in replies)
        assert room.count == 1 and not p.attempts and not keys
        await wall.send_str(studio.wall_key)
        assert (await wall.receive(timeout=3)).type == WSMsgType.CLOSE
        assert not studio.ops.stream_views
