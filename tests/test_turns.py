"""Queue handoffs must stay fair even with background tabs and lost acknowledgments."""

import asyncio
import time

import pytest
from test_http import auth, client, join
from test_room import reject

from deploy.launcher import profile
from serve.admission import Limits
from serve.game import ROOT


def test_offer_configuration_and_existing_installs(tmp_path):
    for value in (0, 10, 30, 120):
        assert Limits(ready=value).ready == value
    for invalid in (True, False, None, 10.5, "10", -1, 1, 9, 121):
        with pytest.raises(ValueError, match="queued turn"):
            Limits(ready=invalid)
    path = tmp_path / "studio.toml"
    old = "\n".join(
        line
        for line in (ROOT / "deploy" / "studio.toml").read_text().splitlines()
        if not line.startswith("ready_seconds")
    )
    path.write_text(old)
    assert profile(path)["ready_seconds"] == 0
    path.write_text(old + "\nready_seconds = 30\n")
    assert profile(path)["ready_seconds"] == 30
    path.write_text(old + "\nready_seconds = true\n")
    with pytest.raises(ValueError):
        profile(path)


async def playtest(studio, *, ready=30, turn=120):
    studio.limits = Limits(seats=1, queue=3, ready=ready, turn=turn)
    await studio.share("Find a route")
    room = studio.room
    first, second, third = (room.admit(room.invite, None) for _ in range(3))
    return room, first, second, third


async def test_only_queued_players_need_to_accept_and_skipped_seats_require_no_new_guest(studio):
    room, first, second, third = await playtest(studio)
    assert first.seat == 1 and not first.offer_until and first.until == first.seated_at + 120
    assert room.view(second)["position"] == 1 and room.view(third)["position"] == 2
    with reject(409):
        await studio.command(first.ticket, {"op": "start-turn"})
    with reject(409):
        await studio.command(second.ticket, {"op": "start-turn"})
    original = room.seats[0].game
    await room.release(first)
    assert room.view(second)["offered"] and second.seat == 1 and not second.turn_end
    assert room.view(None)["seats"][0]["offered"] and not room.view(None)["seats"][0]["can_extend"]
    assert studio.wall()[0]["room"]["seats"][0]["op"] == "offered"
    assert studio.view(second)[1][0] == room.point.first and "game" not in room.view(second)
    assert studio.ops.stats()["awaiting_start"] == 1
    for op in ("dash", "move", "retry", "report"):
        with reject(409):
            await studio.command(second.ticket, {"op": op, "power": 70})
    assert not second.attempts and not room.runs and not room.reports
    second.sockets = 1
    second.until = second.offer_until = time.monotonic() - 1
    with reject(410):
        await studio.command(second.ticket, {"op": "start-turn"})
    await room.expire()
    assert second.ticket not in room.players and third.offer_until and third.seat == 1
    assert room.seats[0].game is original and room.seats[0].player is third
    with reject(410):
        room.admit(room.invite, second.ticket)
    await studio.command(third.ticket, {"op": "leave"})
    assert not room.players and room.seats[0].available
    late = room.admit(room.invite, None)
    assert late.seat == 1 and not late.offer_until and room.seats[0].game is original
    metrics = studio.ops.prometheus()
    assert b'ptm_turn_offers_total{result="expired"} 1.0' in metrics
    assert b'ptm_turn_offers_total{result="released"} 1.0' in metrics
    assert b"ptm_awaiting_start 0.0" in metrics


async def test_offer_and_turn_have_independent_deadlines_and_no_duplicate_start(studio):
    room, first, second, third = await playtest(studio)
    await studio.command(first.ticket, {"op": "dash", "power": 65})
    await studio.command(first.ticket, {"op": "report", "note": "first"})
    await room.expire()
    assert first.finished and second.offer_until
    offered = second.until
    room.access.paused = True
    async with client(studio) as api:
        again = await join(api, room.invite, resume=second.ticket)
        assert again["ticket"] == second.ticket and second.until == offered
        headers = auth(second.ticket) | {"Idempotency-Key": "a" * 32}

        async def begin():
            return await api.post("/api/action", headers=headers, json={"op": "start-turn"})

        before = time.monotonic()
        responses = await asyncio.gather(begin(), begin())
        assert all(response.status == 200 for response in responses)
        assert before <= second.seated_at and second.turn_end == second.seated_at + 120
        assert not second.offer_until and second.until > offered
        after = second.until
        assert (await begin()).status == 200 and second.until == after
        assert b'ptm_turn_offers_total{result="accepted"} 1.0' in studio.ops.prometheus()
        assert room.view(second)["game"]["sha"] == room.point.first.sha
        assert room.view(first)["reported"] and not room.view(first)["offered"]
        assert room.view(third)["position"] == 1
        await studio.command(second.ticket, {"op": "dash", "power": 85})
        assert second.attempts == 1


async def test_offer_extension_is_capped_and_never_revives_an_expired_ticket(studio):
    studio.lifetime = 60
    room, first, second, third = await playtest(studio, ready=90)
    await room.release(first)
    assert second.until == room.until < second.offer_until
    offer_end = second.offer_until
    change = {"op": "extend", "room": room.access.id, "revision": 0}
    with reject(409):
        await studio.command(studio.secret, change | {"target": "turn", "name": second.name, "seat": 1})
    await studio.command(studio.secret, change | {"target": "room"})
    assert second.until == offer_end and second.seated_at == 0
    second.until = second.offer_until = time.monotonic() - 1
    await studio.command(studio.secret, change | {"target": "room", "revision": 1})
    assert second.expired(time.monotonic())
    await room.expire()
    await studio.command(third.ticket, {"op": "start-turn"})
    assert room.view(None)["seats"][0]["can_extend"]
    await studio.command(
        studio.secret, change | {"target": "turn", "name": third.name, "seat": 1, "revision": 2}
    )
    assert third.until == third.seated_at + 240


async def test_kit_controls_and_default_automatic_promotion(kit):
    room, first, second, _ = await playtest(kit)
    await room.release(first)
    with reject(409):
        await kit.command(second.ticket, {"op": "move", "button": 1})
    await kit.command(second.ticket, {"op": "start-turn"})
    await kit.command(second.ticket, {"op": "move", "button": 1})
    assert second.attempts == 1
    await kit.end()
    room, first, second, _ = await playtest(kit, ready=0)
    await room.release(first)
    assert not second.offer_until and second.until == second.seated_at + 120
    await kit.command(second.ticket, {"op": "move", "button": 1})
    assert second.attempts == 1
