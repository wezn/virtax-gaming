"""The creator chooses the executable. No browser or test document can supply one."""

import hashlib
import json
import os
import subprocess
import xml.etree.ElementTree as ET
from copy import deepcopy
from dataclasses import replace

import pytest
from aiohttp.test_utils import TestClient, TestServer
from PIL import Image

from serve import ci, replay
from serve.bundle import Bundle, check_reply, variant_args
from serve.game import PPM_HEADER, ROOT, Game
from serve.http import Gateway
from serve.preview import Preview
from serve.room import Studio
from serve.verification import certify, route

BUILD = ROOT / ".build/startrail"
SAMPLE = ROOT / "examples/startrail/tests/center.json"


@pytest.fixture
def game():
    return Bundle.read(BUILD)


def test_variant_protocol(game):
    for variant in (-1, True, 1.1, "1", 1 << 32, [], {}):
        with pytest.raises(ValueError):
            variant_args(game, variant)
    assert variant_args(game, 0) == ["--variant", "0"]
    with pytest.raises(ValueError):
        variant_args(replace(game, replay=None), 1)
    for value in ("", "0", "1,2,5", "1,2;3", "2," * 18 + "2", "1, 3"):
        with pytest.raises(ValueError):
            route(value, game)
    assert route("1,3,4", game) == (1, 3, 4)
    state = {"tick": 1, "field": "0" * 16, "score": 3, "outcome": "won", "variant": 5}
    check_reply(game, state, 1, {"variant": 5})
    for change in (
        {"tick": True},
        {"score": 1 << 31},
        {"variant": 1},
        {"field": ""},
        {"outcome": "failed"},
    ):
        with pytest.raises(RuntimeError):
            check_reply(game, state | change, 1, {"variant": 5})


def test_portable_fixture_is_data_only(game, tmp_path):
    case = replay.read(SAMPLE, game)
    for invalid in [
        {"program": "./game"},
        {"format": "other"},
        {"controls": ["other"]},
        {"setup": [1] * 13},
        {"setup": [True]},
        {"steps": []},
        {"steps": [{"at": 1, "button": 2}] * 17},
        {"variant": True},
        {"variant": -1},
        {"variant": 1 << 32},
        {"variant": None},
        {"expect": {}},
        {"expect": {"score": False}},
        {"expect": {"outcome": "blocked"}},
        {"expect": {"command": "game"}},
        {"expect": {"field": "x" * 16}},
        {"title": "Different"},
        {"game_sha256": 2},
        {"pixels": None},
        {"observed": {}},
        {"start": case["start"] | {"tick": True}},
        {"start": case["start"] | {"outcome": "over"}},
    ]:
        with pytest.raises(ValueError):
            replay.validate(game, case | invalid)
    for bad in [{"at": True}, {"button": True}, {"at": 2}, {"button": 9}, {"extra": 1}]:
        trial = deepcopy(case)
        trial["steps"][0].update(bad)
        with pytest.raises(ValueError):
            replay.validate(game, trial)
    with pytest.raises(ValueError, match="variant-v1"):
        replay.validate(replace(game, replay=None), case)
    duplicated = tmp_path / "test.json"
    duplicated.write_text(SAMPLE.read_text().replace('"variant":', '"variant":2,"variant":'))
    with pytest.raises(ValueError, match="Duplicate"):
        replay.read(duplicated, game)


async def test_fresh_launch_checks_state_and_optional_pixels(game):
    case = replay.read(SAMPLE, game)
    async with Preview(bundle=game, fast=True) as engine:
        result = await replay.run(engine, case)
        assert result["passed"] and result["tested"] == 4 and not engine.machines
        altered = case | {"pixels": {"start": "0" * 64, "observed": "1" * 64}}
        strict = await replay.run(engine, altered, strict_pixels=True)
        assert not strict["passed"] and strict["mismatches"] == ["start_pixels", "return_pixels"]
        assert (await replay.run(engine, altered))["passed"]
        mismatch = await replay.run(engine, case | {"expect": {"score": 0}})
        assert not mismatch["passed"] and mismatch["mismatches"] == ["score"]
        with pytest.raises(RuntimeError, match="Starting position drift"):
            await replay.run(engine, case | {"start": case["start"] | {"field": "0" * 16}})
        assert not engine.machines and not engine.points


