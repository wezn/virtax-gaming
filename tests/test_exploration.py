"""Startrail's first-play mode never prescribes a path or changes a shared starting point."""

import asyncio

import pytest

from serve import games
from serve.admission import Limits, Refused
from serve.bundle import MAX_PLAY, Bundle
from serve.game import ROOT
from serve.preview import Preview
from serve.room import Studio


@pytest.fixture
async def play():
    board = Bundle.read(ROOT / ".build/startrail")
    async with Preview(fast=True, bundle=board, fresh_boards=True) as engine:
        studio = Studio(engine, catalogue=games.Catalogue.load(board, []), limits=Limits(seats=2))
        await studio.boot()
        yield studio
        await studio.end()
        await studio.source.close()
        await engine.discard(studio.begin)
        assert not engine.machines and not engine.points and not engine._undo


def another_board(studio):
    change = games.request(studio.view(None)[0], studio.source.build)
    return change | {"op": "new-board"}


def move(n):
    return {"op": "move", "button": n}


async def test_fresh_layout_only_on_request_and_only_for_the_builtin_game(play):
    before = play.source.frame.sha
    original = play.source.state["variant"]
    assert play.view(None)[0]["game"]["explore"]
    assert "variant" not in play.view(None)[0]["source"]
    stale = another_board(play)
    await play.command(play.secret, move(3))
    with pytest.raises(Refused, match="source changed"):
        await play.command(play.secret, stale)
    assert play.view(None)[0]["can_undo"]
    with pytest.raises(Refused, match="source changed"):
        await play.command(play.secret, {"op": "undo", "version": stale["version"]})
    await play.command(play.secret, {"op": "undo", "version": play.source_version})
    assert not play.view(None)[0]["can_undo"] and play.source.frame.sha == before
    await play.command(play.secret, move(3))
    await play.command(play.secret, {"op": "reset"})
    assert play.source.frame.sha == before
    assert play.source.state["variant"] == original
    await play.command(play.secret, another_board(play))
    assert (original ^ play.source.state["variant"]) & 3
    assert play.source.frame.sha != before
    assert play.source.frame == play.begin.first
    assert len(play.engine.points) == len(play.engine.machines) == 1
    current = another_board(play)
    await play.share("")
    with pytest.raises(Refused, match="End the room"):
        await play.command(play.secret, current)
    await play.end()
    different = next(build for build in play.games.builds if build != play.source.build)
    wrong = games.request(play.view(None)[0], different)
    with pytest.raises(Refused):
        await play.command(play.secret, wrong | {"op": "new-board"})
    await play.command(play.secret, wrong)
    assert play.bundle is None and not play.engine.fresh_boards
    with pytest.raises(Refused):
        await play.command(play.secret, another_board(play))
    await play.command(play.secret, games.request(play.view(None)[0], current["build"]))
    assert play.engine.fresh_boards


async def test_reconsider_a_fork_without_changing_anyone_elses_board(play):
    await play.command(play.secret, move(3))
    await play.share("")
    room = play.room
    start = room.point.first.sha
    a = room.admit(room.invite, None)
    b = room.admit(room.invite, None)
    first, second = room.seats
    assert first.game.frame.sha == second.game.frame.sha == start
    with pytest.raises(Refused, match="Play a move"):
        await play.command(a.ticket, {"op": "undo"})
    await asyncio.gather(play.command(a.ticket, move(2)), play.command(b.ticket, move(4)))
    fork, independent = first.game.frame.sha, second.game.frame.sha
    assert len({start, fork, independent}) == 3
    await play.command(a.ticket, move(3))
    version = a.turn_version
    await play.command(a.ticket, {"op": "undo", "version": version})
    assert first.game.frame.sha == fork
    assert second.game.frame.sha == independent
    with pytest.raises(Refused, match="game changed"):
        await play.command(a.ticket, {"op": "report", "version": version})
    await play.command(a.ticket, {"op": "undo"})
    assert first.game.frame.sha == start and first.game.commands == [("move", 3)]
    assert a.attempts == 2
    for forbidden in ("report", "undo", "retry"):
        with pytest.raises(Refused):
            await play.command(a.ticket, {"op": forbidden})
    await play.command(a.ticket, move(3))
    await play.command(a.ticket, move(4))
    await play.command(a.ticket, {"op": "report"})
    report = room.reports[a.reported]
    assert report.route == (3, 4) and report.point.state["variant"] == play.source.state["variant"]
    with pytest.raises(Refused):
        await play.command(a.ticket, {"op": "undo"})
    await play.command(play.secret, {"op": "take", "id": a.reported})
    assert play.inspection.frame.sha == report.point.first.sha
    with pytest.raises(Refused):
        await play.command(play.secret, {"op": "undo"})
    await play.command(play.secret, move(3))
    assert play.inspection.frame.sha != report.point.first.sha
    await play.command(play.secret, {"op": "undo"})
    assert play.inspection.frame.sha == report.point.first.sha
    await play.command(play.secret, move(1))
    await play.command(play.secret, {"op": "test", "id": a.reported})
    assert report.results["original"]["passed"] and report.screens["original"] == report.point.first
    assert play.source.frame.sha == room.point.first.sha == start and second.game.frame.sha == independent
    await play.command(b.ticket, {"op": "retry"})
    assert second.game.frame.sha == start
    with pytest.raises(Refused):
        await play.command(b.ticket, {"op": "undo"})


