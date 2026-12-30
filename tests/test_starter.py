"""A starter can be built and tested outside the checkout, including with a custom title."""

import asyncio
import json
import os
import shlex
import subprocess
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from serve import replay, starter
from serve.bundle import Bundle, check_reply
from serve.game import ROOT
from serve.preview import Preview


@pytest.mark.parametrize("example", starter.EXAMPLES)
def test_standalone_project_with_real_replay_and_custom_title(tmp_path, example):
    env = dict(os.environ, PTM_STATE_DIR=str(tmp_path / "private"))
    title = 'Côte "West" $(touch BAD) #1'
    directory = tmp_path / "New board"
    output = subprocess.check_output(
        [ROOT / "ptm", "new-game", directory.name, "--example", example, "--title", title],
        cwd=tmp_path,
        text=True,
        env=env,
    )
    assert not (tmp_path / "private").exists()
    assert not any(p.is_symlink() for p in directory.rglob("*"))
    assert not any(
        title in p.read_text() for p in directory.rglob("*") if p.is_file() and p.suffix != ".json"
    )
    _, check, preview = output.strip().splitlines()
    assert shlex.split(preview) == [str(ROOT / "ptm"), "preview", "--game", str(directory / "build")]
    subprocess.run(shlex.split(check), check=True, timeout=60, cwd=tmp_path, env=env)
    assert not (directory / "BAD").exists()
    build = Bundle.read(directory / "build")
    assert build.title == title and build.replay
    (sample,) = (directory / "tests").glob("*.json")
    assert replay.read(sample, build)["title"] == title
    (case,) = ET.parse(directory / "build/tests.xml").iter("testcase")
    assert case.find("failure") is None and case.find("error") is None
    assert (directory / "runtime/moment.h").read_bytes() == (ROOT / "sdk/moment.h").read_bytes()
    for name in ("LICENSE", "NOTICE"):
        assert (directory / name).read_bytes() == (ROOT / name).read_bytes()


def test_refuse_existing_directory_links_and_bad_options(tmp_path):
    path = tmp_path / "game"
    for title in ("", "\n", "a" * 43, "bad\tlabel", "\x1b[31m"):
        with pytest.raises(ValueError, match="printable"):
            starter.create(path, "signal-cove", title)
    with pytest.raises(ValueError):
        starter.create(path, "../startrail")
    with pytest.raises(ValueError, match="parent"):
        starter.create(path / "missing", "startrail")
    assert not path.exists()
    target = tmp_path / "existing"
    path.symlink_to(target)
    with pytest.raises(ValueError, match="never overwritten"):
        starter.create(path, "startrail")
    assert not target.exists()
    target.mkdir()
    with pytest.raises(ValueError, match="never overwritten"):
        starter.create(target, "signal-cove")
    assert not list(target.iterdir())
    (target / "game.c").write_text("original")
    for dest in (path, target, target / "game.c"):
        with pytest.raises(ValueError, match="never overwritten"):
            starter.create(dest, "startrail")
    assert (target / "game.c").read_text() == "original" and path.is_symlink()


def test_optional_turn_limit_must_match_the_native_game():
    manifest = json.loads((ROOT / "examples/signal-cove/moment.json").read_bytes())
    for turns in (0, -1, "5", 5.0, True, 1 << 31):
        with pytest.raises(ValueError, match="turn_limit"):
            Bundle.description(ROOT, manifest | {"turn_limit": turns})
    game = Bundle.description(ROOT, manifest)
    assert game.public()["turn_limit"] == 5
    data = {"variant": 0, "tick": 5, "score": 3, "field": "0" * 16, "outcome": "won"}
    check_reply(game, data, 5, None)
    check_reply(game, data | {"outcome": "over"}, 5, None)
    with pytest.raises(RuntimeError, match="turn_limit"):
        check_reply(game, data | {"outcome": "ready"}, 5, None)
    with pytest.raises(RuntimeError, match="turn_limit"):
        check_reply(game, data | {"tick": 6}, 6, None)


def test_error_or_simultaneous_creation_never_mixes_projects(tmp_path, monkeypatch):
    path = tmp_path / "new"
    with monkeypatch.context() as context:

        def offline(*_):
            raise OSError("Disk unavailable")

        context.setattr(Path, "rename", offline)
        with pytest.raises(OSError, match="Disk unavailable"):
            starter.create(path, "signal-cove")
    assert not list(tmp_path.iterdir())

    def create(example):
        try:
            return starter.create(path, example).title
        except (ValueError, FileExistsError):
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        winners = list(filter(None, pool.map(create, starter.EXAMPLES)))
    assert winners == [json.loads((path / "moment.json").read_text())["title"]]
    assert list(tmp_path.iterdir()) == [path]


async def test_every_signal_cove_puzzle_is_solvable_and_charges_run_out(tmp_path):
    project = tmp_path / "signals"
    starter.create(project, "signal-cove")
    await asyncio.to_thread(subprocess.run, ["make", "-C", project], check=True, timeout=30)
    async with Preview(fast=True, bundle=Bundle.read(project / "build")) as engine:
        for variant, route in enumerate(((1, 2, 3), (1, 3), (1, 2), (2, 3))):
            game = await engine.start(variant=variant)
            try:
                frames = {game.frame.sha}
                for button in route:
                    assert game.state["outcome"] == "ready"
                    await game.act("move", button, stream=False)
                    assert game.frame.sha not in frames
                    frames.add(game.frame.sha)
                assert game.state["outcome"] == "won" and game.state["score"] == 3
            finally:
                await game.close()
        for route, outcome in (((1, 1, 1, 1, 1), "over"), ((3, 3, 1, 2, 3), "won")):
            game = await engine.start(variant=0)
            try:
                for button in route:
                    await game.act("move", button, stream=False)
                assert game.state["outcome"] == outcome
            finally:
                await game.close()
