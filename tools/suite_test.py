"""Fill a 64-batch selection with native software games, reload during testing and verify both exports."""

import argparse
import asyncio
import json
import tempfile
import time
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET

from playwright.sync_api import expect, sync_playwright

from serve import cases, replay, results
from serve.bundle import Bundle
from serve.game import ROOT
from serve.preview import Preview
from tools.games_test import pixels
from tools.prove import ensure, save
from tools.walkthrough import action, click, studio

GAME = ROOT / ".build/startrail"


async def record_variants(state):
    """Record one real move on each board. Use distinct notes to test the private lookup."""
    bundle = Bundle.read(GAME)
    with patch.object(results, "FOLDER", state / "results"):
        async with Preview(fast=True, bundle=bundle) as engine:
            for variant in range(cases.MAX_CASES):
                game = await engine.start(variant=variant)
                start = await game.capture()
                await game.act("move", 3, stream=False)
                returned = await game.capture()
                fixture = replay.export(bundle, start, returned)
                results.save(
                    {
                        "title": bundle.title,
                        "controls": list(bundle.controls),
                        "prompt": f"Board {variant}",
                        "engine": engine.label,
                        "joined": 1,
                        "runs": 1,
                        "reports": [
                            {
                                "id": f"{variant:010x}",
                                "author": "Test player",
                                "note": f"Private board note {variant}",
                                "when": int(time.time() * 1000),
                                "verification": "untested",
                                "fixture": fixture,
                            }
                        ],
                    }
                )
                await game.close()
                await engine.discard(start)
                await engine.discard(returned)
            ensure(not engine.machines and not engine.points, "Recording left a game open")


def run(out):
    out.mkdir(parents=True, exist_ok=True)
    count = cases.MAX_CASES
    errors = []
    with tempfile.TemporaryDirectory(dir=out) as folder:
        state = Path(folder)
        asyncio.run(record_variants(state))
        print(f"Recorded {count} Startrail variants in individual batches.", flush=True)
        with (
            studio(out / "studio.log", True, fast=True, state_dir=state, game=GAME) as (cli, _),
            sync_playwright() as pw,
        ):
            browser = pw.chromium.launch()
            admin, wall = browser.new_page(), browser.new_page()
            for tab, command in ((admin, "link"), (wall, "wall")):
                tab.on("pageerror", lambda exc: errors.append(exc.name))
                tab.set_default_timeout(90000)
                tab.goto(cli(command))
            initial = pixels(wall)
            admin.wait_for_selector('[data-do="share"]:enabled')
            click(admin, "results")
            expect(admin.locator(".savedRow")).to_have_count(count)
            click(admin, "result-open")
            click(admin, "result-combine")
            admin.locator("#toggleBatches").click()
            click(admin, "result-preview")
            expect(admin.locator(".metricsRow dd")).to_have_text([str(count)] * 3)
            with admin.expect_download() as download:
                click(admin, "result-download")
            archive = out / "boards.zip"
            download.value.save_as(archive)
            with zipfile.ZipFile(archive) as zipped:
                names = zipped.namelist()
                variants = [json.loads(zipped.read(name))["variant"] for name in names]
            ensure(sorted(variants) == list(range(count)), "Missing or repeated board")

            def launch():
                click(admin, "result-check")
                admin.check("#strictPixels")
                click(admin, "result-run")
                admin.wait_for_selector('[data-do="result-stop"]')

            launch()
            click(admin, "result-stop")
            expect(admin.locator("#dialogTitle")).to_have_text("Tests stopped", timeout=30000)
            expect(admin.locator('[data-do="result-junit"]')).to_have_count(0)
            click(admin, "result-open")
            launch()
            admin.reload()
            admin.wait_for_selector('[data-do="share"]:enabled')
            click(admin, "results")
            click(admin, "result-last")
            expect(admin.locator("#dialogTitle")).to_have_text(f"{count} of {count} passed")
            expect(admin.locator(".resultRow")).to_have_count(count)
            with admin.expect_download() as download:
                click(admin, "result-junit")
            report = out / "boards.xml"
            download.value.save_as(report)
            document = ET.parse(report)
            ensure([r.get("name") for r in document.findall("testcase")] == names, "Test ordering changed")
            observations = document.findall("testcase/system-out")
            ensure(len(observations) == count, "JUnit omitted individual game observations")
            for item in observations:
                row = json.loads(item.text)
                ensure(
                    row["strict_pixels"] and row["initial_frame_equal"] and row["frame_equal"],
                    "Image drift",
                )
            for index in (0, count - 1):
                admin.locator('[data-do="result-feedback"]').nth(index).click()
                expect(admin.locator(".resultNote")).to_have_text(f"Private board note {variants[index]}")
                click(admin, "result-last")
            action(admin, "result-history-save")
            admin.wait_for_selector('[data-do="result-history-rerun"]')
            admin.reload()
            admin.wait_for_selector('[data-do="share"]:enabled')
            click(admin, "results")
            click(admin, "result-history")
            click(admin, "result-history-open")
            expect(admin.locator(".resultRow")).to_have_count(count)
            with admin.expect_download() as download:
                click(admin, "result-junit")
            saved = out / "retained.xml"
            download.value.save_as(saved)
            ensure(saved.read_bytes() == report.read_bytes(), "Saved JUnit changed")
            click(admin, "result-history-rerun")
            expect(admin.locator("#strictPixels")).to_be_checked()
            click(admin, "result-run")
            admin.wait_for_selector('[data-do="result-history-save"]', timeout=180000)
            action(admin, "result-history-save")
            click(admin, "result-history-compare")
            expect(admin.locator(".checkDelta")).to_contain_text(
                f"0 newly failing · 0 fixed · {count} unchanged"
            )
            admin.locator('[data-do="result-history-feedback"]').last.click()
            expect(admin.locator(".resultNote")).to_have_text(f"Private board note {variants[-1]}")
            ensure(initial == pixels(wall) == pixels(admin), "Suite changed the live source")
            for item in (report, archive):
                data = item.read_bytes()
                ensure(
                    b"Private board note" not in data and b"Test player" not in data,
                    "Private report in download",
                )
            ensure(not errors, "Browser error during recovery")
            browser.close()
    save(
        out / "selection.json",
        {
            "timestamp": datetime.now(UTC).isoformat(),
            "hardware": False,
            "strict_passes": len(names),
            "stop_verified": True,
            "reloaded_while_running": True,
            "matching_junit": True,
            "retained_junit_identical": True,
            "unchanged_after_rerun": count,
            "verified_first_and_last_reports": True,
            "unchanged_source": True,
        },
    )
    print(f"Stopped cleanly, ran {count} strict cases across a reload and verified the ZIP and JUnit.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / ".build/suite-limit")
    run(parser.parse_args().out.resolve())
