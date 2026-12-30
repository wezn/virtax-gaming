import asyncio
import io
import json
import subprocess
import zipfile
from dataclasses import replace
from xml.etree import ElementTree as ET

import pytest
from test_http import auth, client
from test_room import reject

from serve import cases, ci, replay, results
from serve.bundle import Bundle
from serve.game import ROOT
from serve.preview import Preview
from serve.room import Studio
from serve.storage import locked_dir

STAR = ROOT / ".build/startrail"


@pytest.fixture(autouse=True)
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(results, "FOLDER", tmp_path / "results")
    monkeypatch.setenv("PTM_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("QUAY_FAST", "1")


def save_request(room):
    return {"op": "save-results", "room": room.access.id, "reports": list(reversed(room.reports))}


def collect_request(room):
    return save_request(room) | {"op": "collect-results"}


async def send(s, power, note):
    room = s.room
    p = room.admit(room.invite, None)
    await s.command(p.ticket, {"op": "dash", "power": power})
    await s.command(p.ticket, {"op": "report", "note": note})
    return p


async def test_feedback_matches_exact_cases_without_double_counting_partial_saves(studio, room):
    first = await send(studio, 85, "Café gate on phone")
    one = (await studio.command(studio.secret, save_request(room)))["id"]
    await send(studio, 65, "Other route")
    await send(studio, 85, "A second report")
    latest = (await studio.command(studio.secret, save_request(room)))["id"]
    index = results.feedback_index()
    groups = {g["power"]: g for g in index["groups"]}
    assert set(groups) == {65, 85}
    assert not index["unreadable"]
    assert [r["note"] for r in groups[85]["reports"]] == ["A second report", "Café gate on phone"]
    assert all(r["batch"] == latest and r["test"] == 1 for r in groups[85]["reports"])
    assert groups[65]["reports"][0]["test"] == 2
    assert "Café gate" not in json.dumps(results.catalogue(), ensure_ascii=False)
    for token in (first.ticket, studio.secret, room.invite, studio.wall_key):
        assert token not in json.dumps(index)
    async with client(studio) as public, client(studio, private=True) as admin:
        owner = auth(studio.secret)
        url = f"/api/results/{latest}/tests/"
        for path in ("/api/feedback", url + "1"):
            assert (await public.get(path, headers=owner)).status == 404
            assert (await admin.get(path)).status == 401
            assert (await admin.get(path, headers=auth(first.ticket))).status == 403
        assert (await admin.get("/api/feedback?term=note", headers=owner)).status == 400
        response = await admin.get("/api/feedback", headers=owner)
        assert response.headers["Cache-Control"] == "no-store"
        assert await response.json() == index
        with zipfile.ZipFile(io.BytesIO(results.archive(results.read(latest)))) as bundle:
            for n, name in enumerate(bundle.namelist(), 1):
                response = await admin.get(url + str(n), headers=owner)
                raw = await response.read()
                assert response.status == 200 and raw == bundle.read(name)
                assert b"note" not in raw and b"author" not in raw and b"phone" not in raw
        for value in ("0", "01", "3", "0001", "unknown"):
            assert (await admin.get(url + value, headers=owner)).status == 404
        results.forget(latest, latest)
        assert (await admin.get(url + "1", headers=owner)).status == 404
        (remaining,) = (await (await admin.get("/api/feedback", headers=owner)).json())["groups"]
        assert remaining["reports"][0]["batch"] == one
        results.path_for(one).write_text("damaged")
        damaged = await (await admin.get("/api/feedback", headers=owner)).json()
        assert damaged == {"groups": [], "unreadable": [one]}
        assert (await admin.get(f"/api/results/{one}/tests/1", headers=owner)).status == 404


async def test_private_feedback_distinguishes_pixel_changes_and_actor_reuse(studio, room):
    await send(studio, 85, "Shared name")
    data = results.capture(room, save_request(room))
    results.save(data)
    data["reports"][0]["fixture"]["pixels"]["observed"] = "f" * 64
    results.save(data)
    assert len(results.feedback_index()["groups"]) == 2
    data["reports"][0]["when"] += 1
    results.save(data)
    assert sorted(len(g["reports"]) for g in results.feedback_index()["groups"]) == [1, 2]


async def test_save_and_clear_a_full_inbox_allows_the_next_return(studio, room):
    for n in range(6):
        player = await send(studio, 80, f"Run {n}")
        await studio.command(player.ticket, {"op": "leave"})
    next_player = room.admit(room.invite, None)
    await studio.command(next_player.ticket, {"op": "dash", "power": 85})
    assert room.view(next_player)["returns_full"]
    with reject(409):
        await studio.command(next_player.ticket, {"op": "report"})
    request = collect_request(room)
    before = set(studio.engine.points)
    with reject(400):
        await studio.command(next_player.ticket, request)
    saved = await studio.command(studio.secret, request)
    assert saved["cleared"] == 6 and room.active and not room.reports
    assert len(before - studio.engine.points) == 6
    data = results.read(saved["id"])["data"]
    assert [item["note"] for item in data["reports"]] == [f"Run {n}" for n in range(6)]
    assert not room.view(next_player)["returns_full"]
    await studio.command(next_player.ticket, {"op": "report", "note": "new batch"})
    assert list(room.reports) == [next_player.reported]
    with reject(409):
        await studio.command(studio.secret, request)
    assert studio.find(next_player.reported).note == "new batch"


async def test_failed_result_or_journal_write_preserves_playable_returns(studio, room, monkeypatch):
    player = await send(studio, 85, "Keep this playable")
    report = studio.find(player.reported)
    request = collect_request(room)

    class Journal:
        async def write(self, r, entries):
            assert not entries
            assert report.id in r.reports and len(results.catalogue()["sets"]) == 1
            raise OSError("No space")

    def fail(*args):
        raise OSError("Unable to confirm local save")

    with monkeypatch.context() as m:
        m.setattr(results, "read", fail)
        with reject(503):
            await studio.command(studio.secret, request)
    assert studio.find(report.id) is report
    with monkeypatch.context() as m:
        m.setattr(studio, "journal", Journal())
        with reject(503):
            await studio.command(studio.secret, request)
    await studio.command(studio.secret, {"op": "take", "id": report.id})
    assert studio.inspection.frame == report.point.first
    with reject(409):
        await studio.command(studio.secret, request)
    await studio.command(studio.secret, {"op": "back"})
    saved = await studio.command(studio.secret, request)
    assert results.read(saved["id"])["data"]["reports"][0]["id"] == report.id
    assert not room.reports and len(results.catalogue()["sets"]) == 1


async def test_new_report_waits_for_batch_commit_and_survives_recovery(studio, room, monkeypatch):
    first = await send(studio, 85, "First")
    second = room.admit(room.invite, None)
    await studio.command(second.ticket, {"op": "dash", "power": 60})
    entered, resume, captured = asyncio.Event(), asyncio.Event(), asyncio.Event()
    commits = []
    original = studio.engine.capture

    async def capture(name):
        point = await original(name)
        captured.set()
        return point

    class Journal:
        async def write(self, r, entries):
            commits.append([report.id for report in entries])
            if not entries:
                entered.set()
                await resume.wait()

    with monkeypatch.context() as m:
        m.setattr(studio, "journal", Journal())
        m.setattr(studio.engine, "capture", capture)
        batch = asyncio.create_task(studio.command(studio.secret, collect_request(room)))
        await asyncio.wait_for(entered.wait(), 5)
        incoming = asyncio.create_task(studio.command(second.ticket, {"op": "report", "note": "Second"}))
        await asyncio.wait_for(captured.wait(), 5)
        assert room.pending == 1 and not incoming.done()
        resume.set()
        saved, _ = await asyncio.gather(batch, incoming)
    assert commits == [[], [second.reported]] and list(room.reports) == [second.reported]
    assert results.read(saved["id"])["data"]["reports"][0]["id"] == first.reported
    assert studio.find(second.reported).note == "Second"


async def test_failed_checkpoint_cleanup_after_collection_is_retried(studio, room, monkeypatch):
    p = await send(studio, 70, "A record")
    name = studio.find(p.reported).point.name

    async def fail(_):
        raise ConnectionError("Transient worker failure")

    with monkeypatch.context() as m:
        m.setattr(studio.engine, "discard", fail)
        saved = await studio.command(studio.secret, collect_request(room))
    assert not room.reports and results.read(saved["id"])["data"]["reports"][0]["id"] == p.reported
    assert studio.engine.retired.pending == {name: True}
    studio.engine.retired.retry_at = 0
    await studio.engine.retired.retry()
    assert not studio.engine.retired.pending and name not in studio.engine.points


async def test_collections_are_private_and_deduplicate_only_the_executable_test(studio, room, tmp_path):
    first = await send(studio, 85, "Internal tester's issue")
    second = await send(studio, 85, "<different message>")
    await send(studio, 55, "third note")
    await studio.command(studio.secret, {"op": "take", "id": first.reported})
    await studio.command(studio.secret, {"op": "test", "id": first.reported})
    await studio.command(studio.secret, {"op": "back"})
    request = save_request(room)
    async with client(studio, private=True) as local, client(studio) as public:

        async def action(token, body=request):
            return await local.post("/api/action", headers=auth(token), json=body)

        assert (await action(first.ticket)).status == 409
        assert (await action(studio.wall_key)).status == 401
        created = await action(studio.secret)
        assert created.status == 200
        key = (await created.json())["id"]
        assert (await (await action(studio.secret)).json())["id"] == key
        route = "/api/results/" + key
        for path in ("/api/results", route, route + "/download"):
            assert (await public.get(path, headers=auth(studio.secret))).status == 404
            assert (await local.get(path, headers=auth(second.ticket))).status == 403
            assert (await local.get(path, headers=auth(studio.wall_key))).status == 401
            assert (await local.get(path)).status == 401
        item = await (await local.get(route, headers=auth(studio.secret))).json()
        assert [r["test"] for r in item["items"]] == [1, 1, 2]
        assert item["items"][0]["verification"] == "fixed"
        assert item["items"][1]["note"] == "<different message>"
        assert item["tests"] == 2 and item["reports"] == 3
        assert len(results.catalogue()["sets"]) == 1
        content = results.path_for(key).read_text()
        for secret in (
            studio.secret,
            studio.wall_key,
            first.ticket,
            room.invite,
            room.point.name,
            studio.source.name,
        ):
            assert secret not in content
        assert "fixture" not in json.dumps(studio.wall()[0])
        await studio.end()
        download = await local.get(route + "/download", headers=auth(studio.secret))
        assert download.status == 200 and download.content_type == "application/zip"
        assert download.headers["Cache-Control"] == "no-store"
        raw = await download.read()
        assert raw == results.archive(results.read(key))
        for secret in (room.prompt, first.name, "tester", "different message", "third note", key):
            assert secret.encode() not in raw
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            assert z.namelist() == ["neon-quay-01.json", "neon-quay-02.json"]
            for name in z.namelist():
                cases.validate(json.loads(z.read(name)))
        output = tmp_path / "export.zip"
        cmd = [ROOT / "ptm", "export-results", key, output]
        proc = await asyncio.to_thread(subprocess.run, cmd, capture_output=True, timeout=15)
        assert proc.returncode == 0 and output.read_bytes() == raw and not output.stat().st_mode & 0o077
        proc = await asyncio.to_thread(subprocess.run, cmd, capture_output=True, timeout=15)
        assert proc.returncode == 2 and output.read_bytes() == raw
        single = tmp_path / "route.json"
        for number, code in [(0, 2), (3, 2), (2, 0), (1, 2)]:
            proc = await asyncio.to_thread(
                subprocess.run, [*cmd[:-1], single, "--test", str(number)], capture_output=True, timeout=15
            )
            assert proc.returncode == code
        assert single.read_bytes() == results.fixtures(results.read(key))[1]
        assert not single.stat().st_mode & 0o077
        report = tmp_path / "test.xml"
        ran = await asyncio.to_thread(
            subprocess.run,
            [ROOT / "ptm", "suite", output, "--preview", "--junit", report],
            capture_output=True,
            timeout=45,
        )
        assert ran.returncode == 0 and json.loads(ran.stdout)["passed"] == 2
        assert ET.parse(report).getroot().get("tests") == "2"
        forget = {"op": "forget-results", "id": key}
        assert (await action(studio.secret, forget)).status == 400
        assert (await action(studio.secret, forget | {"confirm": key})).status == 200
        assert (await local.get(route, headers=auth(studio.secret))).status == 404
        assert not results.catalogue()["sets"] and output.is_file()


@pytest.mark.parametrize(("portable", "window"), [(False, None), (False, "native"), (True, None)])
async def test_game_kit_saved_tests_include_variant_only_for_compatible_games(tmp_path, portable, window):
    game = Bundle.read(STAR)
    if not portable:
        game = replace(game, replay=None, window=window, turn_limit=None)
    async with Preview(fast=True, bundle=game) as engine:
        studio = Studio(engine)
        await studio.boot()
        await studio.command(studio.secret, {"op": "move", "button": 3})
        await studio.share("Private challenge")
        room = studio.room
        p = room.admit(room.invite, None)
        for button in (2, 4):
            await studio.command(p.ticket, {"op": "move", "button": button})
        await studio.command(p.ticket, {"op": "report", "note": "This should stay private"})
        result = await studio.command(studio.secret, save_request(room))
        await studio.end()
    bundle = results.read(result["id"])
    info = results.view(bundle, detail=True)
    assert info["items"][0]["moves"] == [game.controls[1], game.controls[3]]
    assert (info["items"][0]["score"] is None) == bool(window)
    assert info["runnable"] == portable
    path = tmp_path / "suite.zip"
    path.write_bytes(results.archive(bundle))
    assert b"Private challenge" not in path.read_bytes() and b"stay private" not in path.read_bytes()
    if not portable:
        with pytest.raises(ValueError, match="traces"):
            ci.files(path)
        return
    case = json.loads(ci.files(path)[0].raw)
    replay.validate(game, case)
    assert case["setup"] == [3]
    async with Preview(fast=True, bundle=game) as test:
        assert not (await replay.run(test, case, strict_pixels=True))["mismatches"]


async def test_stale_result_saves_and_closes_are_rejected(studio, room):
    empty = save_request(room)
    with reject(409):
        await studio.command(studio.secret, empty)
    await send(studio, 85, "first")
    old = save_request(room)
    with reject(409):
        await studio.command(studio.secret, old | {"room": "stale"})
    room.pending = 1
    with reject(409):
        await studio.command(studio.secret, old)
    room.pending = 0
    await send(studio, 90, "new")
    for request in (old, old | {"op": "end"}):
        with reject(409):
            await studio.command(studio.secret, request)
    assert room.active and len(room.reports) == 2 and not results.catalogue()["sets"]


async def test_quota_damaged_results_and_concurrent_writers_leave_reports_playable(
    studio, room, monkeypatch
):
    player = await send(studio, 85, "first")
    req = save_request(room)
    with monkeypatch.context() as m:
        m.setattr(results, "MAX_SETS", 0)
        with reject(507):
            await studio.command(studio.secret, req)
    with locked_dir(results.FOLDER), reject(409):
        await studio.command(studio.secret, req)
    saved = await studio.command(studio.secret, req)
    key = saved["id"]
    path = results.path_for(key)
    assert path.stat().st_mode & 0o077 == 0
    path.write_text(path.read_text().replace("first", "other"))
    with pytest.raises(ValueError):
        results.read(key)
    assert results.catalogue()["unreadable"] == [key]
    with reject(503):
        await studio.command(studio.secret, req)
    assert not results.catalogue()["sets"]
    await studio.command(studio.secret, {"op": "take", "id": player.reported})
    assert studio.inspection.frame == room.reports[player.reported].point.first


def test_only_bounded_data_packages_are_accepted(tmp_path):
    path = tmp_path / "case.zip"

    def check(name, raw=b"{}", compression=zipfile.ZIP_STORED):
        with zipfile.ZipFile(path, "w", compression=compression) as z:
            z.writestr(name, raw)
        with pytest.raises(ValueError):
            ci.files(path)

    for name in ("../outside.json", "run.py", "folder/replay-01.json", "/file", "replay-01.json.exe"):
        check(name)
    check("replay-01.json", b"z" * 8193)
    check("replay-01.json", compression=zipfile.ZIP_DEFLATED)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("replay-01.json", "{}")
        with pytest.warns(UserWarning):
            z.writestr("replay-01.json", "{}")
    with pytest.raises(ValueError):
        ci.files(path)
    path.write_bytes(b"bad archive")
    with pytest.raises(ValueError):
        ci.files(path)
    path.write_bytes(b"x" * (ci.MAX_ZIP + 1))
    with pytest.raises(ValueError):
        ci.files(path)
    assert list(tmp_path.iterdir()) == [path]
