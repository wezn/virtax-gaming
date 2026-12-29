"""Save a private playtest, stop the studio, reopen results and run the downloaded ZIP."""

import argparse
import json
import os
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from playwright.sync_api import expect, sync_playwright

from serve.bundle import Bundle
from serve.game import ROOT, build_id
from tools.games_test import pixels
from tools.prove import ensure, save
from tools.walkthrough import CLI, action, click, studio

GAME = ROOT / ".build/startrail"


def scoring_regression(state):
    """Build a separate candidate that awards two points for the first star."""
    folder = state / "wrong-score"
    folder.mkdir()
    for filename in ("moment.json", "board.frag"):
        shutil.copyfile(GAME / filename, folder / filename)
    code = (ROOT / "examples/startrail/game.c").read_text()
    ensure(code.count("score++;") == 1, "Update the Startrail scoring test")
    source = folder / "candidate.c"
    source.write_text(code.replace("score++;", "score += 2;"))
    subprocess.run(
        ["make", "-s", f"S={folder}", f"STARTRAIL_GAME={source}", folder / "game"],
        cwd=ROOT,
        check=True,
    )
    return folder


def check(browser, out, state, hardware, kit):
    captured = []
    errors = []

    def offline(*args):
        return subprocess.check_output(
            [CLI, *args], env=os.environ | {"PTM_STATE_DIR": str(state)}, text=True, timeout=30
        ).strip()

    def page(url):
        p = browser.new_page(viewport={"width": 1280, "height": 900})
        p.set_default_timeout(90000)
        p.on("pageerror", lambda err: errors.append(err.name))
        p.goto(url)
        return p

    def fit(admin, name):
        for width in (320, 390, 850, 1280):
            admin.set_viewport_size({"width": width, "height": 880})
            admin.evaluate("document.fonts.ready")
            fits = admin.evaluate("""() => {
                const dialog=document.getElementById("dialog")
                return dialog.scrollWidth<=dialog.clientWidth && document.documentElement.scrollWidth===innerWidth &&
                   [...dialog.querySelectorAll('button')].every(n=>n.scrollWidth<=n.clientWidth+2)
            }""")
            ensure(fits, f"Results clipped at {width}px")
            if width in (390, 1280):
                admin.screenshot(path=out / f"{name}-{width}.png")

    with studio(
        out / "studio.log", not hardware, fast=True, game=GAME if kit else None, state_dir=state
    ) as (cli, _):
        admin = page(cli("link"))
        admin.wait_for_selector('[data-do="share"]:enabled')
        if kit:
            action(admin, "move", key="3")
        invitation = cli("share")
        wall = page(cli("wall"))
        expect(wall.locator(".tile")).to_have_count(4)
        players = [page(invitation) for _ in range(3)]
        for i, p in enumerate(players):
            if kit:
                p.wait_for_selector('[data-do="move"]:enabled')
                action(p, "move", key="2" if i < 2 else "4")
            else:
                p.wait_for_selector("#power:enabled")
                if i < 2:
                    p.locator("#power").evaluate(
                        "node => {node.value='85';node.dispatchEvent(new Event('input',{bubbles:true}))}"
                    )
                action(p, "dash")
            click(p, "report-note")
            p.fill(
                "#message",
                ["I could repeat this twice.", "Same route on my phone.", "A different result."][i],
            )
            action(p, "report")
            expect(p.locator(".submitted")).to_contain_text("Run sent")
            expect(admin.locator(".return")).to_have_count(i + 1)
        click(admin, "end-confirm")
        panel = admin.locator("dialog[open]")
        panel.locator('[data-do="results"]').click()
        expect(panel.locator(".currentResults")).to_contain_text("Save 3 reports")
        fit(admin, "current")
        action(admin, "save-results")
        expect(panel.locator(".resultRow")).to_have_count(3)
        expect(panel.locator(".resultRow .tag")).to_have_text(["Test 1", "Test 1", "Test 2"])
        expect(wall.locator("body")).not_to_contain_text("A different result")
        expect(wall.locator(".tile")).to_have_count(4)
        fit(admin, "saved")
        captured.append(json.loads(cli("status"))["room"]["reports"])
        click(admin, "result-back")
        click(admin, "result-collect")
        expect(panel).to_contain_text("Unsaved playable copies")
        fit(admin, "collect")
        click(admin, "result-back")
        expect(admin.locator(".return")).to_have_count(3)
        click(admin, "result-collect")
        action(admin, "collect-results")
        expect(panel).to_contain_text("Results saved and returns cleared")
        expect(panel.locator(".resultRow")).to_have_count(3)
        expect(admin.locator(".return")).to_have_count(0)
        current = json.loads(cli("status"))["room"]
        ensure(current["active"] and not current["reports"], "Saving a batch interrupted the room")
        click(admin, "close")
        click(admin, "end-confirm")
        action(admin, "end")
        expect(admin.locator(".return")).to_have_count(0)
        for p in [*players, admin, wall]:
            p.close()

    # Keep a different source on the stream while the tests run. Change the
    # Startrail manifest bytes without changing its variant or observations.
    options = ()
    if kit:
        candidate = state / "candidate"
        shutil.copytree(GAME, candidate)
        manifest = candidate / "moment.json"
        manifest.write_text(manifest.read_text() + "\n")
        wrong = scoring_regression(state)
        options = ("--also-game", str(candidate))
    with studio(
        out / "after.log",
        not hardware,
        fast=True,
        state_dir=state,
        game=None if kit else GAME,
        options=options,
    ) as (cli, _):
        admin = page(cli("link"))
        admin.wait_for_selector('[data-do="share"]:enabled')
        wall = page(cli("wall"))
        initial = pixels(wall)
        ensure(initial == pixels(admin), "Different initial studio and wall frames")
        click(admin, "results")
        expect(admin.locator(".savedRow")).to_have_count(1)
        admin.fill("#resultSearch", "unrelated game")
        expect(admin.locator(".savedRow")).to_have_count(0)
        admin.fill("#resultSearch", "Startrail" if kit else "Neon Quay")
        click(admin, "result-open")
        expect(admin.locator(".resultDetail")).to_contain_text("Same route on my phone.")
        with admin.expect_download() as download:
            click(admin, "result-download")
        path = out / "regressions.zip"
        download.value.save_as(path)
        with zipfile.ZipFile(path) as archive:
            ensure(len(archive.infolist()) == 2, "Unexpected ZIP member count")
            for name in archive.namelist():
                raw = archive.read(name)
                case = json.loads(raw)
                ensure(
                    case["pixels"]["observed"] in {r["handoff"]["sha"] for r in captured[0]},
                    "Unmatched return",
                )
                for r in captured[0]:
                    ensure(
                        r["author"].encode() not in raw and r["note"].encode() not in raw,
                        "Private data in exported tests",
                    )
        click(admin, "result-check")
        if kit:
            target = build_id(Bundle.read(candidate))
            admin.select_option("#testBuild", value=target)
            admin.check("#strictPixels")
        fit(admin, "check-confirm")
        action(admin, "result-run")
        expect(admin.locator("#dialog")).to_contain_text("2 of 2 passed", timeout=15000)
        expect(admin.locator(".resultRow")).to_have_count(2)
        expect(admin.locator(".resultRow .small").filter(has_text="Both images matched")).to_have_count(2)
        ensure(initial == pixels(wall) == pixels(admin), "Testing replaced the stream source")
        expect(wall.locator("body")).not_to_contain_text("A different result")
        fit(admin, "checked")
        click(admin, "close")
        admin.reload()
        click(admin, "results")
        click(admin, "result-last")
        with admin.expect_download() as download:
            click(admin, "result-junit")
        report = out / "studio.xml"
        download.value.save_as(report)
        xml = ET.parse(report).getroot()
        ensure(xml.get("tests") == "2" and xml.get("failures") == xml.get("errors") == "0", "Bad report")
        ensure("A different result." not in report.read_text(), "Found a note in the JUnit export")
        for summary in xml.findall("testcase/system-out"):
            data = json.loads(summary.text)
            ensure(data["same_build"] != kit, "Wrong build selected")
            if kit:
                ensure(data["strict_pixels"] and data["frame_equal"], "Expected a strict Startrail replay")
            else:
                ensure(data["patched"]["blocked"] == 19, "Gate verification incomplete")
        print("Both studio tests passed with a different game on OBS.", flush=True)
        first = json.loads(cli("status"))["check_run"]["id"]
        ensure(first in cli("save-check", first), "CLI did not retain the latest run")
        action(admin, "result-history-save")
        admin.wait_for_selector('[data-do="result-history-rerun"]')
        fit(admin, "saved-check")
        if kit:
            # A scoring-only comparison needs an independent non-strict baseline.
            click(admin, "result-history-rerun")
            expect(admin.locator("#testBuild")).to_have_value(target)
            expect(admin.locator("#strictPixels")).to_be_checked()
            admin.uncheck("#strictPixels")
            action(admin, "result-run")
            expect(admin.locator("#dialog")).to_contain_text("2 of 2 passed", timeout=15000)
            baseline = json.loads(cli("status"))["check_run"]["id"]
            action(admin, "result-history-save")
            admin.wait_for_selector('[data-do="result-history-rerun"]')
            expect(admin.locator("#checkBaseline")).to_have_count(0)
        click(admin, "result-history")
        expect(admin.locator("#dialogTitle")).to_have_text("Test history")
        click(admin, "result-back")
        click(admin, "result-open")
        if kit:
            # The two routes go above and below the first column. Exactly one
            # hits a star regardless of the randomly selected board.
            broken_id = build_id(Bundle.read(wrong))
            expect(admin.locator("#resultBuilds")).to_contain_text("2 compatible builds")
            ensure(broken_id in cli("stage-game", str(wrong)), "Host did not stage the candidate")
            ensure(broken_id in cli("staged"), "Staged build failed private verification")
            # The studio must use the approved copy even if the developer goes on to rebuild.
            (wrong / "game").unlink()
            expect(admin.locator("#resultBuilds")).to_contain_text("3 compatible builds")
            click(admin, "result-check")
            admin.select_option("#testBuild", value=broken_id)
            expect(admin.locator("#testBuild option:checked")).to_contain_text("Staged")
            action(admin, "result-run")
            expect(admin.locator("#dialog")).to_contain_text("1 of 2 passed", timeout=15000)
            expect(admin.locator("#dialog")).to_contain_text("Expected score 1, got 2")
            fit(admin, "regression")
            row = admin.locator(".resultRow").filter(has_text="Expected score 1, got 2")
            row.locator('[data-do="result-feedback"]').click()
            expect(admin.locator("#dialogTitle")).to_contain_text("Player reports for test")
            expect(admin.locator(".resultNote").first).to_be_visible()
            expect(wall.locator("body")).not_to_contain_text("Same route on my phone.")
            click(admin, "result-last")
            expect(admin.locator("#dialog")).to_contain_text("Expected score 1, got 2")
            with admin.expect_download() as download:
                click(admin, "result-junit")
            failed = out / "regression.xml"
            download.value.save_as(failed)
            xml = ET.parse(failed).getroot()
            ensure(xml.get("failures") == "1" and xml.get("errors") == "0", "Wrong failure count")
            ensure("score" in xml.find("testcase/failure").text, "Missing score regression")
            ensure(pixels(admin) == initial == pixels(wall), "Regression changed the source")
            print("Detected the scoring regression in one route. The other passed.", flush=True)
            failed_id = json.loads(cli("status"))["check_run"]["id"]
            action(admin, "result-history-save")
            expect(admin.locator("#checkBaseline option")).to_have_count(1)
            expect(admin.locator("#checkBaseline")).to_have_value(baseline)
            click(admin, "result-history-compare")
            expect(admin.locator(".checkDelta")).to_contain_text("1 newly failing · 0 fixed · 1 unchanged")
            fit(admin, "compare-reports")
            row = admin.locator(".resultRow").filter(has_text="Passed → Failed")
            expect(row).to_contain_text("Expected score 1, got 2")
            row.locator('[data-do="result-history-feedback"]').click()
            expect(admin.locator(".resultNote").first).to_be_visible()
            click(admin, "result-history-open")
            expect(admin.locator(".checkDelta")).to_contain_text("1 newly failing")
            click(admin, "result-history")
            expect(admin.locator("#dialogTitle")).to_have_text("Test history")
            fit(admin, "test-history")
            admin.locator(f'[data-do="result-history-open"][data-id="{baseline}"]').click()
            click(admin, "result-history-compare")
            expect(admin.locator(".checkDelta")).to_contain_text("0 newly failing · 1 fixed · 1 unchanged")
            click(admin, "result-history")
            expect(admin.locator("#dialogTitle")).to_have_text("Test history")
            click(admin, "result-back")
            click(admin, "result-open")
            click(admin, "result-check")
            admin.select_option("#testBuild", value=broken_id)
            ensure(broken_id in cli("unstage-game", broken_id[:12]), "Could not unstage candidate")
            expect(admin.locator("#resultBuilds")).to_contain_text("2 compatible builds")
            expect(admin.locator('[data-do="result-run"]')).to_have_count(0)
            ensure(not cli("staged"), "Unstaged build still listed")
            print("Live staging updated the open Results view and invalidated a stale choice.", flush=True)
        click(admin, "result-delete")
        click(admin, "result-open")
        expect(admin.locator(".resultRow")).to_have_count(3)
        click(admin, "result-delete")
        action(admin, "forget-results")
        expect(admin.locator("#resultRows")).to_contain_text("No playtests saved")
        expect(admin.locator('[data-do="result-last"]')).to_have_count(0)
        admin.close()
        wall.close()
    listing = offline("history")
    ensure(first in listing and "Same route on my phone." not in listing, "Unexpected history listing")
    # Export into this run's private directory. The user-facing CLI correctly
    # refuses to overwrite an earlier file when rerunning the browser suite.
    exported = state / "saved.xml"
    offline("export-check", first, exported)
    ensure(exported.read_bytes() == report.read_bytes(), "CLI JUnit changed after shutdown")
    exported.replace(out / "saved.xml")
    if kit:
        diff = json.loads(offline("compare-check", failed_id, baseline))
        ensure(
            sorted((t["before"], t["after"]) for t in diff["tests"])
            == [("passed", "failed"), ("passed", "passed")],
            "Wrong comparison from saved reports",
        )
        save(out / "comparison.json", diff)
        offline("forget-check", baseline)
        offline("forget-check", failed_id)
    with studio(out / "history.log", not hardware, fast=True, state_dir=state) as (cli, _):
        admin = page(cli("link"))
        admin.wait_for_selector('[data-do="share"]:enabled')
        click(admin, "results")
        click(admin, "result-history")
        click(admin, "result-history-open")
        expect(admin.locator("#dialog")).to_contain_text("original playtest data is unavailable")
        expect(admin.locator('[data-do="result-history-rerun"]')).to_have_count(0)
        expect(admin.locator('[data-do="result-history-feedback"]')).to_have_count(0)
        with admin.expect_download() as download:
            click(admin, "result-junit")
        download.value.save_as(out / "reopened.xml")
        ensure((out / "reopened.xml").read_bytes() == report.read_bytes(), "Browser JUnit changed")
        click(admin, "result-history-delete")
        click(admin, "result-history-open")
        click(admin, "result-history-delete")
        action(admin, "result-history-forget")
        expect(admin.locator("#dialog")).to_contain_text("choose Save report")
        admin.close()
    ensure(not offline("history"), "Deleted test report still listed")
    print("Retained JUnit matched after restart and deletion of the original playtest.", flush=True)
    ensure(
        not list((state / "results").glob("*.json")) and not errors,
        "Unexpected saved file or browser exception",
    )
    for engine in ["preview", "gpu"] if hardware else ["preview"]:
        args = [CLI, "suite", path.resolve(), "--junit", (out / (engine + ".xml")).resolve()]
        if kit:
            args.extend(("--game", GAME))
        if engine == "preview":
            args.append("--preview")
        elif kit:
            args.append("--strict-pixels")
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            env={**os.environ, "PTM_STATE_DIR": str(state), "QUAY_FAST": "1"},
            timeout=480,
        )
        ensure(proc.returncode == 0, f"Suite failed on {engine}: {proc.stderr[-500:]}")
        report = json.loads(proc.stdout)
        ensure(report["passed"] == 2 and len(report["cases"]) == 2, "Missing test results")
        save(out / (engine + ".json"), report)
        print(
            f"{engine}: two tests passed after three reports, a full shutdown and a private export.",
            flush=True,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hardware", action="store_true")
    parser.add_argument("--kit", action="store_true")
    parser.add_argument("--out", type=Path, default=ROOT / ".build/results-test")
    args = parser.parse_args()
    args.out = args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=True)
    private = Path(tempfile.mkdtemp(dir=args.out, prefix="disposable-"))
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            check(browser, args.out, private, args.hardware, args.kit)
        finally:
            browser.close()
    ensure(not list((private / "workers").glob("ptm-*")), "Worker cleanup did not finish")
    shutil.rmtree(private)
