import asyncio
import time

import pytest

from serve.room import GRACE, MAX_ATTEMPTS, MAX_QUEUE, MAX_REPORTS, Refused


def reject(code):
    return pytest.raises(Refused, check=lambda e: e.status == code)


def player(room):
    return room.admit(room.invite, None)


async def test_roles_and_capacity(studio, room):
    with reject(401):
        studio.authorize(room.invite)
    with reject(410):
        room.admit(studio.secret, None)
    roster = [player(room) for _ in range(3 + MAX_QUEUE)]
    assert len({p.name for p in roster}) == len(roster)
    assert len({p.ticket for p in roster}) == len(roster)
    assert [p.seat for p in roster[:5]] == [1, 2, 3, 0, 0]
    with reject(429):
        player(room)
    assert room.admit(room.invite, roster[1].ticket) is roster[1]
    queued = roster[3]
    with reject(409):
        await studio.command(queued.ticket, {"op": "dash", "power": 85})
    await room.release(queued)
    with reject(401):
        studio.authorize(queued.ticket)
    assert room.view(roster[4])["position"] == 1
    await room.release(roster[2])
    assert roster[4].seat == 3
    with reject(409):
        await studio.command(studio.secret, {"op": "release", "seat": 3, "name": roster[2].name})
    assert studio.authorize(roster[4].ticket).seat == 3
    await studio.command(studio.secret, {"op": "release", "seat": 3, "name": roster[4].name})
    assert roster[5].seat == 3


async def test_seat_isolation_expiry_and_reconnect(studio, room):
    a, b, c, d = [player(room) for _ in range(4)]
    game = room.seats[0].game
    initial = game.frame.sha
    await studio.command(a.ticket, {"op": "dash", "power": 85, "seat": 2})
    assert room.view(a)["game"]["outcome"] == "escaped"
    assert room.view(b)["game"]["outcome"] == "ready"
    assert room.seats[1].game.frame.sha == studio.source.frame.sha == initial != game.frame.sha
    assert room.admit(room.invite, a.ticket) is a
    a.seen = b.seen = c.seen = time.monotonic() - GRACE - 1
    b.sockets = 1
    await room.expire()
    assert d.seat == 1 and game.dead
    assert room.seats[0].game.frame.sha == initial
    assert studio.authorize(b.ticket) is b
    with reject(401):
        studio.authorize(a.ticket)
    b.until = time.monotonic() - 1
    with reject(410):
        await studio.command(b.ticket, {"op": "dash", "power": 85})
    await room.expire()
    assert list(room.players) == [d.ticket]
    room.until = time.monotonic() - 1
    with reject(410):
        player(room)
    with reject(410):
        await studio.command(d.ticket, {"op": "dash", "power": 55})


async def test_input_and_capture_limits(studio, room):
    p = player(room)

    async def op(action, **extra):
        await studio.command(p.ticket, {"op": action, **extra})

    for value in (None, True, "85", {}, -5, 101, 85.0, 91):
        with reject(400):
            await op("dash", power=value)
    for action in ("pulse", "take", "reset", "patch", "end", "share", "test", "release"):
        with reject(400):
            await op(action)
    for action in ("report", "retry"):
        with reject(409):
            await op(action)
    assert p.attempts == 0
    p.attempts = MAX_ATTEMPTS - 1
    await op("dash", power=55)
    with reject(409):
        await op("retry")
    with reject(400):
        await op("report", note="x" * 241)
    room.pending = MAX_REPORTS
    with reject(409):
        await op("report")
    room.pending = 0
    await op("report", note="  I    hit \n it   ")
    assert room.reports[p.reported].note == "I hit it"
    with reject(409):
        await op("report")
    await op("leave")
    assert room.seats[0].game.state["outcome"] == "ready"
    await studio.command(studio.secret, {"op": "take", "id": p.reported})
    assert studio.inspection.state["outcome"] == "blocked"
    await studio.command(studio.secret, {"op": "back"})
    assert studio.inspection is None


async def test_return_capacity_and_creator_removal(studio, room, monkeypatch):
    import serve.room

    monkeypatch.setattr(serve.room, "MAX_REPORTS", 1)
    first, waiting = player(room), player(room)
    for p in (first, waiting):
        await studio.command(p.ticket, {"op": "dash", "power": 85})
    await studio.command(first.ticket, {"op": "report"})
    entry = room.reports[first.reported]
    dismiss = {"op": "dismiss", "id": entry.id}
    assert room.view(waiting)["returns_full"]
    with reject(409):
        await studio.command(waiting.ticket, {"op": "report"})
    with reject(400):
        await studio.command(waiting.ticket, dismiss)
    await studio.command(studio.secret, {"op": "take", "id": entry.id})
    with reject(409):
        await studio.command(studio.secret, dismiss)
    await studio.command(studio.secret, {"op": "back"})

    async def fail(_):
        raise OSError("Disk unavailable")

    with monkeypatch.context() as errors:
        errors.setattr(studio.engine, "discard", fail)
        with pytest.raises(OSError):
            await studio.command(studio.secret, dismiss)
        assert studio.find(entry.id) is entry and room.view(waiting)["returns_full"]
    await studio.command(studio.secret, dismiss)
    assert entry.point.name not in studio.engine.points
    assert room.point.name in studio.engine.points and not room.view(waiting)["returns_full"]
    with reject(404):
        await studio.command(studio.secret, dismiss)
    with reject(409):
        await studio.command(first.ticket, {"op": "report"})
    await studio.command(waiting.ticket, {"op": "report"})
    assert set(room.reports) == {waiting.reported}


