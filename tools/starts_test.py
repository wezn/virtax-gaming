"""Save named starts on the GPU, restore from a backup and play from the original process."""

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


def exercise(browser, out, axe=None):
    out.mkdir(parents=True, exist_ok=True)
    private = Path(tempfile.mkdtemp(prefix="disposable-", dir=out))
    original = private / "original"
    target = private / "restored"
    backup = private / "backup"
    errors = []
    checked = []

    def tool(state, *cmd):
        env = dict(os.environ, PTM_STATE_DIR=str(state))
        return subprocess.check_output([CLI, *cmd], env=env, timeout=240, text=True).strip()

    def new_page(url):
        page = browser.new_page(viewport={"width": 1280, "height": 900}, reduced_motion="reduce")
        page.set_default_timeout(180000)
        page.on("pageerror", lambda err: errors.append(err.name))
        if axe:
            page.add_init_script(path=axe)
        page.goto(url)
        page.wait_for_function("!location.hash")
        return page

    def inspect(page, view):
        page.evaluate("document.fonts.ready")
        for width in (320, 390, 860, 1280):
            page.set_viewport_size({"width": width, "height": 830})
            ensure(
                page.evaluate("""() => document.documentElement.scrollWidth <= innerWidth + 1 &&
               [...document.querySelectorAll('dialog[open], button, .dialogBody')].every(el =>
                  !el.getClientRects().length || el.scrollWidth <= el.clientWidth + 2)"""),
                f"{view} clipped at {width}px",
            )
            if width in (390, 1280):
                page.screenshot(path=out / f"{view}-{width}.png", animations="disabled")
        if axe:
            findings = page.evaluate("""async () => {
              const {violations} = await axe.run(document, {
               runOnly: {type: 'tag', values: ['wcag2a','wcag2aa','wcag21a','wcag21aa','wcag22aa']},
               resultTypes: ['violations']
              })
              return violations.map(i=>({rule:i.id,targets:i.nodes.map(n=>n.target.join(' '))}))
            }""")
            ensure(not findings, f"{view} axe violations: {findings}")
        checked.append(view)

    def launch(name, path):
        return studio(out / (name + ".log"), False, game=GAME, state_dir=path, options=("--seats", "1"))

    data = {"timestamp": datetime.now(UTC).isoformat(), "hardware": True}
    with launch("capture", original) as (cli, viewer):
        admin = new_page(cli("link"))
        admin.wait_for_selector('[data-do="move"]:enabled')
        wall = new_page(cli("wall"))
        action(admin, "move", key="3")
        first = json.loads(cli("status"))["source"]
        click(admin, "new-start")
        admin.fill("#startLabel", "Before the detour")
        inspect(admin, "save-start")
        action(admin, "save-start")
        admin.wait_for_selector("#startPicture img")
        inspect(admin, "saved-start")
        admin.fill("#runLabel", "First star")
        action(admin, "classify")
        expect(admin.locator("#runLabel")).to_have_value("First star")
        click(admin, "close")
        entry = tool(original, "saved").split()[0]
        ensure("checksum matches" in tool(original, "verify", entry), "Could not verify start")
        ensure(
            browser.new_context()
            .request.get(f"http://127.0.0.1:{viewer}/api/library/{entry}/start/preview")
            .status
            == 404,
            "Preview reached viewer",
        )
        state = json.loads(cli("status"))
        ensure(state["source"]["sha"] == first["sha"] and state["room"] is None, "Source moved")
        print("Saved and verified the first position without a room.", flush=True)
        player = new_page(cli("share"))
        player.wait_for_selector('[data-do="move"]:enabled')
        action(admin, "move", key="2")
        second = json.loads(cli("status"))["source"]
        ensure(first["sha"] != second["sha"], "Expected two positions")
        click(admin, "new-start")
        expect(admin.locator("#startChoice option")).to_have_count(2)
        inspect(admin, "choose-start")
        click(admin, "close")
        shared = cli("save-start", "Shared point", "--shared").split()[-1]
        later = cli("save-start", "Second point").split()[-1]
        ensure(len({entry, shared, later}) == 3, "Saved identity reused")
        state = json.loads(cli("status"))
        ensure(
            state["source"]["sha"] == second["sha"]
            and state["room"]["seats"][0]["game"]["sha"] == first["sha"]
            and not state["room"]["reports"],
            "A save changed a live game",
        )
        action(player, "move", key="4")
        ensure("First star" not in wall.locator("body").inner_text(), "Private label on air")
        for p in (player, admin, wall):
            p.close()
    ensure(not list((original / "workers").glob("ptm-*")), "Original lease survived")
    counts = json.loads(tool(original, "backup", backup))
    ensure(counts["saved_starts"] == counts["runs"] == 3 and not counts["result_sets"], "Missing starts")
    original.rename(private / "unavailable")
    ensure(json.loads(tool(target, "restore", backup, "--dry-run"))["new_starts"] == 3, "Bad dry run")
    ensure(not target.exists(), "Dry run wrote data")
    ensure(json.loads(tool(target, "restore", backup))["new_starts"] == 3, "Incomplete restore")
    ensure(json.loads(tool(target, "restore", backup))["new_bytes"] == 0, "Repeat restore wrote files")
    print("Restored three single snapshots with the original library unavailable.", flush=True)
    with launch("restored", target) as (cli, _):
        admin = new_page(cli("link"))
        admin.wait_for_selector('[data-do="move"]:enabled')
        fresh = json.loads(cli("status"))["source"]
        click(admin, "library")
        admin.fill("#savedSearch", "First star")
        expect(admin.locator(".savedRow")).to_have_count(1)
        click(admin, "saved-detail")
        admin.wait_for_selector("#startPicture img")
        click(admin, "source-choice")
        inspect(admin, "start-confirm")
        action(admin, "source-confirm")
        restored = json.loads(cli("status"))
        ensure(
            restored["source"]["sha"] == first["sha"]
            and restored["source"]["process"] == first["process"] != fresh["process"]
            and restored["previous"]["frame"] == fresh["sha"],
            "Original process or image changed",
        )
        click(admin, "source-choice")
        action(admin, "source-confirm")
        ensure(json.loads(cli("status"))["source"]["sha"] == fresh["sha"], "Undo failed")
        for key, expected in ((shared, first), (later, second)):
            cli("use-start", key)
            current = json.loads(cli("status"))["source"]
            ensure(
                all(current[field] == expected[field] for field in ("sha", "process", "field", "tick")),
                "CLI restored the wrong position",
            )
        tool(target, "forget", later)
        viewer = new_page(cli("share"))
        viewer.wait_for_selector('[data-do="move"]:enabled')
        room = json.loads(cli("status"))["room"]
        ensure(
            room["seats"][0]["game"]["sha"] == room["start"]["sha"] == second["sha"],
            "New player got the wrong start",
        )
        action(viewer, "move", key="3")
        ensure(json.loads(cli("status"))["room"]["runs"] == 1, "Could not play after restoring")
        viewer.close()
        admin.close()
    ensure(not list((target / "workers").glob("ptm-*")) and not errors, "Cleanup or browser failure")
    data.update(
        starts=3,
        backup_bytes=counts["bytes"],
        first=first["sha"],
        second=second["sha"],
        original_process=True,
        restored_player=room["start"]["sha"],
        independent_source=True,
        undo_verified=True,
        clean_shutdown=True,
        views=checked,
        axe=bool(axe),
    )
    shutil.rmtree(private)
    save(out / "starts.json", data)
    print("Process identity, both distinct frames, undo and the next player's game verified.", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / ".build/starts-test")
    parser.add_argument("--axe", type=Path, help="Local axe-core JavaScript")
    args = parser.parse_args()
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            exercise(browser, args.out.resolve(), args.axe)
        finally:
            browser.close()