async def test_verify_a_nondefault_variant_and_fork(game, tmp_path):
    async with Preview(bundle=game, fast=True) as engine:
        source = await engine.start(variant=2**32 - 1)
        await source.act("move", 3)
        point = await source.capture()
        other = await engine.restore(point)
        assert other.state["variant"] == 2**32 - 1
        assert other.frame.sha == point.first.sha
        assert other.state["nonce"] != source.state["nonce"]
        await other.close()
        await source.close()
        await engine.discard(point)
        screens = tmp_path / "screens"
        report, case = await certify(engine, (3,), (2, 3, 4, 3), screens=screens, require_change=True)
        assert report["source_unchanged"] and report["snapshot_replay"]
        assert report["passed"] and report["visible_change"]
        assert set(report["screens"]) == {
            "start.png",
            "returned.png",
            "continued.png",
            *(f"button-{i}.png" for i in range(1, 5)),
            *(f"move-{i:02}.png" for i in range(1, 5)),
        }
        for name, sha in report["screens"].items():
            with Image.open(screens / name) as image:
                assert image.format == "PNG" and image.size == (1280, 720)
                assert hashlib.sha256(PPM_HEADER + image.convert("RGB").tobytes()).hexdigest() == sha
        assert report["screens"]["start.png"] == report["start"]
        assert report["screens"]["returned.png"] == report["screens"]["move-04.png"] == report["returned"]
        with pytest.raises(FileExistsError):
            await certify(engine, screens=screens)
        assert report["fresh_boot"]["frame_equal"] and report["continued"]
        assert [b["button"] for b in report["buttons"]] == [1, 2, 3, 4]
        assert case["setup"] == [3] and case["expect"]["score"] == 1
        assert not engine.points and not engine.machines


async def test_frozen_display_can_replay_but_fails_the_visible_change_check(game, monkeypatch):
    original = Game.refresh
    frozen = None

    async def stalled(self, **kwargs):
        nonlocal frozen
        raw = await original(self, **kwargs)
        frozen = frozen or self.frame
        self.frame = frozen
        return raw

    monkeypatch.setattr(Game, "refresh", stalled)
    window = replace(game, window="native", replay=None, turn_limit=None)
    async with Preview(bundle=window, fast=True) as engine:
        report, case = await certify(engine, moves=(3, 4), require_change=True)
        assert report["snapshot_replay"] and report["source_unchanged"]
        assert not report["visible_change"] and not report["passed"] and case is None
        assert "No probe" in report["warning"] and "screens" not in report
        assert not engine.points and not engine.machines


async def test_only_creator_downloads_the_replay(game):
    async with Preview(bundle=game, fast=True) as engine:
        s = Studio(engine)
        await s.boot()
        await s.command(s.secret, {"op": "move", "button": 3})
        await s.command(s.secret, {"op": "share"})
        player = s.room.admit(s.room.invite, None)
        await s.command(player.ticket, {"op": "move", "button": 4})
        await s.command(player.ticket, {"op": "report", "note": "Private test note"})

        def auth(token):
            return {"Authorization": "Bearer " + token}

        for alone in (False, True):
            gateway = Gateway(s, origins=set(), viewer_only=alone)
            async with TestClient(TestServer(gateway.app)) as http:
                gateway.origins.add(str(http.make_url("/")).rstrip("/"))
                path = "/api/replay/" + player.reported
                if alone:
                    assert (await http.get(path, headers=auth(s.secret))).status == 404
                else:
                    assert (await http.get(path, headers=auth(player.ticket))).status == 403
                    response = await http.get(path, headers=auth(s.secret))
                    assert response.status == 200
                    data = await response.json()
                    replay.validate(game, data)
                    for private in (
                        s.secret,
                        player.ticket,
                        s.wall_key,
                        player.reported,
                        "Private test note",
                        "nonce",
                    ):
                        assert private not in await response.text()
        for visible in (s.view(None), s.view(player), s.wall()):
            assert '"variant":' not in json.dumps(visible[0])
        await s.end()


def test_suite_json_and_junit(game, tmp_path):
    suite = tmp_path / "suite"
    suite.mkdir()
    example = replay.read(SAMPLE, game)
    case = suite / "a & b.json"
    case.write_text(json.dumps(example))
    output = tmp_path / "tests.xml"

    def run(expected):
        trial = subprocess.run(
            [ROOT / "ptm", "suite", suite.name, "--preview", "--game", BUILD, "--junit", output.name],
            cwd=tmp_path,
            env={**os.environ, "QUAY_FAST": "1"},
            timeout=60,
            text=True,
            capture_output=True,
        )
        assert trial.returncode == expected, trial.stderr
        return json.loads(trial.stdout), ET.parse(output).getroot()

    first, report = run(0)
    assert first["passed"] == 1 and not first["failed"]
    assert report.find("testcase").attrib["name"] == case.name
    (suite / "failing.json").write_text(json.dumps(example | {"expect": {"score": 100}}))
    second, report = run(1)
    assert second["failed"] == 1 and report.get("failures") == "1"
    assert report.find(".//failure").get("message") == "Mismatch in score"
    (suite / "malformed.json").write_text("{}")
    third, report = run(2)
    assert third["passed"] == third["failed"] == third["errors"] == 1
    assert (report.get("tests"), report.get("errors")) == ("3", "1")
    assert output.stat().st_mode & 0o077 == 0


def test_empty_and_ambiguous_suites_are_refused(tmp_path):
    with pytest.raises(ValueError):
        ci.files(tmp_path)
    link = tmp_path / "linked.json"
    link.symlink_to(SAMPLE)
    with pytest.raises(ValueError):
        ci.files(tmp_path)
    link.unlink()
    for n in range(ci.MAX_CASES + 1):
        (tmp_path / f"{n}.json").touch()
    with pytest.raises(ValueError):
        ci.files(tmp_path)
