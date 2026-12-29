import asyncio
import json
import time

import pytest
from test_http import auth, client, join
from test_room import reject

from serve.admission import MAX_PASSES, Admission, Limits
from serve.room import GRACE, seat_channel


async def test_extending_a_room_respects_each_turn_and_the_original_pass(studio):
    studio.lifetime = 60
    studio.limits = Limits(seats=2, queue=2, turn=90)
    await studio.share("Give them time")
    room = studio.room
    a, b, c = (room.admit(room.invite, None) for _ in range(3))
    before = room.until
    assert before == a.until == b.until
    await studio.command(studio.secret, {"op": "access", "room": room.access.id, "action": "pass"})
    token = next(iter(room.access.passes.values()))
    assert token.deadline == before
    base = {"op": "extend", "room": room.access.id, "target": "room", "revision": 0}
    turn = base | {"target": "turn", "seat": 1, "name": a.name}
    with reject(400):
        await studio.command(a.ticket, base)
    with reject(409):
        await studio.command(studio.secret, turn)
    with reject(409):
        await studio.command(studio.secret, base | {"room": "previous"})
    await studio.command(studio.secret, base)
    assert room.until == before + 600 and token.deadline == before
    assert a.until == a.seated_at + 90 and b.until == b.seated_at + 90
    assert c.until == c.seated_at == 0
    with reject(409):
        await studio.command(studio.secret, base)
    await studio.command(studio.secret, turn | {"revision": 1})
    assert a.until == a.seated_at + 210 and b.until == b.seated_at + 90
    await room.release(a)
    assert c.seat == 1
    with reject(409):
        await studio.command(studio.secret, turn | {"revision": 2})
    assert c.until == c.seated_at + 90
    for op in ("release", "recover", "end"):
        with reject(409):
            await studio.command(studio.secret, {"op": op, "room": "old", "seat": c.seat})
    assert c is room.seats[0].player and room.active


async def test_time_extension_limits_and_expired_players_never_revive(studio, room):
    a, b, c = (room.admit(room.invite, None) for _ in range(3))
    await studio.command(a.ticket, {"op": "dash", "power": 85})
    await studio.command(a.ticket, {"op": "report"})
    b.until = time.monotonic() - 1
    a_deadline, b_deadline = a.until, b.until
    base = {"op": "extend", "room": room.access.id, "target": "room"}
    while room.until < room.latest_end:
        await studio.command(studio.secret, base | {"revision": room.clock_revision})
    assert (a.until, b.until) == (a_deadline, b_deadline)
    with reject(409):
        await studio.command(studio.secret, base | {"revision": room.clock_revision})

    async def add(p):
        data = base | {"target": "turn", "seat": p.seat, "name": p.name, "revision": room.clock_revision}
        await studio.command(studio.secret, data)

    for p in (a, b):
        with reject(409):
            await add(p)
    while room.view(None)["seats"][2]["can_extend"]:
        await add(c)
    assert c.until == c.seated_at + 1800
    with reject(409):
        await add(c)


@pytest.mark.parametrize(
    "options",
    [
        {"first_pass": True},
        {"first_pass": True, "private": 1},
        {"first_pass": "true", "private": True},
        {"first_pass": True, "private": True, "list_in": "lobby"},
    ],
)
async def test_first_pass_requires_a_private_unlisted_room(studio, options):
    with reject(409 if "list_in" in options else 400):
        await studio.command(studio.secret, {"op": "share", **options})
    assert studio.room is None


async def test_private_share_returns_one_retriable_pass_and_never_publishes_it(studio):
    studio.limits = Limits(seats=1, queue=2, turn=90)
    state = studio.view(None)[0]
    assert (state["capacity"], state["queue_limit"], state["turn_seconds"]) == (1, 2, 90)
    async with client(studio, private=True) as private:
        headers = auth(studio.secret) | {"Idempotency-Key": "c" * 32}
        share = {"op": "share", "private": True, "first_pass": True, "version": state["source_version"]}
        replies = await asyncio.gather(
            *(private.post("/api/action", json=share, headers=headers) for _ in range(2))
        )
        assert all(response.status == 200 for response in replies)
        result, retry = [await response.json() for response in replies]
        assert result == retry
        token = result["pass"]
        room = studio.room
        assert room.access.private and len(room.access.passes) == 1
        assert not studio.view(None)[0]["room"]["invite"]
        assert token not in json.dumps(studio.view(None)[0])
        assert token not in json.dumps(studio.wall()[0])
        player = room.admit(token, None)
        assert player.seat == 1
        assert "wall_key" not in studio.view(player)[0]
        assert room.admit(token, player.ticket) is player
        with reject(410):
            room.admit(token, None)
        await studio.command(player.ticket, {"op": "leave"})
        assert not room.players


