"""Copy a takeover or saved pair into a later round without losing the original live game."""

import json
from types import SimpleNamespace

import pytest

from serve import library, replay, sources
from serve.admission import Refused


def change(s, op="use-view"):
    return {
        "op": op,
        "id": s.focus,
        "room": s.room.access.id if s.room else None,
        "source": s.source.frame.sha,
        "version": s.source_version,
        "frame": s.inspection.frame.sha if op == "use-view" else s.previous.first.sha,
    }


async def take(s):
    await s.command(s.secret, {"op": "move", "button": 3})
    await s.command(s.secret, {"op": "share"})
    room = s.room
    a, b = (room.admit(room.invite, None) for _ in range(2))
    await s.command(a.ticket, {"op": "move", "button": 2})
    await s.command(a.ticket, {"op": "report", "note": "Private first round"})
    await s.command(s.secret, {"op": "take", "id": a.reported})
    return a, b


@pytest.mark.parametrize("advance", [False, True])
async def test_a_viewer_route_becomes_the_next_playable_start(kit, advance):
    s = kit
    a, b = await take(s)
    room = s.room
    previous, original = s.source.frame, room.point
    report = room.reports[a.reported]
    await s.command(s.secret, {"op": "present", "id": s.focus, "view": "run"})
    if advance:
        await s.command(s.secret, {"op": "move", "button": 3})
    selected = s.inspection.frame
    body = change(s)
    before = set(s.engine.points)
    with pytest.raises(Refused):
        await s.command(b.ticket, body)
    assert s.view(None)[0]["use_view"]
    await s.command(s.secret, body)
    assert s.source.frame.sha == selected.sha and s.previous.first.sha == previous.sha
    assert not s.inspection and not s.presenting and s.focus == ""
    assert s.room is room and room.point is original and room.reports[a.reported] is report
    assert set(s.engine.points) == before | {s.previous.name}
    assert s.wall()[1][0].sha == selected.sha
    assert s.view(b)[1][0].sha == original.first.sha
    for public in (s.wall()[0], s.view(b)[0]):
        for private in ("previous", "use_view", "source_version", "Private first round"):
            assert private not in json.dumps(public)
    await s.command(b.ticket, {"op": "move", "button": 4})
    assert s.source.frame.sha == selected.sha
    await s.command(s.secret, {"op": "end"})
    assert len(s.engine.points) == 2
    await s.command(s.secret, {"op": "share"})
    room = s.room
    assert room.point.first.sha == selected.sha
    assert all(seat.game.frame.sha == selected.sha for seat in room.seats)
    c = room.admit(room.invite, None)
    await s.command(c.ticket, {"op": "move", "button": 4})
    await s.command(c.ticket, {"op": "report"})
    fixture = replay.export(s.bundle, room.point, room.reports[c.reported].point)
    assert fixture["setup"] == ([3, 2, 3] if advance else [3, 2])
    assert [step["button"] for step in fixture["steps"]] == [4]
    await s.command(s.secret, change(s, "undo-source"))
    assert s.previous is None and s.source.frame.sha == previous.sha
    assert s.room.point.first.sha == selected.sha and s.authorize(c.ticket) is c


async def test_stale_source_confirmations_and_failed_clones_preserve_every_game(kit, monkeypatch):
    s = kit
    await take(s)
    for field in ("source", "room", "frame", "version", "id"):
        with pytest.raises(Refused):
            await s.command(s.secret, change(s) | {field: "stale"})
    stale = change(s)
    await s.command(s.secret, {"op": "move", "button": 3})
    with pytest.raises(Refused):
        await s.command(s.secret, stale)
    before = set(s.engine.points), set(s.engine.machines), s.source, s.inspection

    async def fail(*_):
        raise OSError("Worker unavailable")

    for obj, method in ((s.engine, "restore"), (s.source, "capture"), (s.inspection, "capture")):
        with monkeypatch.context() as patch:
            patch.setattr(obj, method, fail)
            with pytest.raises(OSError):
                await s.command(s.secret, change(s))
            assert before == (set(s.engine.points), set(s.engine.machines), s.source, s.inspection)
            assert not s.previous
    await s.command(s.secret, change(s))
    undo = change(s, "undo-source")
    await s.command(s.secret, {"op": "move", "button": 4})
    with pytest.raises(Refused):
        await s.command(s.secret, undo)
    prior = s.previous.name
    await s.command(s.secret, {"op": "reset"})
    assert s.previous is None and prior not in s.engine.points
    assert s.source.frame.sha == s.begin.first.sha


async def test_saved_choices_require_a_matching_build_and_a_playable_state(kit):
    s = kit
    a, _ = await take(s)
    start = s.room.point
    run = s.room.reports[a.reported].point
    doc = {
        "format": library.FORMAT,
        "game": s.bundle.public() | {"controls": list(s.bundle.controls)},
        "start": library.describe(start),
        "run": library.describe(run),
    }
    saved = SimpleNamespace(meta=doc)
    assert [x["which"] for x in sources.choices(saved, s.bundle, s.source.build)] == ["start", "run"]
    assert sources.choices(saved, s.bundle, "b" * 64) == []
    assert sources.choices(saved, None, start.build) == []
    doc["run"]["state"] = run.state | {"outcome": "won"}
    assert [x["which"] for x in sources.choices(saved, s.bundle, start.build)] == ["start"]
    doc["format"] = library.LEGACY
    assert not sources.choices(saved, s.bundle, start.build)
    assert not sources.playable(s.bundle, run.state | {"tick": 13}, [("move", 1)] * 13)
    assert not sources.playable(s.bundle, run.state, [("move", 3), ("move", False)])
    assert sources.playable(None, {"outcome": "ready"}, [("pulse", 0)] * 6)
    assert not sources.playable(None, {"outcome": "ready"}, [("dash", 85)])


async def test_switching_again_replaces_only_the_undo_slot(kit):
    s = kit
    a, _ = await take(s)
    await s.command(s.secret, change(s))
    first = s.source.frame.sha
    old = s.previous.name
    await s.command(s.secret, {"op": "take", "id": a.reported})
    await s.command(s.secret, {"op": "move", "button": 3})
    await s.command(s.secret, change(s))
    assert old not in s.engine.points and s.previous.first.sha == first
    await s.command(s.secret, change(s, "undo-source"))
    assert s.source.frame.sha == first


async def test_only_compatible_saved_games_and_no_live_room(studio, room):
    initial = studio.source.frame.sha
    with pytest.raises(Refused):
        await studio.command(
            studio.secret,
            {
                "op": "use-save",
                "which": "start",
                "source": initial,
                "version": 0,
                "room": room.access.id,
                "frame": initial,
            },
        )
    assert not studio.previous and room.active and studio.source.frame.sha == initial
