"""Fresh replay in the private studio must never replace the stream's game."""

import asyncio
import json
import shutil
from xml.etree import ElementTree as ET

import pytest
from test_http import auth, client
from test_results import save_request, send
from test_room import reject

from serve import checks, ci, games, results
from serve.bundle import Bundle
from serve.game import ROOT, build_id
from serve.sizing import InsufficientCapacity

BOARD = ROOT / ".build/startrail"


@pytest.fixture(autouse=True)
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(results, "FOLDER", tmp_path / "results")


def request(studio, key, **extra):
    return {
        "op": "run-tests",
        "id": key,
        "build": studio.source.build,
        "version": studio.source_version,
        **extra,
    }


async def save(studio, *moves):
    await studio.share("Private prompt")
    room = studio.room
    for value in moves:
        if studio.bundle:
            p = room.admit(room.invite, None)
            await studio.command(p.ticket, {"op": "move", "button": value})
            await studio.command(p.ticket, {"op": "report", "note": "Private feedback"})
        else:
            await send(studio, value, "Private feedback")
    saved = await studio.command(studio.secret, save_request(room))
    await studio.end()
    return saved["id"]


def resources(studio):
    return set(studio.engine.machines), set(studio.engine.points), studio.wall(), studio.source_version


async def test_studio_run_uses_distinct_cases_and_junit_is_creator_only(studio):
    studio.games = games.Catalogue.load(None, [])
    key = await save(studio, 85, 85, 55)
    before = resources(studio)
    headers = auth(studio.secret)
    body = request(studio, key)
    async with client(studio, private=True) as local, client(studio) as public:
        path = "/api/results/" + key
        detail = await (await local.get(path, headers=headers)).json()
        assert detail["builds"] == [body["build"]] and not detail["supports_pixels"]
        assert (await public.post("/api/action", json=body, headers=headers)).status == 403
        headers["Idempotency-Key"] = "a" * 32
        reply = await (await local.post("/api/action", json=body, headers=headers)).json()
        assert reply["ok"]
        retry = await (await local.post("/api/action", json=body, headers=headers)).json()
        assert retry == reply
        run = studio.view(None)[0]["check_run"]
        assert run["id"] == reply["id"] and run["status"] == "passed" and run["passed"] == 2
        assert all(c["result"]["patched"]["blocked"] == 19 for c in run["cases"])
        assert resources(studio) == before and "check_run" not in studio.wall()[0]
        xml = f"/api/checks/{run['id']}/junit"
        assert (await public.get(xml, headers=headers)).status == 404
        assert (await local.get(xml, headers=auth(studio.wall_key))).status == 401
        assert (await local.get("/api/checks/old/junit", headers=headers)).status == 404
        response = await local.get(xml, headers=headers)
        assert response.content_type == "application/xml"
        assert response.headers["Cache-Control"] == "no-store"
        raw = await response.read()
        root = ET.fromstring(raw)
        assert [n.get("name") for n in root.findall("testcase")] == [
            "neon-quay-01.json",
            "neon-quay-02.json",
        ]
        for sensitive in (key, studio.secret, studio.source.name, "Private feedback", "Private prompt"):
            assert sensitive.encode() not in raw
        await studio.share("")
        p = studio.room.admit(studio.room.invite, None)
        assert (await local.get(xml, headers=auth(p.ticket))).status == 403
        assert "check_run" not in studio.view(p)[0]
        assert "check_run" not in studio.view(None)[0]
        with reject(409):
            await studio.command(studio.secret, body)
        with reject(400):
            await studio.command(p.ticket, body)
        await studio.end()
        await studio.command(studio.secret, {"op": "forget-results", "id": key, "confirm": key})
        assert (await local.get(xml, headers=headers)).status == 404


async def test_another_build_can_be_tested_without_changing_source_or_lobby(studio, kit, tmp_path):
    key = await save(kit, 2, 3)
    alternative = tmp_path / "new-build"
    shutil.copytree(BOARD, alternative)
    manifest = alternative / "moment.json"
    manifest.write_text(manifest.read_text() + "\n")
    other = build_id(Bundle.read(alternative))
    studio.games = games.Catalogue.load(None, [alternative])
    await studio.command(studio.secret, {"op": "lobby", "action": "open"})
    lobby = studio.lobby
    before = resources(studio)
    record = results.read(key)
    assert checks.choices(studio, record) == [kit.source.build, other]
    assert checks.choices(kit, record) == [kit.source.build]
    body = request(studio, key, candidate=other, strict_pixels=True)
    await studio.command(studio.secret, body)
    run = studio.check_run
    assert run["status"] == "passed" and run["build"] == other and run["recorded"] == kit.source.build
    assert all(not c["result"]["same_build"] and c["result"]["frame_equal"] for c in run["cases"])
    assert resources(studio) == before and studio.engine.bundle is None and lobby is studio.lobby
    manifest.write_text(manifest.read_text() + "\n")
    with reject(409):
        await studio.command(studio.secret, body)
    assert studio.check_run is run
    await studio.command(studio.secret, {"op": "pulse"})
    change = games.request(studio.view(None)[0], kit.source.build[:16])
    await studio.command(studio.secret, change)
    assert studio.check_run is None
    with reject(409):
        await studio.command(studio.secret, body)