async def test_failed_undo_keeps_the_live_route_and_undo_history(play, monkeypatch):
    await play.share("")
    player = play.room.admit(play.room.invite, None)
    seat = play.room.seats[0]
    await play.command(player.ticket, move(3))
    before = (seat.game, player.turn_version, set(play.engine.points))

    async def fail(point):
        raise RuntimeError("Failed to restore move")

    with monkeypatch.context() as m:
        m.setattr(play.engine, "restore", fail)
        with pytest.raises(RuntimeError, match="Failed to restore"):
            await play.command(player.ticket, {"op": "undo"})
    assert (seat.game, player.turn_version, play.engine.points) == before
    await play.command(player.ticket, {"op": "undo"})
    assert seat.game.frame == play.room.point.first and player.turn_version > before[1]
    player.attempts = MAX_PLAY - 1
    await play.command(player.ticket, move(2))
    with pytest.raises(Refused, match="Attempt limit"):
        await play.command(player.ticket, {"op": "undo"})
    await play.command(player.ticket, {"op": "report"})


async def test_tile_controls_follow_the_live_pilot_across_a_blocked_move_and_handoff(play):
    await play.command(play.secret, move(1))  # The edge of the board is impassable.
    assert play.source.public()["pilot"] == (0, 2)
    await play.command(play.secret, move(3))
    await play.share("")
    player = play.room.admit(play.room.invite, None)
    assert play.view(player)[0]["room"]["game"]["pilot"] == (1, 2)
    await play.command(player.ticket, move(1))  # This tile has disappeared.
    await play.command(player.ticket, move(2))
    assert play.view(player)[0]["room"]["game"]["pilot"] == (1, 1)
    await play.command(player.ticket, {"op": "report"})
    await play.command(play.secret, {"op": "take", "id": player.reported})
    assert play.inspection.public()["pilot"] == (1, 1)
    await play.command(play.secret, move(3))
    assert play.inspection.public()["pilot"] == (2, 1)
    await play.command(play.secret, {"op": "undo"})
    assert play.inspection.public()["pilot"] == (1, 1)
    assert play.source.public()["pilot"] == (1, 2)


async def test_fixed_developer_preview_has_no_new_actions(kit):
    kit.games = games.Catalogue.load(kit.bundle, [])
    assert "explore" not in kit.view(None)[0]["game"]
    assert "pilot" not in kit.source.public()
    with pytest.raises(Refused):
        await kit.command(kit.secret, another_board(kit))
    await kit.share("")
    player = kit.room.admit(kit.room.invite, None)
    await kit.command(player.ticket, move(3))
    with pytest.raises(Refused, match="Unknown player action"):
        await kit.command(player.ticket, {"op": "undo"})
    assert not kit.engine._undo


@pytest.mark.parametrize("layout", range(4))
async def test_each_star_layout_has_more_than_one_winning_opening(layout):
    # Only use the three guaranteed lanes so the random outer holes cannot
    # make either opening impossible. These routes stay in the tests.
    board = Bundle.read(ROOT / ".build/startrail")
    first = 2 if layout & 1 else 4
    last = 2 if layout & 2 else 4
    finishes = set()
    async with Preview(fast=True, bundle=board, fresh_boards=True) as engine:
        for opening in ((first, 3), (3, first)):
            game = await engine.start(variant=layout)
            for button in (*opening, 3, 6 - first, 3, 3, last, 3, 3, 6 - last):
                await game.act("move", button)
            assert game.state["outcome"] == "won" and game.state["score"] == 3
            assert game.public()["pilot"] == (6, 2)
            finishes.add(game.frame.sha)
            earlier = await engine.undo_move(game)
            assert earlier.state["outcome"] == "ready" and earlier.state["score"] == 3
            await earlier.act("move", 6 - last)
            assert earlier.frame == game.frame
            await earlier.close()
            await game.close()
            assert not engine.points and not engine._undo
    assert len(finishes) == 2
