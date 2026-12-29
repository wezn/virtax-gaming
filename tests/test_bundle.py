import json
from pathlib import Path

import pytest

from serve import cases
from serve.bundle import Bundle
from serve.game import ROOT
from serve.preview import Preview
from serve.room import Refused, Studio

GAME = ROOT / ".build/startrail"


@pytest.fixture
async def kit():
    pack = Bundle.read(GAME)
    async with Preview(fast=True, bundle=pack) as e:
        s = Studio(e)
        await s.boot()
        yield s
        await s.end()
        await s.source.close()
        await e.discard(s.begin)
        assert not e.machines and not e.points


async def test_sample_is_winnable(kit):
    for button in [3, 4, 3, 2, 3, 3, 4, 3, 3, 2]:
        await kit.command(kit.secret, {"op": "move", "button": button})
    s = kit.source.state
    assert s["outcome"] == "won" and s["tick"] == 10 and s["score"] == 3
    for action in [{"op": "share"}, {"op": "move", "button": 1}]:
        with pytest.raises(Refused):
            await kit.command(kit.secret, action)
    await kit.command(kit.secret, {"op": "reset"})
    assert kit.source.frame.sha == kit.begin.first.sha


async def test_sdk_return_and_replay(kit):
    await kit.command(kit.secret, {"op": "move", "button": 3})
    await kit.command(kit.secret, {"op": "share"})
    room = kit.room
    p = room.admit(room.invite, None)
    assert "portal" in room.prompt
    assert "root" not in kit.view(p)[0]["game"]
    for payload in [
        {"op": "dash", "power": 85},
        {"op": "report"},
        {"op": "move", "button": 5},
        {"op": "move", "button": True},
    ]:
        with pytest.raises(Refused):
            await kit.command(p.ticket, payload)
    await kit.command(p.ticket, {"op": "move", "button": 4})
    await kit.command(p.ticket, {"op": "retry"})
    assert room.seats[0].game.frame.sha == room.point.first.sha
    for k in [4, 3, 2, 3]:
        await kit.command(p.ticket, {"op": "move", "button": k})
    await kit.command(p.ticket, {"op": "report"})
    report = room.reports[p.reported]
    assert report.route == (4, 3, 2, 3)
    trace = cases.trace(room.point, report.point)
    assert len(trace["steps"]) == 4 and trace["steps"][0] == {"at": 1, "button": 4}
    await kit.command(kit.secret, {"op": "take", "id": p.reported})
    show = {"op": "present", "id": p.reported, "view": "run"}
    await kit.command(kit.secret, show)
    await kit.command(kit.secret, {"op": "move", "button": 3})
    advanced = kit.inspection.frame.sha
    assert advanced != report.point.first.sha != kit.source.frame.sha
    assert kit.wall()[1] == {8: report.point.first, 4: kit.inspection.frame}
    await kit.command(kit.secret, {"op": "test", "id": p.reported})
    assert report.results["original"]["passed"]
    assert report.screens["original"].sha == report.point.first.sha
    assert kit.inspection.frame.sha == advanced
    state, frames = kit.wall()
    assert state["review"]["moves"] == 4 and state["review"]["right"]["passed"]
    assert frames == {8: report.point.first, 5: report.screens["original"]}
    with pytest.raises(Refused):
        await kit.command(kit.secret, show | {"view": "tide"})
    await kit.command(kit.secret, {"op": "take", "id": p.reported})
    assert "review" not in kit.wall()[0]
    with pytest.raises(Refused):
        await kit.command(kit.secret, {"op": "control", "id": p.reported})


async def test_custom_game_limits(kit):
    for _ in range(12):
        await kit.command(kit.secret, {"op": "move", "button": 1})
    with pytest.raises(Refused):
        await kit.command(kit.secret, {"op": "move", "button": 1})
    await kit.command(kit.secret, {"op": "share"})
    p = kit.room.admit(kit.room.invite, None)
    for attempt in range(2):
        if attempt:
            await kit.command(p.ticket, {"op": "retry"})
        for _ in range(16):
            await kit.command(p.ticket, {"op": "move", "button": 1})
        with pytest.raises(Refused):
            await kit.command(p.ticket, {"op": "move", "button": 1})
    with pytest.raises(Refused):
        await kit.command(p.ticket, {"op": "retry"})
    await kit.command(p.ticket, {"op": "report"})


def test_only_regular_assets_and_declared_controls(tmp_path: Path):
    data = json.loads((GAME / "moment.json").read_text())
    binary = tmp_path / "game"
    binary.write_text("example")
    binary.chmod(0o700)
    (tmp_path / "board.frag").symlink_to(GAME / "board.frag")
    manifest = tmp_path / "moment.json"
    for fields in [
        {},
        {"assets": ["../assets"]},
        {"assets": ["reply"]},
        {"assets": ["game"]},
        {"title": "x" * 50},
        {"controls": []},
        {"controls": ["Go", "GO"]},
        {"controls": ["a"] * 7},
    ]:
        manifest.write_text(json.dumps(data | fields))
        with pytest.raises(ValueError):
            Bundle.read(tmp_path)
    manifest.write_text(json.dumps(data | {"assets": []}))
    assert Bundle.read(tmp_path).files == ("game", "moment.json")
