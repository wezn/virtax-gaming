"""Save a private playtest, stop the studio, reopen results and run the downloaded ZIP."""

import argparse
import json
import os
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from serve.game import ROOT
from tools.prove import ensure, save
from tools.walkthrough import CLI, action, click, studio

GAME = ROOT / ".build/startrail"


def check(browser, out, state, hardware, kit):
    captured = []
    errors = []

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

    with studio(out / "after.log", True, fast=True, state_dir=state) as (cli, _):
        admin = page(cli("link"))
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
        click(admin, "result-delete")
        click(admin, "result-open")
        expect(admin.locator(".resultRow")).to_have_count(3)
        click(admin, "result-delete")
        action(admin, "forget-results")
        expect(admin.locator("#resultRows")).to_contain_text("No playtests saved")
        admin.close()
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
