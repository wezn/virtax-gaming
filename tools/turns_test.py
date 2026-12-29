"""An unattended tab, a voluntary pass and a fresh game on one disposable seat."""

import argparse
import json
import shutil
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from serve.game import ROOT
from tools.prove import ensure, save
from tools.walkthrough import action, click, studio


def run(out, *, hardware):
    out.mkdir(exist_ok=True, parents=True)
    private = Path(tempfile.mkdtemp(dir=out, prefix="disposable-"))
    report = {"timestamp": datetime.now(UTC).isoformat(), "hardware": hardware}
    errors = []
    options = ("--seats", "1", "--queue", "3", "--turn-seconds", "120", "--ready-seconds", "10")
    with (
        studio(out / "studio.log", not hardware, fast=True, options=options, state_dir=private) as (cli, _),
        sync_playwright() as pw,
    ):
        browser = pw.chromium.launch()

        def page(url, width=375):
            tab = browser.new_page(viewport={"width": width, "height": 790})
            tab.set_default_timeout(60000)
            tab.on("pageerror", lambda err: errors.append(err.name))
            tab.goto(url)
            return tab

        def state():
            return json.loads(cli("status"))["room"]

        creator = page(cli("link"), 1260)
        creator.wait_for_selector("#power:enabled")
        wall = page(cli("wall"), 1504)
        link = cli("share")
        player = page(link)
        player.wait_for_selector("#power:enabled")
        original = state()["start"]["sha"]
        queued = []
        for index in range(3):
            waiting = page(link, 320 if not index else 390)
            expect(waiting.locator(".queue")).to_contain_text(f"#{index + 1} in line")
            expect(waiting.locator(".queue")).to_contain_text("10 seconds")
            queued.append(waiting)
        idle, passing, playing = queued
        click(passing, "sharing")
        expect(passing.locator("#dialog")).to_contain_text("save a copy")
        action(player, "dash")
        click(player, "report-note")
        player.fill("#message", "Private test note")
        action(player, "report")
        expect(player.locator(".submitted")).to_contain_text("Run sent")
        idle.wait_for_selector(".turnOffer")
        offered_at = time.monotonic()
        timer = idle.locator(".turnOffer .timer")
        deadline = int(timer.get_attribute("data-until"))
        expect(idle.locator("#timeWarning")).to_be_hidden()
        expect(wall.locator(".tile").last).to_contain_text("Reserved")
        expect(creator.locator(".seats")).to_contain_text("Waiting to start")
        click(creator, "access")
        expect(creator.locator(".roomControls")).to_contain_text("Waiting to start")
        expect(creator.locator('[data-do="extend-turn"]')).to_have_count(0)
        seat = state()["seats"][0]
        ensure(seat["offered"] and seat["game"]["sha"] == original, "Returned game leaked into offer")
        idle.screenshot(path=out / "offer-320.png")
        idle.wait_for_function(
            """() => Number(document.querySelector('.turnOffer .timer').textContent.split(':')[1]) <= 7"""
        )
        idle.reload()
        idle.wait_for_selector(".turnOffer")
        ensure(abs(int(timer.get_attribute("data-until")) - deadline) <= 5, "Reload extended the offer")
        ensure(state()["seats"][0]["connected"], "Unattended tab has no open socket")
        passing.wait_for_selector(".turnOffer", timeout=17000)
        expect(passing.locator("#dialog")).to_be_hidden()
        elapsed = time.monotonic() - offered_at
        expect(idle.locator(".blank")).to_contain_text("Seat released")
        expect(playing.locator(".queue")).to_contain_text("#1 in line")
        print(
            "Idle browser stayed connected through expiry. The second queued viewer can start.", flush=True
        )
        action(passing, "leave")
        playing.wait_for_selector(".turnOffer")
        playing.screenshot(path=out / "start-390.png")
        action(playing, "start-turn")
        playing.wait_for_selector("#power:enabled")
        expect(creator.locator('[data-do="extend-turn"]')).to_have_count(1)
        expect(creator.locator(".roomControls")).not_to_contain_text("Waiting to start")
        expect(playing.locator(".under .timer")).to_contain_text("01:", timeout=6000)
        expect(wall.locator("body")).not_to_contain_text("Private test note")
        current = state()["seats"][0]
        ensure(
            not current["offered"]
            and current["machine"] == seat["machine"]
            and current["game"]["sha"] == original,
            "An untouched offer should reuse the same clean game",
        )
        action(playing, "dash")
        expect(playing.locator('[data-do="report-note"]')).to_be_enabled()
        expect(player.locator(".submitted")).to_contain_text("Run sent")
        metrics = cli("metrics")
        for result in ("expired", "released", "accepted"):
            ensure(f'ptm_turn_offers_total{{result="{result}"}} 1.0' in metrics, "Incorrect offer counters")
        ensure(not errors and state()["queued"] == 0, "Browser or queue error")
        report.update(
            seats=1,
            players=4,
            offer_seconds=10,
            handoff_ms=round(elapsed * 1000),
            reconnect_preserved_deadline=True,
            expired=1,
            passed=1,
            accepted=1,
            unchanged_guest=True,
            same_start=True,
        )
        browser.close()
    ensure(not list((private / "workers").glob("ptm-*")), "Unreleased studio lease")
    shutil.rmtree(private)
    save(out / "turns.json", report | {"clean_shutdown": True})
    print("The third viewer got the original game after a pass. Counters and cleanup verified.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hardware", action="store_true")
    parser.add_argument("--out", type=Path, default=ROOT / ".build/turns-test")
    args = parser.parse_args()
    run(args.out.resolve(), hardware=args.hardware)
