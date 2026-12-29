import asyncio
import secrets

import pytest
from test_http import auth, client
from test_room import reject

from serve import delivery
from serve.delivery import Receipts
from serve.room import Refused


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
