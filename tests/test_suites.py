"""One suite can cover many immutable batches without copying notes to the exported tests."""

import asyncio
import io
import json
import subprocess
import zipfile
from xml.etree import ElementTree as ET

import pytest
from test_checks import request, resources, save
from test_http import auth, client
from test_results import save_request, send
from test_room import reject

from serve import cases, checks, ci, results
from serve.game import ROOT


@pytest.fixture(autouse=True)
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(results, "FOLDER", tmp_path / "results")
    monkeypatch.setenv("PTM_STATE_DIR", str(tmp_path))


async def test_overlapping_saves_count_reports_once_and_cases_run_in_stable_order(studio, tmp_path):
    await studio.share("Private challenge")
    room = studio.room
    one = await send(studio, 55, "First private report")
    first = (await studio.command(studio.secret, save_request(room)))["id"]
    studio.find(one.reported).results["diverged"] = True
    await send(studio, 85, "Second private report")
    second = (await studio.command(studio.secret, save_request(room)))["id"]
    await studio.end()
    third = await save(studio, 85)
    identifier = ",".join((second, first, third))
    reverse = ",".join((third, first, second))
    combined = results.selection(identifier)
    summary = results.view(combined, detail=True)
    assert summary["reports"] == 3 and summary["tests"] == 2 and len(summary["batches"]) == 3
    assert len(results.catalogue()["sets"]) == 3
    assert "First private" not in json.dumps(summary)
    by_power = {d["power"]: d["reports"] for d in (results.feedback(combined, n) for n in (1, 2))}
    assert [r["note"] for r in by_power[55]] == ["First private report"]
    assert sorted(r["note"] for r in by_power[85]) == ["Private feedback", "Second private report"]
    assert sorted(r["prompt"] for r in by_power[85]) == ["Private challenge", "Private prompt"]
    archive = results.archive(combined)
    assert archive == results.archive(results.selection(reverse))
    assert all(
        text.encode() not in archive
        for text in (
            "Private",
            "private",
            one.name,
            one.ticket,
            one.reported,
            room.access.id,
            studio.secret,
        )
    )
    path = tmp_path / "suite.zip"
    await asyncio.to_thread(
        subprocess.run,
        [ROOT / "ptm", "export-results", first, path, "--include", third, "--include", second],
        check=True,
        timeout=30,
    )
    assert path.read_bytes() == archive
    with zipfile.ZipFile(io.BytesIO(archive)) as members:
        assert members.namelist() == ["neon-quay-01.json", "neon-quay-02.json"]
        assert {json.loads(members.read(n))["action"]["dash"] for n in members.namelist()} == {55, 85}
    before = resources(studio)
    reply = await studio.command(studio.secret, request(studio, identifier))
    assert resources(studio) == before
    assert studio.check_run["batches"] == 3 and studio.check_run["passed"] == 2
    assert "private" not in json.dumps(studio.check_run).lower()
    report = ET.fromstring(checks.junit(studio, reply["id"]))
    assert [case.get("name") for case in report.findall("testcase")] == members.namelist()
    # Deleting any constituent invalidates the report. No grouped record is persisted.
    await studio.command(studio.secret, {"op": "forget-results", "id": first, "confirm": first})
    assert studio.check_run is None and len(results.catalogue()["sets"]) == 2
    with reject(404):
        await studio.command(studio.secret, request(studio, identifier))
    assert resources(studio) == before


async def test_only_the_creator_can_preview_or_download_a_combination(kit):
    a, b = await save(kit, 1, 2), await save(kit, 3)
    url = f"/api/results/{a},{b}"
    async with client(kit, private=True) as local, client(kit) as public:
        for target in (url, url + "/download", url + "/reports/1"):
            assert (await public.get(target, headers=auth(kit.secret))).status == 404
            assert (await local.get(target, headers=auth(kit.wall_key))).status == 401
            assert (await local.get(target)).status == 401
        headers = auth(kit.secret)
        summary = await (await local.get(url, headers=headers)).json()
        assert summary["reports"] == summary["tests"] == 3
        assert summary["builds"] == [kit.source.build]
        directions = []
        for n in (1, 2, 3):
            details = await (await local.get(f"{url}/reports/{n}", headers=headers)).json()
            assert details["test"] == n and details["power"] is None
            directions.extend(details["moves"])
            (report,) = details["reports"]
            assert report["note"] == "Private feedback" and report["prompt"] == "Private prompt"
            assert set(report) == {"author", "note", "when", "prompt"}
        assert sorted(directions) == ["Left", "Right", "Up"]
        for invalid in ("0", "-1", "4", "99", "01", "word", "8" * 100):
            assert (await local.get(f"{url}/reports/{invalid}", headers=headers)).status == 404
        response = await local.get(url + "/download", headers=headers)
        assert response.status == 200 and summary["suite_id"] in response.headers["Content-Disposition"]
        data = await response.read()
        assert b"Private feedback" not in data and b"Private prompt" not in data
        assert data == results.archive(results.selection(summary["id"]))
        assert (await local.get(f"/api/results/{a},{a}", headers=headers)).status == 400
        assert (await local.get(f"/api/results/{a},other", headers=headers)).status == 400
    await kit.command(kit.secret, request(kit, summary["id"], strict_pixels=True))
    assert kit.check_run["passed"] == 3 and kit.check_run["batches"] == 2


async def test_incompatible_missing_and_oversize_selections_fail_before_running(studio, kit, monkeypatch):
    a, b, c = await save(studio, 55, 85), await save(studio, 75), await save(kit, 3)
    original = resources(studio)
    for identifier, status in (
        (f"{a},{c}", 409),
        (f"{a},{a}", 400),
        (f"{a},", 400),
        (f"{a},{'f' * 16}", 404),
        (",".join(f"{n:016x}" for n in range(ci.MAX_CASES + 1)), 400),
    ):
        with reject(status):
            await studio.command(studio.secret, request(studio, identifier))
    with monkeypatch.context() as m:
        m.setattr(cases, "MAX_CASES", 2)
        with reject(409):
            await studio.command(studio.secret, request(studio, f"{a},{b}"))
    results.path_for(b).write_text("{}")
    with reject(404):
        await studio.command(studio.secret, request(studio, f"{a},{b}"))
    assert resources(studio) == original and not studio.check_run


async def test_full_length_selection_preserves_distinct_pictures_and_test_numbers(studio, tmp_path):
    first = await save(studio, 85)
    data = results.read(first)["data"]
    keys = [first]
    for n in range(1, cases.MAX_CASES):
        # Identical moves with different final pixels must stay distinguishable.
        data["reports"][0]["fixture"]["pixels"]["observed"] = f"{n:064x}"
        keys.append(results.save(data))
    url = "/api/results/" + ",".join(reversed(keys))
    async with client(studio, private=True) as local:
        headers = auth(studio.secret)
        selected = await (await local.get(url, headers=headers)).json()
        assert selected["reports"] == selected["tests"] == len(selected["batches"]) == 64
        final = await (await local.get(url + "/reports/64", headers=headers)).json()
        assert final["power"] == 85 and len(final["reports"]) == 1
        archive = tmp_path / "all.zip"
        archive.write_bytes(await (await local.get(url + "/download", headers=headers)).read())
    packed = ci.packed_files(archive)
    assert len(packed) == 64 and packed[-1].name == "neon-quay-64.json"
    assert len({item.raw for item in packed}) == 64
