"""Play two linked rounds and reopen an earlier return as the source after shutdown."""

import argparse
import json
import os
import shutil
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from serve.game import ROOT
from tools.prove import ensure, save
from tools.walkthrough import CLI, action, click, studio

GAME = ROOT / ".build/startrail"


def exercise(browser, out, hardware):
    out.mkdir(exist_ok=True, parents=True)
    private = Path(tempfile.mkdtemp(prefix="disposable-", dir=out))
    data = {"timestamp": datetime.now(UTC).isoformat(), "hardware": hardware}
    errors = []

    def open_page(url, width=1280):
        p = browser.new_page(viewport={"width": width, "height": 880})
        p.set_default_timeout(180000)
        p.on("pageerror", lambda err: errors.append(err.name))
        p.goto(url)
        return p

    def capture(page, name):
        original = page.viewport_size
        for width in (320, 390, 840, 1280):
            page.set_viewport_size({"width": width, "height": 880})
            page.evaluate("document.fonts.ready")
            fits = page.evaluate("""() => document.documentElement.scrollWidth<=innerWidth+1 &&
               [...document.querySelectorAll('dialog[open], button')].every(n =>
                !n.getClientRects().length || n.scrollWidth<=n.clientWidth+2)""")
            ensure(fits, f"{name} clipped at {width}")
            if width in (390, 1280):
                page.screenshot(path=out / f"{name}-{width}.png", animations="disabled")
        page.set_viewport_size(original)

    def submit(p, key):
        p.wait_for_selector('[data-do="move"]:enabled')
        action(p, "move", key=key)
        click(p, "report-note")
        p.fill("#message", "Private note from a previous player")
        action(p, "report")
        expect(p.locator(".submitted")).to_contain_text("Run sent")

    def end(admin):
        click(admin, "end-confirm")
        action(admin, "end")
        admin.wait_for_selector('[data-do="share"]:enabled')

    def launch(name):
        return studio(
            out / (name + ".log"),
            not hardware,
            fast=True,
            game=GAME,
            state_dir=private,
            options=("--seats", "2"),
        )

    with launch("live") as (cli, _):

        def status():
            return json.loads(cli("status"))

        admin = open_page(cli("link"))
        admin.wait_for_selector('[data-do="move"]:enabled')
        action(admin, "move", key="3")
        link = cli("share")
        wall = open_page(cli("wall"), 1504)
        first = open_page(link, 390)
        first.wait_for_selector('[data-do="move"]:enabled')
        other = open_page(link, 390)
        other.wait_for_selector('[data-do="move"]:enabled')
        submit(first, "2")
        expect(admin.locator(".return")).to_have_count(1)
        action(admin, "take")
        state = status()
        begin = data["start"] = state["source"]["sha"]
        report = state["room"]["reports"][0]
        returned = data["return"] = report["handoff"]["sha"]
        if hardware:
            click(admin, "keep-confirm")
            action(admin, "keep")
            expect(admin.locator("#invite")).to_have_value("./ptm review " + report["id"])
            click(admin, "close")
        action(admin, "move", key="3")
        selected = data["takeover"] = status()["inspection"]["sha"]
        ensure(len({selected, begin, returned}) == 3, "The three positions must be distinct")
        capture(admin, "choose")
        click(admin, "source-choice")
        expect(admin.locator("dialog")).to_contain_text("visible in OBS")
        capture(admin, "confirm")
        action(admin, "source-confirm")
        expect(admin.locator(".sourceUndo")).to_be_visible()
        capture(admin, "switched")
        state = status()
        ensure(state["source"]["sha"] == selected and state["previous"]["frame"] == begin, "Wrong source")
        ensure(
            state["room"]["start"]["sha"] == begin and state["room"]["seats"][1]["game"]["sha"] == begin,
            "Original room or player changed",
        )
        expect(wall.locator("body")).not_to_contain_text("Private note")
        action(other, "move", key="4")
        ensure(status()["source"]["sha"] == selected, "Another player changed the new source")
        end(admin)
        for p in (first, other):
            p.close()
        new_link = cli("share")
        ensure(new_link != link, "Invitation was reused")
        next_player = open_page(new_link, 390)
        expect(next_player.locator(".padInfo")).to_contain_text("Move 3")
        expect(next_player.locator("body")).not_to_contain_text("Private note")
        state = status()
        ensure(all(seat["game"]["sha"] == selected for seat in state["room"]["seats"]), "New round drift")
        capture(next_player, "next-round")
        submit(next_player, "4")
        action(admin, "take")
        with admin.expect_download() as download:
            click(admin, "export-replay")
        fixture = out / "relay.json"
        download.value.save_as(fixture)
        case = json.loads(fixture.read_bytes())
        ensure(
            case["setup"] == [3, 2, 3]
            and case["pixels"]["start"] == selected
            and case["steps"] == [{"at": 3, "button": 4}],
            "Replay lost the prior route",
        )
        data["setup_moves"] = len(case["setup"])
        data["round_two_start"] = case["pixels"]["start"]
        action(admin, "back")
        click(admin, "source-choice")
        action(admin, "source-confirm")
        state = status()
        ensure(
            state["source"]["sha"] == begin
            and state["room"]["start"]["sha"] == selected
            and not state["previous"],
            "Undo changed the shared start",
        )
        data["undo_independent"] = True
        end(admin)
        for p in (admin, wall, next_player):
            p.close()
    print("Two rounds, independent play and undo matched the selected frames.", flush=True)
    if hardware:
        with launch("reopened") as (cli, _):
            admin = open_page(cli("link"))
            admin.wait_for_selector('[data-do="move"]:enabled')
            fresh = json.loads(cli("status"))["source"]["sha"]
            for which, frame in (("start", begin), ("run", returned)):
                click(admin, "library")
                click(admin, "saved-detail")
                choice = admin.locator(f'button[data-which="{which}"]')
                expect(choice).to_be_enabled()
                if which == "start":
                    capture(admin, "saved")
                choice.click()
                action(admin, "source-confirm")
                state = json.loads(cli("status"))
                ensure(
                    state["source"]["sha"] == frame and state["previous"]["frame"] == fresh,
                    "Saved source differs",
                )
                if which == "run":
                    cli("share")
                    room = json.loads(cli("status"))["room"]
                    ensure(all(s["game"]["sha"] == returned for s in room["seats"]), "Saved return drift")
                    data["restored_round_start"] = room["start"]["sha"]
                    end(admin)
                click(admin, "source-choice")
                action(admin, "source-confirm")
                ensure(json.loads(cli("status"))["source"]["sha"] == fresh, "Unable to undo saved source")
            admin.close()
        print("Both saved snapshots and a third live room matched after a full shutdown.", flush=True)
    proc = subprocess.run(
        [CLI, "check", fixture, "--game", GAME, "--strict-pixels", *(() if hardware else ("--preview",))],
        capture_output=True,
        text=True,
        timeout=240,
        env={**os.environ, "PTM_STATE_DIR": str(private), "QUAY_FAST": "1"},
    )
    ensure(proc.returncode == 0 and json.loads(proc.stdout)["passed"], "New regression failed")
    data["replay_verified"] = True
    ensure(not list((private / "workers").glob("ptm-*")) and not errors, "Cleanup or browser failure")
    shutil.rmtree(private)
    save(out / "rounds.json", data)
    print(
        "The second player's regression reproduced from a new process. Disposable games removed.",
        flush=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hardware", action="store_true")
    parser.add_argument("--out", type=Path, default=ROOT / ".build/relay")
    args = parser.parse_args()
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            exercise(browser, args.out.resolve(), args.hardware)
        finally:
            browser.close()
