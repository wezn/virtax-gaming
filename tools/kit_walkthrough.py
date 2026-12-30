"""Prove that the separate SDK game supports a multi-input handback. No saved game files."""

import argparse
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from serve.game import ROOT
from tools.prove import ensure, save
from tools.walkthrough import CLI, Pictures, action, check_stream, click, studio

GAME = ROOT / ".build/startrail"


def exercise(out, *, preview=False, pics_class=Pictures, archive=False):
    if preview and archive:
        raise ValueError("Archiving requires Virtax")
    out.mkdir(parents=True, exist_ok=True)
    errors = []
    report = {"timestamp": datetime.now(UTC).isoformat()}
    with studio(out / "studio.log", preview, game=GAME) as (cli, viewer), sync_playwright() as pw:
        browser = pw.chromium.launch()
        pics = pics_class(out)

        def status():
            return json.loads(cli("status"))

        def page(url, w=1280, h=880):
            p = browser.new_page(viewport={"width": w, "height": h})
            p.on("pageerror", lambda e: errors.append(e.name))
            p.set_default_timeout(65000)
            p.goto(url)
            p.wait_for_selector('[data-do="move"]:enabled')
            return p

        try:
            admin = page(cli("link"))
            expect(admin.locator("h1")).to_have_text("Startrail")
            pics.still(admin, "studio")
            action(admin, "move", key="ArrowRight")
            expect(admin.locator(".padInfo")).to_contain_text("Move 1")
            action(admin, "share")
            invite = admin.locator("#invite").input_value()
            ensure(f":{viewer}/play#" in invite, "Incorrect viewer route")
            click(admin, "close")
            initial = status()
            report["engine"] = initial["engine"]
            report["start"] = initial["room"]["start"]
            report["renderer"] = initial["source"]["renderer"]
            ensure(initial["hardware"] != preview, "Wrong execution backend")
            wall = browser.new_page(viewport={"width": 1920, "height": 1080})
            wall.on("pageerror", lambda e: errors.append(e.name))
            wall.goto(cli("wall"))
            expect(wall.locator(".tiles .tile")).to_have_count(4)
            for seat in initial["room"]["seats"]:
                ensure(
                    seat["game"]["field"] == report["start"]["field"]
                    and seat["game"]["sha"] == report["start"]["sha"],
                    "Different boards",
                )
            player = page(invite)
            phone = page(invite, 390, 844)
            expect(player.locator(".question")).to_contain_text("Every tile")
            pics.still(phone, "phone")
            action(phone, "move", key="4")
            with pics.clip(player, "moves"):
                for n, key in enumerate(("Up", "Right", "Down", "Right"), 2):
                    action(player, "move", key="Arrow" + key)
                    expect(player.locator(".padInfo")).to_contain_text(f"Move {n}")
            pics.still(player, "route")
            data = status()
            seats = data["room"]["seats"]
            ensure(len({x["game"]["field"] for x in seats}) == 3, "Player routes were not independent")
            ensure(data["source"]["field"] == report["start"]["field"], "Source board changed")
            click(player, "report-note")
            note = "I can reach the center. Can you finish my route?"
            player.fill("#message", note)
            action(player, "report")
            admin.wait_for_selector('[data-do="take"]:enabled')
            action(admin, "take")
            admin.wait_for_selector('[data-do="move"]:enabled')
            state = status()
            r = state["room"]["reports"][0]
            report["handoff"] = r["handoff"]
            report["controls"] = state["game"]["controls"]
            report["buttons"] = r["route"]
            ensure(r["route"] == [2, 3, 4, 3], "Incorrect input history")
            ensure(
                r["handoff"]["sha"] == state["inspection"]["sha"] == seats[0]["game"]["sha"],
                "Takeover drift",
            )
            pics.still(admin, "handback")
            expect(wall.locator(".tiles .tile")).to_have_count(4)
            action(admin, "present")
            check_stream(wall, "run", "original return stays intact", note)
            with pics.clip(admin, "takeover"):
                action(admin, "move", key="ArrowRight")
                expect(admin.locator(".padInfo")).to_contain_text("Move 6")
            expect(wall.locator(".matchCount")).to_have_text(["Move 5", "Move 6"])
            pics.still(wall, "on-stream")
            report["advanced"] = status()["inspection"]["field"]
            ensure(report["advanced"] != r["handoff"]["field"], "Unable to continue")
            with pics.clip(admin, "follow"):
                action(admin, "test")
                admin.wait_for_selector(".verdict.pass")
            pics.still(admin, "replayed")
            check_stream(wall, "patch", "score, board and pixels match", note)
            result = status()["room"]["reports"][0]["results"]["original"]
            ensure(result["frame"] == r["handoff"]["sha"], "Replayed route differs")
            report["replay"] = result
            with admin.expect_download() as dl:
                click(admin, "export")
            file = out / "inputs.json"
            dl.value.save_as(file)
            trace = json.loads(file.read_text())
            ensure(
                trace["steps"] == [{"at": i, "button": v} for i, v in enumerate(r["route"], 1)],
                "Wrong input ticks",
            )
            with admin.expect_download() as test:
                click(admin, "export-replay")
            fixture = out / "replay.json"
            test.value.save_as(fixture)
            data = json.loads(fixture.read_text())
            ensure(
                data["format"] == "moment.replay/v1"
                and data["setup"] == [3]
                and data["steps"] == trace["steps"]
                and data["pixels"] == trace["pixels"]
                and data["observed"] == trace["observed"]
                and note not in fixture.read_text()
                and r["id"] not in fixture.read_text(),
                "Portable test changed the route or exposed a private return",
            )
            if archive:
                click(admin, "keep-confirm")
                action(admin, "keep")
                expect(admin.locator("#invite")).to_have_value("./ptm review " + r["id"])
                click(admin, "close")
                report["archive_bytes"] = status()["room"]["reports"][0]["kept"]
                ensure(report["archive_bytes"] > 0, "Missing save")
            action(admin, "back")
            expect(wall.locator(".tiles .tile")).to_have_count(4)
            report["broadcast_verified"] = ["grid", "takeover", "route_replay", "back_to_grid"]
            click(admin, "end-confirm")
            action(admin, "end")
            expect(phone.locator(".blank")).to_contain_text("Session closed")
            if archive:
                check_library(admin, wall, r["id"], status, report, out)
            ensure(not errors, f"Browser errors {errors}")
        finally:
            browser.close()
    if archive:
        try:
            reopen(r["id"], out, pics, report)
        finally:
            subprocess.run([CLI, "forget", r["id"]], check=True)
        report["test_archive_removed"] = True
    command = [CLI, "check", fixture, "--game", GAME]
    result = json.loads(
        subprocess.check_output(
            [
                *command,
                "--strict-pixels",
                "--junit",
                out / "junit.xml",
                *(["--preview"] if preview else []),
            ],
            timeout=180,
        )
    )
    ensure(
        result["passed"] and result["frame_equal"] and result["initial_frame_equal"],
        "Fresh launch did not reproduce the same return",
    )
    report["fresh_boot"] = result
    if not preview:
        cross = json.loads(subprocess.check_output([*command, "--preview"], timeout=90))
        ensure(cross["passed"], "Exported game state differs on Mesa")
        report["software_replay"] = cross
    save(out / "walkthrough.json", report)
    print("Verified two players on the same board, a four-step handback and exact replay.", out)
    return report


