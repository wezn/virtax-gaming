"""Build an independent game, stage it, finish a viewer's puzzle and check the downloaded test."""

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
from serve.results import read_file
from tools.prove import ensure, save
from tools.walkthrough import CLI, Pictures, action, click, studio


def exercise(out, *, hardware=False, axe=None):
    out.mkdir(parents=True, exist_ok=True)
    out = out.resolve()
    pics = Pictures(out)
    errors = []
    checked = []
    title = "Signal Cove"
    private = "I found the last switch"
    local = Path(tempfile.mkdtemp(dir=out))
    project = local / "New game"
    build = project / "build"
    state = local / "state"
    env = dict(os.environ, PTM_STATE_DIR=str(state))
    proof = {"timestamp": datetime.now(UTC).isoformat(), "hardware": hardware}

    def command(*args):
        return subprocess.check_output(args, cwd=local, timeout=240, env=env, text=True).strip()

    def inspect(page, name):
        page.evaluate("document.fonts.ready")
        size = page.viewport_size
        for width in (320, 390, 768, 1280):
            page.set_viewport_size({"width": width, "height": 844})
            ensure(page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), "Overflow")
            if name == "phone":
                positions = page.locator('.gamepad [data-do="move"]').evaluate_all(
                    "buttons => buttons.map(b => b.getBoundingClientRect().top)"
                )
                ensure(len(positions) == 3 and len(set(positions)) == 1, "Switches are out of order")
        page.set_viewport_size(size)
        if axe:
            issues = page.evaluate("""async () => (await axe.run(document, {
                runOnly: {type: 'tag', values: ['wcag2a','wcag2aa','wcag21a','wcag21aa','wcag22aa']},
                resultTypes: ['violations']
            })).violations.map(v => v.id)""")
            ensure(not issues, f"{name} accessibility check failed {issues}")
        pics.still(page, name)
        checked.append(name)

    command(CLI, "new-game", project.name)
    command("make", "-C", project)
    with (
        studio(out / "studio.log", not hardware, options=("--seats", "1"), state_dir=state) as (cli, _),
        sync_playwright() as pw,
    ):
        browser = pw.chromium.launch()

        def page(url, *, phone=False):
            p = browser.new_page(viewport={"width": 390 if phone else 1280, "height": 844})
            p.on("pageerror", lambda error: errors.append(error.name))
            if axe:
                p.add_init_script(path=axe)
            p.set_default_timeout(65000)
            p.goto(url)
            p.wait_for_function("!location.hash")
            return p

        def status():
            return json.loads(cli("status"))

        try:
            # The control listener is available while the GPU guest boots.
            admin = page(cli("link"))
            admin.wait_for_selector('[data-do="games"]:enabled')
            original = json.loads(cli("games"))["selected"]
            staged = cli("stage-game", str(build)).split()[-1]
            shutil.rmtree(build)
            cli("switch-game", staged)
            expect(admin.locator("h1")).to_have_text(title)
            admin.wait_for_selector('[data-do="move"]:enabled')
            inspect(admin, "studio")
            initial = status()
            ensure(initial["hardware"] == hardware and initial["selected"] == staged, "Wrong build")
            start = initial["source"]
            lamps = int(start["field"], 16) & 7
            solution = {5: [1, 2, 3], 2: [1, 3], 3: [1, 2], 6: [2, 3]}[lamps]
            action(admin, "share")
            invite = admin.locator("#invite").input_value()
            click(admin, "close")
            viewer = page(invite, phone=True)
            viewer.wait_for_selector('[data-do="move"]:enabled')
            expect(viewer.locator(".question")).to_contain_text("Light all three")
            expect(viewer.locator(".under")).to_contain_text("0 of 5 moves")
            inspect(viewer, "phone")
            for turn, button in enumerate(solution[:-1], 1):
                viewer.wait_for_selector(f'[data-button="{button}"]:enabled')
                action(viewer, "move", key=str(button))
                expect(viewer.locator(".padInfo")).to_contain_text(f"Move {turn}")
            position = status()
            ensure(position["source"]["sha"] == start["sha"], "Viewer changed the source")
            report_frame = position["room"]["seats"][0]["game"]["sha"]
            click(viewer, "report-note")
            viewer.fill("#message", private)
            action(viewer, "report")
            admin.wait_for_selector('[data-do="take"]:enabled')
            action(admin, "take")
            admin.wait_for_selector('[data-do="move"]:enabled')
            ensure(status()["inspection"]["sha"] == report_frame != start["sha"], "Return drifted")
            action(admin, "move", key=str(solution[-1]))
            final = status()["inspection"]
            ensure(final["outcome"] == "won" and final["score"] == 3, "Takeover did not win")
            inspect(admin, "won")
            action(admin, "test")
            admin.wait_for_selector(".verdict.pass")
            with admin.expect_download() as download:
                click(admin, "export-replay")
            fixture = out / "replay.json"
            download.value.save_as(fixture)
            ensure(private not in fixture.read_text(), "Player note leaked into the replay")
            action(admin, "back")
            batch = cli("save-end").split()[-1]
            (row,) = read_file(state / "results" / f"{batch}.json")["data"]["reports"]
            ensure(
                row["note"] == private and row["fixture"] == json.loads(fixture.read_text()),
                "Stored fixture does not match the download",
            )
            cli("switch-game", original)
            cli("unstage-game", staged)
            health = json.loads(cli("health"))
            ensure(
                health["guests"] == health["points"] == 1 and not health["cleanup_pending"],
                "Temporary resources still live",
            )
            proof.update(
                engine=initial["engine"],
                build=staged,
                source=start["sha"],
                returned=report_frame,
                solution=solution,
                takeover=final["sha"],
                outcome=final["outcome"],
            )
            ensure(not errors, f"Browser errors {errors}")
        finally:
            browser.close()
    command("make", "-C", project)
    args = [] if hardware else ["--preview"]
    check = json.loads(command(CLI, "check", fixture, "--game", build, "--strict-pixels", *args))
    ensure(
        check["passed"] and check["same_build"] and check["tested"] == len(solution) - 1,
        "Fresh build did not reproduce the viewer's game",
    )
    proof.update(
        rebuild=check,
        width_checks=[320, 390, 768, 1280],
        views=checked,
        axe=bool(axe),
        browser_errors=errors,
        private_note_verified=True,
        independent_staging=True,
    )
    save(out / "starter.json", proof)
    shutil.rmtree(local)
    print("Independent game built, staged, returned, won and reproduced after a clean rebuild.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hardware", action="store_true")
    parser.add_argument("--out", type=Path, default=ROOT / ".build/starter-test")
    parser.add_argument("--axe", type=Path)
    args = parser.parse_args()
    exercise(args.out, hardware=args.hardware, axe=args.axe)
