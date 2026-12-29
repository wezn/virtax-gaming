import asyncio
import secrets

import pytest
from test_http import auth, client
from test_room import reject

from serve import delivery
from serve.delivery import Receipts
from serve.room import Refused


async def test_an_old_takeover_input_cannot_move_the_source_or_a_reopened_review(kit):
    await kit.share("")
    room = kit.room
    p = room.admit(room.invite, None)
    await kit.command(p.ticket, {"op": "move", "button": 2})
    await kit.command(p.ticket, {"op": "report"})
    original = kit.source.frame.sha
    before = kit.source_version
    take = {"op": "take", "id": p.reported}
    await kit.command(kit.secret, take | {"version": before})
    first = kit.source_version
    assert first > before
    move = {"op": "move", "button": 3}
    with pytest.raises(Refused):
        await kit.command(kit.secret, move | {"version": before})
    await kit.command(kit.secret, move | {"version": first})
    with pytest.raises(Refused):
        await kit.command(kit.secret, move | {"version": first})
    pending = kit.source_version
    await kit.command(kit.secret, {"op": "back", "version": pending})
    with pytest.raises(Refused):
        await kit.command(kit.secret, move | {"version": pending})
    assert kit.source.frame.sha == original
    await kit.command(kit.secret, take)
    for action in (move, take, {"op": "back"}, {"op": "present", "view": "run", "id": p.reported}):
        with pytest.raises(Refused):
            await kit.command(kit.secret, action | {"version": first})
    assert kit.inspection.frame.sha == room.reports[p.reported].point.first.sha
    assert kit.focus == p.reported and not kit.presenting
    await kit.command(kit.secret, {"op": "end"})
    with pytest.raises(Refused):
        await kit.command(kit.secret, move | {"version": first})


async def test_turn_preconditions_survive_retries_identical_frames_and_lost_responses(kit):
    await kit.share("")
    room = kit.room
    p = room.admit(room.invite, None)
    headers = auth(p.ticket) | {"Idempotency-Key": secrets.token_hex(16)}
    assert kit.view(p)[0]["room"]["turn_version"] == 0
    assert "turn_version" not in kit.view(None)[0]["room"]
    async with client(kit) as web:
        body = {"op": "move", "button": 2, "version": 0}
        for _ in range(2):
            assert (await web.post("/api/action", json=body, headers=headers)).status == 200
        assert p.attempts == p.turn_version == 1
        with reject(409):
            await kit.command(p.ticket, {"op": "leave", "version": 0})
        with reject(400):
            await kit.command(p.ticket, {"op": "leave", "version": True})
        assert kit.authorize(p.ticket) is p
        game = kit.view(p)[1][0].sha
        await kit.command(p.ticket, {"op": "retry", "version": 1})
        assert p.turn_version == 2 and kit.view(p)[1][0].sha == room.point.first.sha
        assert (await web.post("/api/action", json=body, headers=auth(p.ticket))).status == 409
        await kit.command(p.ticket, body | {"version": 2})
        assert game == kit.view(p)[1][0].sha
        for version in (None, False, 1, 1.0, "3"):
            for op in ("retry", "report", "move"):
                with pytest.raises(Refused):
                    await kit.command(p.ticket, {"op": op, "button": 2, "version": version})
        assert not room.reports and p.attempts == 2
        await kit.command(p.ticket, {"op": "report", "version": 3})
        assert p.reported in room.reports


async def test_neon_moves_and_source_confirmations_require_current_state(studio):
    v = studio.source_version
    await studio.command(studio.secret, {"op": "pulse", "version": v})
    assert studio.source_version > v
    for op in ("reset", "share", "pulse", "dash"):
        with pytest.raises(Refused):
            await studio.command(studio.secret, {"op": op, "version": v, "power": 85})
    assert not studio.room and studio.source.state["pulses"] == 1


async def test_archived_and_live_controls_do_not_share_versions_and_cleanup_is_repeatable(studio, kit):
    original = studio.source_version
    kit.source_version = original + 1
    studio.saved_session = kit
    with pytest.raises(Refused):
        await studio.command(studio.secret, {"op": "move", "button": 2, "version": original})
    await studio.command(studio.secret, {"op": "move", "button": 2, "version": kit.source_version})
    archived = kit.source_version
    with pytest.raises(Refused):
        await studio.command(studio.secret, {"op": "close-save", "version": original})
    assert studio.saved_session is kit
    await studio.close_saved()
    await studio.close_saved()
    assert studio.saved_session is None and studio.source_version > archived
    with pytest.raises(Refused):
        await studio.command(studio.secret, {"op": "pulse", "version": archived})


async def test_retry_one_use_pass_and_deduplicate_move_across_gateways(studio, room):
    issue = {"op": "access", "action": "pass", "room": room.access.id}
    token = (await studio.command(studio.secret, issue))["pass"]
    admission = {"join_id": secrets.token_hex(16)}
    async with client(studio) as public, client(studio, private=True) as local:

        async def claim():
            return await public.post("/api/join", json=admission, headers=auth(token))

        first, repeat = await claim(), await claim()
        entry = await first.json()
        assert repeat.status == 200 and entry == await repeat.json()
        assert room.count == 1 and not room.access.passes
        headers = auth(entry["ticket"]) | {"Idempotency-Key": secrets.token_hex(16)}
        body = {"op": "dash", "power": 85}
        responses = await asyncio.gather(
            *(c.post("/api/action", json=body, headers=headers) for c in [local, public, public])
        )
        for r in responses:
            assert r.status == 200 and (await r.json())["ok"]
        assert room.runs == room.seats[0].player.attempts == 1
        assert (await claim()).status == 410
        assert (await public.post("/api/action", json={"op": "retry"}, headers=headers)).status == 409
        headers["Idempotency-Key"] = "short"
        assert (await public.post("/api/action", json=body, headers=headers)).status == 400


async def test_failed_delivery_reservations_are_bounded_and_not_replayed(monkeypatch):
    journal = Receipts()
    items = []
    monkeypatch.setattr(delivery, "MAX_RECEIPTS", 2)

    async def run(_, body):
        items.append(body)
        if body == 1:
            raise Refused("Already moved")
        raise RuntimeError("Backend error")

    for _ in range(2):
        with reject(409):
            await journal.apply("a", run, "", 1)
    with pytest.raises(RuntimeError):
        await journal.apply("b", run, "", 2)
    with reject(503):
        await journal.apply("b", run, "", 2)
    with reject(429):
        await journal.apply("c", run, "", 3)
    assert items == [1, 2]
    journal.items["a"].expires = 0
    with reject(409):
        await journal.apply("c", run, "", 1)
    assert len(journal.items) == 2 and items == [1, 2, 1]


async def test_one_pending_writer_even_if_other_request_drops():
    journal = Receipts()
    go = asyncio.Event()
    arrived = asyncio.Event()
    moves = []

    async def run(_, body):
        moves.append(body)
        arrived.set()
        await go.wait()
        return {"number": 1}

    async def perform():
        return await journal.apply("key", run, "ticket", {"op": "move", "button": 2})

    first = asyncio.create_task(perform())
    await asyncio.wait_for(arrived.wait(), 1)
    second = asyncio.create_task(perform())
    await asyncio.sleep(0)
    second.cancel()
    with pytest.raises(asyncio.CancelledError):
        await second
    go.set()
    assert await first == await perform() == {"number": 1}
    assert len(moves) == 1