def check_library(admin, wall, key, status, report, out):
    """Read, tag, verify and open the save without changing the live source or the OBS audience."""
    before = status()["source"]
    screen = wall.locator(".solo canvas[data-painted]")
    expect(screen).to_have_count(1)
    before_picture = screen.get_attribute("data-painted")
    click(admin, "library")
    admin.fill("#savedSearch", "Not a known local run")
    expect(admin.locator("#savedRows")).to_contain_text("No saved runs")
    admin.fill("#savedSearch", key)
    click(admin, "saved-detail")
    admin.fill("#runLabel", "Inspect tile route")
    admin.select_option("#runStatus", "investigating")
    action(admin, "classify")
    expect(admin.locator(".savedDetail")).to_contain_text("Details saved")
    expect(admin.locator("#runStatus")).to_have_value("investigating")
    action(admin, "verify-save")
    expect(admin.locator(".savedDetail")).to_contain_text("Both file checksums match")
    for width in (320, 390, 1280):
        admin.set_viewport_size({"width": width, "height": 880})
        ensure(
            admin.evaluate("""() => {
          const d = document.querySelector("dialog")
          return d.scrollWidth <= d.clientWidth && document.documentElement.scrollWidth <= innerWidth
        }"""),
            "Library overflow",
        )
    admin.screenshot(path=out / "run-details.png")
    click(admin, "forget-confirm")
    admin.get_by_role("button", name="Cancel", exact=True).click()
    action(admin, "open-save")
    admin.wait_for_selector('[data-do="close-save"]:enabled')
    reviewed = status()
    ensure(
        reviewed["archived"] and reviewed["inspection"]["sha"] == report["handoff"]["sha"],
        "Saved game mismatch",
    )
    ensure(screen.get_attribute("data-painted") == before_picture, "The saved game leaked to OBS")
    locked = subprocess.run([CLI, "forget", key], capture_output=True, timeout=15)
    ensure(locked.returncode == 2 and b"in use" in locked.stderr, "Unlocked review")
    action(admin, "close-save")
    admin.wait_for_selector('[data-do="share"]:enabled')
    ensure(status()["source"]["sha"] == before["sha"], "Source changed during private review")
    report.update(library_tagged=True, archive_verified=True, private_review=True)


def reopen(key, out, pics, report):
    with studio(out / "review.log", False, review=key) as (cli, _), sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            admin = browser.new_page(viewport={"width": 1280, "height": 880})
            admin.set_default_timeout(120000)
            admin.goto(cli("link"))
            admin.wait_for_selector('[data-do="move"]:enabled')
            state = json.loads(cli("status"))
            ensure(
                state["archived"] and state["inspection"]["sha"] == report["handoff"]["sha"],
                "Saved return drift",
            )
            ensure(state["source"]["sha"] == report["start"]["sha"], "Saved start drift")
            expect(admin.locator("[data-do=present]")).to_have_count(0)
            pics.still(admin, "reopened")
            action(admin, "move", key="ArrowRight")
            ensure(
                json.loads(cli("status"))["inspection"]["field"] == report["advanced"],
                "Saved continuation changed",
            )
            action(admin, "take")
            expect(admin.locator(".padInfo")).to_contain_text("Move 5")
            action(admin, "test")
            admin.wait_for_selector(".verdict.pass")
            report["verified_after_restart"] = True
        finally:
            browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / ".build/startrail-walkthrough")
    parser.add_argument("--preview", action="store_true")
    parser.add_argument(
        "--archive",
        action="store_true",
        help="Save and re-import both VMs, verify and delete the test save",
    )
    args = parser.parse_args()
    exercise(args.out, preview=args.preview, archive=args.archive)
