"""A creator can retain notes across inbox turnover and expiry without retaining live game copies."""

import asyncio
import json
import time

import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_http import auth
from test_results import send
from test_room import reject

from serve import collection, results, storage
from serve.http import Gateway
from serve.room import MAX_REPORTS
from serve.storage import locked_dir


@pytest.fixture(autouse=True)
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(results, "FOLDER", tmp_path / "results")


def setting(room, enabled=True):
    return {
        "op": "auto-results",
        "room": room.access.id,
        "enabled": enabled,
        "revision": room.collection.revision,
    }


def finish(room):
    return {"op": "end", "save": True, "revision": room.collection.revision} | collection.selection(room)


async def fill(studio, room):
    for n in range(MAX_REPORTS):
        p = await send(studio, 65, f"Report {n}")
        await studio.command(p.ticket, {"op": "leave"})
    assert len(room.reports) == MAX_REPORTS


async def test_default_is_private_manual_and_setting_is_per_room(studio, room):
    enable = setting(room)
    guest = room.admit(room.invite, None)
    with reject(400):
        await studio.command(guest.ticket, enable)
    with reject(400):
        await studio.command(studio.secret, enable | {"enabled": 1})
    with reject(409):
        await studio.command(studio.secret, enable | {"revision": False})
    assert not room.collection.enabled
    await send(studio, 55, "First")
    await studio.command(studio.secret, enable)
    assert "collection" not in studio.view(guest)[0]["room"]
    assert "collection" not in studio.wall()[0]["room"]
    assert studio.ops.stats()["auto_results"]
    with reject(409):
        await studio.command(studio.secret, enable)
    last = finish(room)
    await studio.command(studio.secret, setting(room, False))
    with reject(409):
        await studio.command(studio.secret, last)
    await studio.command(studio.secret, {"op": "end"})
    assert not results.catalogue()["sets"]
    await studio.share("")
    with reject(409):
        await studio.command(studio.secret, enable)
    assert not studio.room.collection.enabled


async def test_save_and_end_is_bound_to_current_reports_and_verified_before_cleanup(
    studio, room, monkeypatch
):
    await send(studio, 85, "First")
    old = finish(room)
    await send(studio, 55, "Second")
    with reject(409):
        await studio.command(studio.secret, old)
    request = finish(room)
    for invalid in ({"room": "later"}, {"reports": None}, {"revision": True}):
        with reject(409):
            await studio.command(studio.secret, request | invalid)
    with reject(400):
        await studio.command(studio.secret, request | {"save": "true"})
    with reject(409):
        await studio.command(studio.secret, {"op": "end", "save": True})
    prior = set(studio.engine.points)
    with monkeypatch.context() as m:
        m.setattr(results, "read", lambda _: {"data": {}})
        with reject(503):
            await studio.command(studio.secret, request)
    assert room.active and len(room.reports) == 2 and studio.engine.points == prior
    response = await studio.command(studio.secret, request)
    assert not studio.room and studio.engine.points == {studio.begin.name}
    reports = results.read(response["id"])["data"]["reports"]
    assert [r["note"] for r in reports] == ["First", "Second"]
    assert len(results.catalogue()["sets"]) == 1


async def test_last_save_cannot_miss_racing_or_pending_reports(studio, room, monkeypatch):
    await send(studio, 70, "confirmed")
    next_player = room.admit(room.invite, None)
    await studio.command(next_player.ticket, {"op": "dash", "power": 95})
    begin, release = asyncio.Event(), asyncio.Event()
    persist = collection.persist

    async def held(data):
        begin.set()
        await release.wait()
        return await persist(data)

    monkeypatch.setattr(collection, "persist", held)
    request = finish(room)
    room.pending = 1
    with reject(409):
        await studio.command(studio.secret, request)
    room.pending = 0
    task = asyncio.create_task(studio.command(studio.secret, request))
    await asyncio.wait_for(begin.wait(), 3)
    with reject(409):
        await studio.command(next_player.ticket, {"op": "report"})
    with reject(409):
        room.admit(room.invite, None)
    assert not next_player.reported and not room.pending
    release.set()
    record = await task
    assert len(results.read(record["id"])["data"]["reports"]) == 1
    assert not studio.room


async def test_retry_after_directory_sync_failure_requires_durable_record(studio, room, monkeypatch):
    await send(studio, 75, "Make the retry durable")
    request = finish(room)

    def fail(_):
        raise OSError("Could not commit directory metadata")

    with monkeypatch.context() as m:
        m.setattr(storage, "sync_dir", fail)
        m.setattr(results, "sync_dir", fail)
        for _ in range(2):
            with reject(503):
                await studio.command(studio.secret, request)
            assert len(results.catalogue()["sets"]) == 1
            assert room.active and len(room.reports) == 1
    record = await studio.command(studio.secret, request)
    assert not studio.room and len(results.catalogue()["sets"]) == 1
    assert results.read(record["id"])["data"]["reports"][0]["note"] == "Make the retry durable"


