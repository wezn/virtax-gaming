"""Exercise opt-in batches and the final save in an isolated studio, including failed expiry."""

import argparse
import json
import shutil
import tempfile
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from xml.etree import ElementTree as ET

from playwright.sync_api import expect, sync_playwright

from serve.game import ROOT
from serve.storage import locked_dir
from tools.prove import ensure, save
from tools.walkthrough import action, click, studio


def run(out, *, hardware, expiry):
    out.mkdir(exist_ok=True, parents=True)
    private = Path(tempfile.mkdtemp(dir=out, prefix="disposable-"))
    report = {"timestamp": datetime.now(UTC).isoformat(), "hardware": hardware}
    errors = []
    options = ("--seats", "1", "--minutes", "1" if expiry else "5")
    if hardware:
        options += ("--recover",)
    with (
        studio(out / "studio.log", not hardware, fast=True, options=options, state_dir=private) as (cli, _),
        sync_playwright() as pw,
    ):
        browser = pw.chromium.launch()

        def page(url, width=390):
            tab = browser.new_page(viewport={"width": width, "height": 840})
            tab.set_default_timeout(120000)
            tab.on("pageerror", lambda err: errors.append(err.name))
            tab.goto(url)
            return tab

        def submit(number):
            person = page(invitation)
            person.wait_for_selector("#power:enabled")
            if number == 8:
                person.locator("#power").focus()
                for _ in range(6):
                    person.keyboard.press("ArrowRight")
                expect(person.locator("#power")).to_have_value("85")
            action(person, "dash")
            click(person, "report-note")
            person.fill("#message", f"Private report {number}")
            action(person, "report")
            expect(person.locator(".submitted")).to_contain_text("Run sent")
            expect(wall.locator("body")).not_to_contain_text("Private report")
            return person

        def state():
            return json.loads(cli("status"))["room"]

        def records():
            return [
                json.loads(item.read_bytes())["data"]["reports"]
                for item in (private / "results").glob("*.json")
            ]

        admin = page(cli("link"), 1280)
        admin.wait_for_selector('[data-do="share"]:enabled')
        wall = page(cli("wall"), 1536)
        invitation = cli("share")
        click(admin, "results")
        click(admin, "result-auto")
        expect(admin.locator("#dialog")).to_contain_text("releases its playable copies")
        admin.screenshot(path=out / "confirm.png")
        action(admin, "result-auto-on")
        expect(admin.locator("#dialog")).to_contain_text("Switch to manual")
        click(admin, "close")
        expect(admin.locator(".batchNotice")).to_be_visible()
        ensure(state()["collection"]["enabled"], "The studio did not enable collection")
        if expiry:
            person = submit(1)
            cli("pause")
            print("Holding the results directory lock through natural room expiry.", flush=True)
            with locked_dir(private / "results"):
                expect(admin.locator("main")).to_contain_text("Reports waiting", timeout=90000)
                expect(person.locator("main")).to_contain_text("Thanks for playing", timeout=10000)
                expect(admin.locator('[data-do="end"]')).to_be_enabled(timeout=30000)
                ensure(not records(), "Write ignored the held lock")
                info = state()
                ensure(not info["active"] and not info["seats"], "Players still live")
                closed = page(invitation)
                expect(closed.locator("main")).to_contain_text("Link expired")
                closed.close()
                ensure(info["collection"]["holding"] and len(info["reports"]) == 1, "Lost expired report")
                admin.screenshot(path=out / "held.png")
                click(admin, "discard-confirm")
                click(admin, "close")
                report.update(expired=True, held_for_retry=True)
            action(admin, "end")
            expect(admin.locator('[data-do="share"]')).to_be_enabled(timeout=25000)
            ensure(not state() and records()[0][0]["note"] == "Private report 1", "Final retry failed")
            print(
                "Access closed on expiry. Released every player and saved the held report on retry.",
                flush=True,
            )
            person.close()
        else:
            click(admin, "results")
            expect(admin.locator("#resultRows")).to_contain_text("No playtests saved")
            for n in range(1, 7):
                person = submit(n)
                action(person, "leave")
                person.close()
            expect(admin.locator(".savedRow")).to_have_count(1, timeout=30000)
            expect(admin.locator("#resultCount")).to_contain_text("1 / 256")
            click(admin, "close")
            expect(admin.locator(".batchNotice")).to_contain_text("6 reports saved", timeout=30000)
            expect(admin.locator(".return")).to_have_count(0)
            info = state()
            ensure(info["active"] and info["collection"]["batches"] == 1, "Unexpected turnover")
            ensure([len(batch) for batch in records()] == [6], "Missing full batch")
            print(
                "Six returns verified on disk. No live returns. The original play link still works.",
                flush=True,
            )
            person = submit(7)
            click(admin, "end-confirm")
            expect(admin.locator("dialog")).to_contain_text("last batch")
            action(admin, "end")
            expect(person.locator(".blank")).to_contain_text("Thanks for playing")
            person.close()
            ensure(state() is None, "Room is still open")
            report["batches"] = sorted(map(len, records()))
            ensure(report["batches"] == [1, 6], "Missing final batch")
            invitation = cli("share")
            ensure(not state()["collection"]["enabled"], "A new room inherited consent")
            person = submit(8)
            click(admin, "end-confirm")
            admin.screenshot(path=out / "save-end.png")
            action(admin, "save-end")
            expect(person.locator(".blank")).to_contain_text("Thanks for playing")
            person.close()
            click(admin, "results")
            expect(admin.locator(".savedRow")).to_have_count(3)
            notes = sorted(item["note"] for batch in records() for item in batch)
            ensure(notes == [f"Private report {n}" for n in range(1, 9)], "Missing or duplicated note")
            report.update(reports=len(notes), consent_reset=True, save_end=True)
            print("Final batch, manual Save and end, and eight unique notes verified.", flush=True)
            click(admin, "result-open")
            click(admin, "result-combine")
            expect(admin.locator("#batchCount")).to_contain_text("1 of 3")
            expect(admin.locator('[data-do="result-preview"]')).to_be_disabled()
            admin.locator("#toggleBatches").click()
            expect(admin.locator("#batchCount")).to_contain_text("3 of 3")
            admin.screenshot(path=out / "pick-batches.png")
            click(admin, "result-preview")
            expect(admin.locator("#dialogTitle")).to_contain_text("Combined tests")
            expect(admin.locator(".metricsRow dd")).to_have_text(["3", "8", "2"])
            admin.screenshot(path=out / "combined.png")
            with admin.expect_download() as download:
                click(admin, "result-download")
            output = out / "combined.zip"
            download.value.save_as(output)
            with zipfile.ZipFile(output) as cases:
                names = cases.namelist()
                ensure(len(names) == 2, "Repeated identical moves in the suite")
                for name in names:
                    ensure(b"Private report" not in cases.read(name), "Exported private notes")
                ensure(
                    {json.loads(cases.read(n))["action"]["dash"] for n in names} == {55, 85}, "Wrong tests"
                )
            click(admin, "result-check")
            action(admin, "result-run")
            expect(admin.locator("#dialog")).to_contain_text("2 of 2 passed", timeout=30000)
            with admin.expect_download() as download:
                click(admin, "result-junit")
            xml = out / "combined.xml"
            download.value.save_as(xml)
            ensure(
                [c.get("name") for c in ET.parse(xml).findall("testcase")] == names, "ZIP/JUnit mismatch"
            )
            ensure("Private report" not in xml.read_text(), "Private note in JUnit")
            traced = []
            for index in range(2):
                admin.locator('[data-do="result-feedback"]').nth(index).click()
                expect(admin.locator("#dialogTitle")).to_have_text(f"Player reports for test {index + 1}")
                traced.extend(admin.locator(".resultNote").all_text_contents())
                expect(wall.locator("body")).not_to_contain_text("Private report")
                click(admin, "result-last")
            ensure(sorted(traced) == notes, "Test details lost or duplicated a player report")
            report["linked_reports"] = len(traced)
            click(admin, "result-open")
            expect(admin.locator("#dialogTitle")).to_contain_text("Combined tests")
            ensure(len(records()) == 3, "A combined run changed the original records")
            report.update(selected_batches=3, distinct_tests=2, matching_junit=True)
            print("Combined eight reports into two tested cases. JUnit and ZIP agree.", flush=True)
        ensure(not errors, "Browser exceptions during save")
        browser.close()
    ensure(not list((private / "workers").glob("ptm-*")), "Worker lease not removed")
    shutil.rmtree(private)
    save(out / "collection.json", report | {"clean_shutdown": True})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hardware", action="store_true")
    parser.add_argument(
        "--expiry", action="store_true", help="Allow a one-minute room to expire under a storage lock"
    )
    parser.add_argument("--out", type=Path, default=ROOT / ".build/collection-test")
    args = parser.parse_args()
    run(args.out.resolve(), hardware=args.hardware, expiry=args.expiry)