async def test_same_seat_exclusion_and_independent_action(studio, room, monkeypatch):
    a, b = player(room), player(room)
    entered, resume = asyncio.Event(), asyncio.Event()
    prior = studio.engine.input

    async def delayed(name, *args):
        if name == room.seats[0].game.name:
            entered.set()
            await resume.wait()
        return await prior(name, *args)

    monkeypatch.setattr(studio.engine, "input", delayed)
    first = asyncio.create_task(studio.command(a.ticket, {"op": "dash", "power": 55}))
    await asyncio.wait_for(entered.wait(), 2)
    try:
        with reject(409):
            await studio.command(a.ticket, {"op": "dash", "power": 95})
        with reject(409):
            await studio.command(a.ticket, {"op": "report"})
        await studio.command(b.ticket, {"op": "dash", "power": 85})
        assert room.seats[1].game.state["outcome"] == "escaped"
        assert not first.done()
    finally:
        resume.set()
        await first
    assert [a.attempts, b.attempts, room.runs] == [1, 1, 2]


async def test_failed_replacement_can_be_recovered_without_restarting_room(studio, room, monkeypatch):
    a, b, _, d = [player(room) for _ in range(4)]
    seat = room.seats[0]
    original = seat.game
    recover = {"op": "recover", "seat": 1}
    await studio.command(a.ticket, {"op": "dash", "power": 85})
    await studio.command(a.ticket, {"op": "report"})
    with reject(409):
        await studio.command(studio.secret, recover)

    async def unavailable(_):
        raise RuntimeError("Transient restore error")

    with monkeypatch.context() as errors:
        errors.setattr(studio.engine, "restore", unavailable)
        with pytest.raises(RuntimeError, match="Transient restore"):
            await room.release(a)
        assert seat.op == "offline" and not seat.player and original.dead
        with reject(401):
            studio.authorize(a.ticket)
        with reject(400):
            await studio.command(b.ticket, recover)
        with pytest.raises(RuntimeError, match="Transient restore"):
            await studio.command(studio.secret, recover)
        assert not d.seat and room.view(d)["position"] == 1
        await studio.command(b.ticket, {"op": "dash", "power": 55})

    await studio.command(studio.secret, recover)
    assert not seat.op and seat.player is d and d.seat == 1
    assert seat.game.frame.sha == room.point.first.sha != original.frame.sha
    assert room.view(b)["game"]["outcome"] == "blocked"
    assert room.reports[a.reported].point.first.sha == original.frame.sha
    with reject(409):
        await studio.command(studio.secret, recover)


async def test_retry_failure_keeps_current_player_and_returnable_game(studio, room, monkeypatch):
    p = player(room)
    await studio.command(p.ticket, {"op": "dash", "power": 85})
    game = room.seats[0].game

    async def unavailable(_):
        raise RuntimeError("Transient restore error")

    monkeypatch.setattr(studio.engine, "restore", unavailable)
    with pytest.raises(RuntimeError, match="Transient restore"):
        await studio.command(p.ticket, {"op": "retry"})
    assert room.seats[0].game is game and not game.dead and not room.seats[0].op
    await studio.command(p.ticket, {"op": "report"})
    assert room.reports[p.reported].point.first.sha == game.frame.sha


async def test_failed_prewarm_rolls_back(studio, monkeypatch):
    e = studio.engine
    restore = e.restore

    async def faulty(point):
        if len(e.machines) > 1:
            raise RuntimeError("No room")
        return await restore(point)

    monkeypatch.setattr(e, "restore", faulty)
    with pytest.raises(RuntimeError, match="No room"):
        await studio.command(studio.secret, {"op": "share"})
    assert studio.room is None and not studio.busy
    assert e.points == {studio.begin.name}
    assert set(e.machines) == {studio.source.name}