async def test_unknown_incompatible_stale_or_damaged_input_never_allocates_guests(studio):
    studio.games = games.Catalogue.load(None, [])
    key = await save(studio, 55)
    before = resources(studio)
    for invalid, code in [
        ({"candidate": "untrusted-path"}, 409),
        ({"candidate": build_id(Bundle.read(BOARD))}, 409),
        ({"candidate": []}, 409),
        ({"id": "bad"}, 404),
        ({"build": "older"}, 409),
        ({"version": True}, 409),
        ({"strict_pixels": 1}, 400),
        ({"strict_pixels": True}, 400),
    ]:
        with reject(code):
            await studio.command(studio.secret, request(studio, key) | invalid)
    results.path_for(key).write_bytes(b"{")
    with reject(404):
        await studio.command(studio.secret, request(studio, key))
    assert not studio.check_run and resources(studio) == before


async def test_private_run_refuses_insufficient_capacity_before_starting(studio, monkeypatch):
    key = await save(studio, 65)
    before = resources(studio)

    async def full(seats, *, captures):
        assert (seats, captures) == (2, 1)
        raise InsufficientCapacity("Unavailable")

    with monkeypatch.context() as m:
        m.setattr(studio.engine, "hardware", True)
        m.setattr(studio.engine, "check_room", full, raising=False)
        with reject(503):
            await studio.command(studio.secret, request(studio, key))
    assert not studio.check_run and resources(studio) == before


async def test_kit_visual_and_game_failures_are_distinct_from_worker_errors(kit):
    key = await save(kit, 1, 3)
    data = results.read(key)["data"]
    case = data["reports"][0]["fixture"]
    case["pixels"]["observed"] = "0" * 64
    different = results.save(data)
    await kit.command(kit.secret, request(kit, different))
    assert kit.check_run["passed"] == 2
    await kit.command(kit.secret, request(kit, different, strict_pixels=True))
    run = kit.check_run
    assert run["failed"] == 1 and run["passed"] == 1 and run["status"] == "failed"
    assert "return_pixels" in ET.fromstring(checks.junit(kit, run["id"])).find(".//failure").text
    case["expect"]["score"] += 10
    broken = results.save(data)
    await kit.command(kit.secret, request(kit, broken))
    assert kit.check_run["cases"][0]["result"]["mismatches"] == ["score"]
    with reject(404):
        checks.junit(kit, run["id"])


@pytest.mark.parametrize("cancel", [False, True])
async def test_interrupting_fresh_games_leaves_only_the_source(studio, kit, monkeypatch, cancel):
    key = await save(kit, 1, 2)
    studio.games = games.Catalogue.load(None, [])
    before = resources(studio)
    inside, resume = asyncio.Event(), asyncio.Event()
    original = ci.evaluate

    async def hold(engine, case, **kwargs):
        assert engine.bundle == kit.bundle
        if cancel:
            await engine.start()
        inside.set()
        await resume.wait()
        return await original(engine, case, **kwargs)

    monkeypatch.setattr(ci, "evaluate", hold)
    body = request(studio, key, candidate=kit.source.build)
    task = asyncio.create_task(studio.command(studio.secret, body))
    await asyncio.wait_for(inside.wait(), 8)
    run = studio.check_run
    assert run["status"] == "running" and "check_run" not in studio.wall()[0]
    for action in ({"op": "reset"}, {"op": "share"}, body, {"op": "stop-tests", "id": "old"}):
        with reject(409):
            await studio.command(studio.secret, action)
    with reject(404):
        checks.junit(studio, run["id"])
    if cancel:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        await studio.command(studio.secret, {"op": "stop-tests", "id": run["id"]})
        assert run["status"] == "stopping"
        resume.set()
        await task
    assert run["status"] == "stopped" and run["passed"] == (0 if cancel else 1)
    assert not studio.busy and resources(studio) == before and studio.engine.bundle is None
    with reject(404):
        checks.junit(studio, run["id"])
    await studio.command(studio.secret, {"op": "pulse"})


async def test_lost_cleanup_response_is_retried_without_disclosing_the_worker_error(studio, monkeypatch):
    key = await save(studio, 85)
    before = resources(studio)

    async def unavailable(name):
        assert name != studio.source.name
        raise OSError("private worker address")

    with monkeypatch.context() as m:
        m.setattr(studio.engine, "remove", unavailable)
        await studio.command(studio.secret, request(studio, key))
    run = studio.check_run
    assert run["status"] == "error" and run["errors"] == 1
    assert "private worker" not in json.dumps(run)
    assert ET.fromstring(checks.junit(studio, run["id"])).find(".//error") is not None
    assert studio.engine.retired.pending
    studio.engine.retired.retry_at = 0
    await studio.engine.retired.retry()
    assert not studio.engine.retired.pending and resources(studio) == before