async def test_pass_only_room_reload_and_rotation(studio):
    await studio.command(studio.secret, {"op": "share", "private": True})
    room = studio.room
    public = room.invite
    assert not studio.view(None)[0]["room"]["invite"]
    assert room.active

    async with client(studio, private=True) as private, client(studio) as guest:

        def access(action, **kw):
            return {"op": "access", "room": room.access.id, "action": action, **kw}

        async def control(action, code=200, **kw):
            response = await private.post(
                "/api/action", json=access(action, **kw), headers=auth(studio.secret)
            )
            assert response.status == code
            return await response.json()

        async def attempt(key, code, resume=None):
            resp = await guest.post("/api/join", headers=auth(key), json={"resume": resume})
            assert resp.status == code

        await attempt(public, 410)
        info = await control("pass")
        token = info["pass"]
        assert token not in json.dumps(studio.view(None)[0])
        assert token not in json.dumps(studio.wall()[0])
        assert info["id"] in json.dumps(studio.view(None)[0])
        successes = await asyncio.gather(
            *(guest.post("/api/join", json={}, headers=auth(token)) for _ in range(4))
        )
        assert sorted(r.status for r in successes) == [200, 410, 410, 410]
        p = next(iter(room.players.values()))
        assert not room.access.passes
        assert token not in json.dumps(studio.view(p)[0])
        other = await control("pass")
        await attempt(other["pass"], 410, resume=p.ticket)
        await control("revoke", id=other["id"])
        await attempt(other["pass"], 410)
        await control("revoke", 410, id=other["id"])
        await control("public")
        assert room.invite != public
        a = await join(guest, room.invite)
        for target in (guest, private):
            resp = await target.post("/api/action", headers=auth(a["ticket"]), json=access("rotate"))
            assert resp.status == 400
        original = room.invite
        second = await control("pass")
        await control("pause")
        await attempt(original, 409)
        await attempt(second["pass"], 409)
        assert await join(guest, original, resume=a["ticket"]) == a
        await control("rotate")
        await control("resume")
        await attempt(second["pass"], 410)
        await attempt(original, 410)
        assert await join(guest, original, resume=a["ticket"]) == a
        assert (await join(guest, token, resume=p.ticket))["ticket"] == p.ticket
        await room.release(p)
        await attempt(token, 410, resume=p.ticket)
        await attempt(room.invite, 410, resume=p.ticket)
        assert len(room.players) == 1


async def test_capacity_does_not_consume_pass_and_stale_queue_control_is_safe(studio):
    studio.limits = Limits(seats=1, queue=1, turn=65)
    await studio.share("One at a time")
    room = studio.room
    a, b = (room.admit(room.invite, None) for _ in range(2))
    assert 63 < a.until - time.monotonic() <= 65
    assert b.seat == 0 and room.view(b)["position"] == 1
    request = {"op": "access", "room": room.access.id, "action": "pass"}
    token = (await studio.command(studio.secret, request))["pass"]
    with reject(429):
        room.admit(token, None)
    remove = {"op": "remove-waiter", "room": room.access.id, "name": b.name}
    with reject(409):
        await studio.command(studio.secret, remove | {"room": "stale"})
    await room.release(a)
    assert b.seat == 1
    with reject(409):
        await studio.command(studio.secret, remove)
    c = room.admit(token, None)
    assert c.seat == 0 and token not in room.access.passes
    await studio.command(studio.secret, remove | {"name": c.name})
    assert set(room.players) == {b.ticket}
    b.seen -= GRACE + 2
    with reject(410):
        studio.authorize(b.ticket)
    with reject(410):
        room.admit(room.invite, b.ticket)
    await room.expire()
    assert not room.players