async def test_closing_room_waits_for_inflight_report(studio, room, monkeypatch):
    p = player(room)
    await studio.command(p.ticket, {"op": "dash", "power": 85})
    arrived = asyncio.Event()
    go = asyncio.Event()
    capture = studio.engine.capture

    async def hold(name):
        arrived.set()
        await go.wait()
        return await capture(name)

    monkeypatch.setattr(studio.engine, "capture", hold)
    job = asyncio.create_task(studio.command(p.ticket, {"op": "report"}))
    await asyncio.wait_for(arrived.wait(), 2)
    close = asyncio.create_task(studio.command(studio.secret, {"op": "end"}))
    await asyncio.sleep(0)
    assert room.closed and not close.done()
    with reject(401):
        studio.authorize(p.ticket)
    go.set()
    with reject(410):
        await job
    await asyncio.wait_for(close, 3)
    assert not p.reported and not room.reports and not room.pending
    assert studio.room is None
    assert studio.engine.points == {studio.begin.name}
    assert set(studio.engine.machines) == {studio.source.name}


async def test_creator_can_stop_presenting_during_verification(studio, room, monkeypatch):
    p = player(room)
    await studio.command(p.ticket, {"op": "dash", "power": 85})
    await studio.command(p.ticket, {"op": "report"})
    await studio.command(studio.secret, {"op": "take", "id": p.reported})
    show = {"op": "present", "id": p.reported, "view": "run"}
    for bad_view in ("files", [], 1, None):
        with reject(400):
            await studio.command(studio.secret, show | {"view": bad_view})
    for change in ({"id": "stale"}, {"view": "patch"}, {"view": "tide"}):
        with reject(409):
            await studio.command(studio.secret, show | change)
    await studio.command(studio.secret, show)
    entered, resume = asyncio.Event(), asyncio.Event()
    restore = studio.engine.restore

    async def delayed(point):
        entered.set()
        await resume.wait()
        return await restore(point)

    monkeypatch.setattr(studio.engine, "restore", delayed)
    task = asyncio.create_task(studio.command(studio.secret, {"op": "test", "id": p.reported}))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        view, frames = studio.wall()
        assert view["review"]["mode"] == "patch"
        assert frames == {5: room.point.first, 6: room.point.first}
        with reject(409):
            await studio.command(studio.secret, show)
        await studio.command(studio.secret, show | {"view": ""})
        assert "review" not in studio.wall()[0] and not task.done()
    finally:
        resume.set()
        await task
    assert "review" not in studio.wall()[0]
    await studio.command(studio.secret, show | {"view": "patch"})
    assert studio.wall()[0]["review"]["right"]["passed"]
    await studio.command(studio.secret, {"op": "end"})
    assert not studio.presenting and set(studio.wall()[1]) == {0}


async def test_waiter_inherits_clean_seat_without_changing_the_return_receipt(studio, room):
    a, _, _, d = [player(room) for _ in range(4)]
    await studio.command(a.ticket, {"op": "dash", "power": 85})
    await studio.command(a.ticket, {"op": "report"})
    handback = room.reports[a.reported].point
    await room.expire()
    assert d.seat == a.seat == 1
    assert studio.authorize(a.ticket) is a and a.finished
    assert room.admit(a.entry, a.ticket) is a
    assert studio.ops.stats()["receipts"] == 1
    assert studio.view(d)[1][0] == room.point.first
    await studio.command(d.ticket, {"op": "dash", "power": 55})
    assert studio.view(a)[1][0] == handback.first != studio.view(d)[1][0]
    assert room.view(a)["game"]["power"] == 85
    assert room.view(d)["game"]["power"] == 55
    with reject(409):
        await studio.command(a.ticket, {"op": "retry"})
    await studio.command(studio.secret, {"op": "dismiss", "id": a.reported})
    assert studio.view(a)[1][0] == handback.first
    async with room.seats[0].lock:
        await asyncio.wait_for(studio.command(a.ticket, {"op": "leave"}), 1)
    assert studio.authorize(d.ticket) is d and studio.ops.stats()["receipts"] == 0
    assert room.seats[0].player is d
    with reject(401):
        studio.authorize(a.ticket)


async def test_waiting_player_promoted_after_replacement_failure_with_receipt(studio, room, monkeypatch):
    a, _, _, d = [player(room) for _ in range(4)]
    await studio.command(a.ticket, {"op": "dash", "power": 85})
    await studio.command(a.ticket, {"op": "report"})
    handback = room.reports[a.reported].point.first

    async def interrupted(_):
        raise OSError("Worker unavailable")

    with monkeypatch.context() as errors:
        errors.setattr(studio.engine, "restore", interrupted)
        with pytest.raises(OSError, match="unavailable"):
            await room.expire()
    assert not d.seat and a.finished and studio.view(a)[1][0] == handback
    assert room.seats[0].op == "offline"
    await room.recover(room.seats[0])
    assert d.seat == 1 and studio.view(d)[1][0] == room.point.first
    a.until = time.monotonic() - 1
    await room.expire()
    assert room.seats[0].player is d and studio.authorize(d.ticket) is d
    with reject(401):
        studio.authorize(a.ticket)
