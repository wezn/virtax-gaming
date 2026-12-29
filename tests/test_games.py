"""Only approved builds can start. Replacing an idle source must preserve the studio itself."""

import asyncio
import json
import shutil
from types import SimpleNamespace

import pytest

from deploy.launcher import invoke, profile
from serve import games, lobby
from serve.admission import Refused
from serve.bundle import Bundle
from serve.game import ROOT, build_id

BOARD = ROOT / ".build/startrail"


@pytest.mark.parametrize(
    ("state", "reason"),
    [
        ({"stage": "boot"}, "starting"),
        ({"stage": "capture", "games": [{"build": "abcd0000"}]}, "starting"),
        ({"stage": "error"}, "failed to start"),
        ({"stage": "ready", "room": {"active": True}}, "End the room"),
        ({"archived": True}, "saved review"),
    ],
)
def test_cli_distinguishes_startup_from_a_held_game(state, reason):
    with pytest.raises(ValueError, match=reason):
        games.choices(state)
    with pytest.raises(ValueError, match=reason):
        games.request(state, "abcd0000")


def selection(studio, prefix=None):
    state = studio.view(None)[0]
    if not prefix:
        prefix = next(g["build"] for g in state["games"] if g["build"] != state["selected"])
    return games.request(state, prefix[:12])


async def test_change_games_without_replacing_obs_or_lobby(studio):
    studio.games = games.Catalogue.load(None, [])
    lobby.control(studio, {"action": "open"})
    original = studio.source
    before = studio.view(None)[0]
    secrets = (studio.secret, studio.wall_key, studio.lobby.token)
    assert before["selected"] == original.build
    assert len(before["games"]) == 2 and str(ROOT) not in json.dumps(before["games"])
    assert "games" not in studio.wall()[0]
    choice = selection(studio)
    await studio.command(studio.secret, choice)
    assert studio.bundle == studio.engine.bundle == Bundle.read(BOARD)
    assert original.dead and studio.begin.build == studio.source.build == choice["build"]
    assert studio.wall()[0]["game"]["title"] == "Startrail"
    assert (studio.secret, studio.wall_key, studio.lobby.token) == secrets
    assert len(studio.engine.machines) == len(studio.engine.points) == 1
    with pytest.raises(Refused, match="source changed"):
        await studio.command(studio.secret, {"op": "share", "version": before["source_version"]})
    await studio.command(studio.secret, {"op": "move", "button": 3})
    await studio.command(studio.secret, {"op": "reset"})
    assert studio.source.frame == studio.begin.first
    back = selection(studio)
    await studio.share("")
    player = studio.room.admit(studio.room.invite, None)
    assert "games" not in studio.view(player)[0]
    assert "selected" not in studio.view(player)[0]
    with pytest.raises(Refused):
        await studio.command(player.ticket, back)
    with pytest.raises(Refused, match="End the room"):
        await studio.command(studio.secret, back)
    await studio.command(player.ticket, {"op": "move", "button": 3})
    await studio.end()
    await studio.command(studio.secret, selection(studio))
    assert studio.bundle is studio.engine.bundle is None
    assert studio.source.frame == original.frame
    await studio.command(studio.secret, {"op": "pulse"})
    assert len(studio.engine.machines) == len(studio.engine.points) == 1


async def test_unapproved_paths_stale_confirmations_and_changed_builds(studio, tmp_path):
    extra = tmp_path / "private-game"
    shutil.copytree(BOARD, extra)
    manifest = extra / "moment.json"
    manifest.write_text(manifest.read_text().replace("Startrail", "Custom build"))
    studio.games = games.Catalogue.load(None, [extra, BOARD, extra])
    assert len(studio.games.builds) == 3
    choice = selection(studio, build_id(Bundle.read(extra)))
    with pytest.raises(Refused, match="from this studio"):
        await studio.command(studio.secret, choice | {"build": str(extra)})
    with pytest.raises(Refused, match="already open"):
        await studio.command(studio.secret, choice | {"build": studio.source.build})
    with pytest.raises(ValueError, match="eight"):
        games.request(studio.view(None)[0], "12")
    await studio.command(studio.secret, {"op": "pulse"})
    with pytest.raises(Refused, match="source changed"):
        await studio.command(studio.secret, choice)
    fresh = selection(studio, choice["build"])
    (extra / "board.frag").write_text("Changed since startup")
    with pytest.raises(Refused, match="changed on disk"):
        await studio.command(studio.secret, fresh)
    assert not studio.bundle and len(studio.engine.machines) == 1


@pytest.mark.parametrize("fail", ["start", "capture", "cancel"])
async def test_old_source_is_playable_after_interrupted_launch(studio, monkeypatch, fail):
    studio.games = games.Catalogue.load(None, [])
    original = studio.source
    previous = studio.previous = await original.capture()
    before = (set(studio.engine.points), set(studio.engine.machines))
    launched = asyncio.Event()
    release = asyncio.Event()

    async def hold(*args):
        launched.set()
        await release.wait()
        raise RuntimeError("Simulated worker refusal")

    with monkeypatch.context() as m:
        m.setattr(studio.engine, "start" if fail == "start" else "capture", hold)
        swap = asyncio.create_task(studio.command(studio.secret, selection(studio)))
        await asyncio.wait_for(launched.wait(), 10)
        wall, frames = studio.wall()
        assert wall["game"] is None and frames[0] == original.frame
        with pytest.raises(Refused, match="busy"):
            await studio.command(studio.secret, {"op": "share"})
        if fail == "cancel":
            swap.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError if fail == "cancel" else RuntimeError):
            await swap
    assert not studio.busy and studio.source is original and studio.previous is previous
    assert studio.engine.bundle is studio.bundle is None
    assert before == (set(studio.engine.points), set(studio.engine.machines))
    await studio.command(studio.secret, {"op": "pulse"})
    await studio.command(studio.secret, selection(studio))
    assert studio.previous is None and previous.name not in studio.engine.points


def test_recovery_uses_only_the_original_profile_and_explicit_switch():
    catalogue = games.Catalogue.load(None, [])
    board = Bundle.read(BOARD)
    meta = {"point": {"build": build_id(board)}}
    snapshot = SimpleNamespace(meta=meta)
    assert catalogue.initial(snapshot) is None
    meta["switched_from"] = catalogue.default
    assert catalogue.initial(snapshot) == board
    meta["point"]["build"] = "f" * 64
    with pytest.raises(ValueError, match="unavailable"):
        catalogue.initial(snapshot)


def test_profiles_may_supply_absolute_extra_builds_and_old_profiles_still_load(tmp_path):
    config = tmp_path / "studio.toml"
    lines = (ROOT / "deploy/studio.toml").read_text().splitlines()
    old = "\n".join(line for line in lines if not line.startswith("extra_games"))
    config.write_text(old)
    assert "extra_games" not in profile(config)
    for value in ('"string"', '["relative"]', "[123]"):
        config.write_text(old + "\nextra_games = " + value)
        with pytest.raises(ValueError):
            profile(config)
    config.write_text(old + "\nextra_games = " + json.dumps([str(BOARD)]))
    flags, _ = invoke(tmp_path, ROOT, ["preflight"])
    assert flags[flags.index("--also-game") + 1] == str(BOARD)