async def test_viewer_proxy_limits_and_no_address_disclosure(studio):
    studio.limits = Limits(seats=1, queue=0, per_ip=1)
    await studio.share("Quick turn")
    room = studio.room
    async with client(studio) as guest:

        async def arrive(ip, code, token=None):
            headers = auth(room.invite)
            if ip is not None:
                headers["X-PTM-Client-IP"] = ip
            resp = await guest.post("/api/join", json={"resume": token}, headers=headers)
            assert resp.status == code
            return await resp.json()

        await arrive(None, 503)
        await arrive("127.0.0.1,198.51.100.1", 503)
        first = await arrive("198.51.100.1", 200)
        assert "network" in (await arrive("::ffff:198.51.100.1", 429))["error"]
        assert "queue" in (await arrive("198.51.100.2", 429))["error"]
        assert first == await arrive("198.51.100.2", 200, first["ticket"])
        assert "198.51.100" not in json.dumps(studio.view(None)[0])
        await room.release(room.players[first["ticket"]])
        await arrive("198.51.100.1", 200)


def test_pass_lifetime_and_cap():
    gate = Admission()
    request = {"room": gate.id, "action": "pass"}
    with reject(409):
        gate.change(request | {"room": "old"}, 0)
    stale = gate.change(request, time.monotonic() - 1)
    with reject(410):
        gate.validate(stale["pass"])
    for _ in range(MAX_PASSES):
        gate.change(request, time.monotonic() + 30)
    with reject(409):
        gate.change(request, time.monotonic() + 30)


@pytest.mark.parametrize(
    "options", [{"seats": True}, {"seats": 9}, {"queue": -1}, {"turn": 59}, {"per_ip": 73}]
)
def test_room_config_bounds(options):
    with pytest.raises(ValueError):
        Limits(**options)


async def test_expanded_room_keeps_independent_monitor_channels(studio):
    studio.limits = Limits(seats=5)
    await studio.share("Five players")
    r = studio.room
    players = [r.admit(r.invite, None) for _ in range(5)]
    await studio.command(players[-1].ticket, {"op": "dash", "power": 85})
    await studio.command(players[-1].ticket, {"op": "report"})
    await studio.command(studio.secret, {"op": "take", "id": players[-1].reported})
    view, frames = studio.view(None)
    assert view["capacity"] == 5
    assert len(frames) == 7 and set(frames) == {0, 1, 2, 3, 4, 9, 10}
    assert frames[4] == frames[seat_channel(5)] != frames[seat_channel(4)]
    wall, frames = studio.wall()
    assert set(frames) == {0, 1, 2, 3, 9, 10}
    assert all(s["channel"] in frames for s in wall["room"]["seats"])


async def test_join_card_requires_public_https_and_explicit_selection(studio, room):
    player = room.admit(room.invite, None)
    card = {"op": "card", "show": True, "room": room.access.id, "invite": room.invite}
    access = {"op": "access", "room": room.access.id}
    with reject(409):
        await studio.command(studio.secret, card)
    studio.audience = "https://players.example"
    with reject(400):
        await studio.command(player.ticket, card)
    with reject(409):
        await studio.command(studio.secret, card | {"invite": "stale"})
    assert "card" not in studio.wall()[0]
    for action in ("pause", "rotate", "private"):
        card["invite"] = room.invite
        await studio.command(studio.secret, card)
        view, frames = studio.wall()
        image = view["card"]["qr"]
        assert image.startswith("data:image/png;base64,") and frames == {0: room.point.first}
        assert image not in json.dumps(studio.view(player)[0])
        assert "card_until" not in studio.view(player)[0]["room"]
        await studio.command(studio.secret, access | {"action": action})
        assert not studio.card.qr and studio.card.timer is None and "card" not in studio.wall()[0]
        if action in ("pause", "private"):
            with reject(409):
                await studio.command(studio.secret, card | {"invite": room.invite})
            await studio.command(
                studio.secret, access | {"action": "resume" if action == "pause" else "public"}
            )
    room.until = time.monotonic() + 0.05
    await studio.command(studio.secret, card | {"invite": room.invite})
    await asyncio.sleep(0.08)
    assert "card" not in studio.wall()[0] and not studio.card.qr