async def test_invalid_fixture_does_not_block_expiry_or_lose_a_return(studio, room, monkeypatch):
    await studio.command(studio.secret, setting(room))
    await send(studio, 75, "Keep until validation succeeds")

    def broken(*_):
        raise ValueError("Invalid observation")

    room.until = time.monotonic() - 1
    with monkeypatch.context() as m:
        m.setattr(results.cases, "export", broken)
        with reject(503):
            await studio.maintain_room()
    assert room.collection.holding and not room.players and not room.seats
    assert len(room.reports) == 1 and not results.catalogue()["sets"]
    await studio.command(studio.secret, finish(room))
    assert not studio.room and len(results.catalogue()["sets"]) == 1


async def test_full_inbox_waits_for_review_and_retries_after_a_failed_write(studio, room, monkeypatch):
    await studio.command(studio.secret, setting(room))
    await fill(studio, room)
    key = next(iter(room.reports))
    await studio.command(studio.secret, {"op": "take", "id": key})
    await studio.maintain_room()
    assert not results.catalogue()["sets"] and studio.focus == key
    await studio.command(studio.secret, {"op": "back"})
    with monkeypatch.context() as m:
        m.setattr(results, "MAX_SETS", 0)
        await studio.maintain_room()
    assert room.active and len(room.reports) == MAX_REPORTS
    assert room.collection.retry_at and studio.ops.stats()["results_save_failed"]
    await studio.maintain_room()
    assert len(room.reports) == MAX_REPORTS
    room.collection.retry_at = 0
    await studio.maintain_room()
    assert not room.reports and room.collection.collected == MAX_REPORTS and room.collection.batches == 1
    assert not studio.ops.stats()["results_save_failed"]
    saved = results.catalogue()["sets"]
    assert len(saved) == 1 and saved[0]["reports"] == MAX_REPORTS and saved[0]["tests"] == 1
    await send(studio, 75, "Second batch")
    room.until = time.monotonic() - 1
    await studio.maintain_room()
    assert not studio.room and len(results.catalogue()["sets"]) == 2
    assert studio.engine.points == {studio.begin.name}


@pytest.mark.parametrize("discard", [False, True])
async def test_expiry_releases_players_but_keeps_unsaved_reports_for_retry(studio, room, discard):
    await studio.command(studio.secret, setting(room))
    p = await send(studio, 55, "Do not lose this")
    await studio.command(studio.secret, {"op": "take", "id": p.reported})
    await studio.command(studio.secret, {"op": "present", "id": p.reported, "view": "run"})
    invite = room.invite
    results.catalogue()
    room.until = time.monotonic() - 1
    with locked_dir(results.FOLDER), reject(409):
        await studio.maintain_room()
    assert room.collection.holding and studio.ops.reason and not room.closed
    assert not room.players and not room.seats and not studio.inspection
    assert not studio.wall()[0]["room"] and not studio.presenting
    assert studio.ops.stats()["unsaved_results"] == 1
    assert "Do not lose" not in json.dumps(studio.ops.summary())
    assert set(studio.engine.machines) == {studio.source.name}
    assert len(studio.engine.points) == 3
    with reject(410):
        room.admit(invite, None)
    with reject(409):
        await studio.command(studio.secret, {"op": "share"})
    with reject(409):
        await studio.command(studio.secret, {"op": "end", "discard": "other"})
    await studio.maintain_room()
    assert room.collection.holding and not results.catalogue()["sets"]
    if discard:
        await studio.command(
            studio.secret, {"op": "end", "discard": room.access.id} | collection.selection(room)
        )
        assert not results.catalogue()["sets"]
    else:
        room.collection.retry_at = 0
        await studio.maintain_room()
        (saved,) = results.catalogue()["sets"]
        assert results.read(saved["id"])["data"]["reports"][0]["note"] == "Do not lose this"
    assert not studio.room and not studio.ops.reason and studio.engine.points == {studio.begin.name}


async def test_journal_failure_cannot_enable_automatic_collection(studio, room, monkeypatch):
    class Journal:
        async def write(self, current, reports, *, auto_collect):
            assert current is room and auto_collect
            raise OSError("full")

    with monkeypatch.context() as m:
        m.setattr(studio, "journal", Journal())
        with reject(503):
            await studio.command(studio.secret, setting(room))
    assert not room.collection.enabled and room.collection.revision == 0


async def test_stop_refuses_to_discard_automatic_results_on_failure(studio, room, monkeypatch):
    await studio.command(studio.secret, setting(room))
    await send(studio, 75, "stop receipt")
    stop = asyncio.Event()
    gateway = Gateway(studio, origins=set(), stop=stop)
    async with TestClient(TestServer(gateway.app)) as app:
        gateway.origins.add(str(app.make_url("/")).rstrip("/"))
        with monkeypatch.context() as m:
            m.setattr(results, "MAX_SETS", 0)
            assert (await app.post("/api/stop", headers=auth(studio.secret))).status == 507
        assert not stop.is_set() and not studio.discard_on_exit and room.active
        assert not studio.ops.draining
        assert (await app.post("/api/stop", headers=auth(studio.secret))).status == 200
        await asyncio.wait_for(stop.wait(), 2)
        assert not studio.room and studio.discard_on_exit and studio.ops.draining
        assert len(results.catalogue()["sets"]) == 1
