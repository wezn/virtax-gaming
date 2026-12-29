"""Exercise the private feedback browser at the 256-batch limit using real software fixtures."""

import argparse
import asyncio
import json
import os
import subprocess
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from serve import cases, results
from serve.game import ROOT, milliseconds
from tools.prove import ensure, save
from tools.suite_test import GAME, record_variants
from tools.walkthrough import CLI, click, studio

NOTE = 'Café lantern <mark id="raw">hello</mark> & ' + ("z" * 197)


def populate(state):
    asyncio.run(record_variants(state))
    with patch.object(results, "FOLDER", state / "results"):
        initial = results.catalogue()["sets"]
        samples = [results.read(record["id"])["data"] for record in initial]
        samples.sort(key=lambda sample: sample["reports"][0]["fixture"]["variant"])
        for record in initial:
            results.forget(record["id"], record["id"])
        count = results.MAX_SETS * 6
        epoch = int(time.time() * 1000) - count
        for n in range(results.MAX_SETS):
            source = samples[n % len(samples)]
            (item,) = source["reports"]
            reports = []
            for player in range(6):
                number = n * 6 + player
                reports.append(
                    item
                    | {
                        "id": f"{number:010x}",
                        "when": epoch + number,
                        "author": f"Pilot {player}",
                        "note": NOTE if number == count - 1 else f"Board report {number}" if player else "",
                    }
                )
            results.save(source | {"reports": reports, "joined": 6, "runs": 6})
        return samples[-1]["reports"][0]["fixture"]


def exercise(out):
    out.mkdir(exist_ok=True, parents=True)
    errors = []
    requests = []
    with tempfile.TemporaryDirectory(dir=out) as folder:
        state = Path(folder)
        expected = populate(state)
        count = 6 * results.MAX_SETS
        print(f"Loaded {count} simulated reports from {cases.MAX_CASES} recorded boards.", flush=True)
        with (
            studio(out / "studio.log", True, fast=True, game=GAME, state_dir=state) as (cli, _),
            sync_playwright() as pw,
        ):
            browser = pw.chromium.launch()
            p = browser.new_page()
            p.on("pageerror", lambda exc: errors.append(exc.name))
            p.set_default_timeout(30000)
            p.goto(cli("link"))
            p.wait_for_selector('[data-do="share"]:enabled')
            expect(p.locator(".serviceWarning")).to_contain_text("Results storage is full")
            p.set_viewport_size({"width": 320, "height": 800})
            p.locator(".serviceWarning").click()
            expect(p.locator(".healthPanel")).to_contain_text("Ready to play")
            expect(p.locator(".healthPanel")).to_contain_text("Results storage is full")
            ensure(p.evaluate("document.documentElement.scrollWidth <= innerWidth"), "Clipped warning")
            p.screenshot(path=out / "full.png")
            p.keyboard.press("Escape")
            p.set_viewport_size({"width": 1280, "height": 800})
            click(p, "results")
            expect(p.locator('[data-storage="results"]')).to_contain_text("Results storage is full")
            expect(p.locator("#resultRows .savedRow")).to_have_count(results.MAX_SETS)
            start = time.monotonic()
            click(p, "result-find")
            summary = p.locator("#feedbackCount")
            expect(summary).to_have_text(f"{count} reports · {cases.MAX_CASES} cases")
            opened = milliseconds(start)
            p.locator('[data-page="1"]').click()
            expect(p.locator(".feedbackPages")).to_contain_text("13\N{EN DASH}24")
            p.locator('[data-page="-1"]').click()
            expect(p.locator(".feedbackPages")).to_contain_text("1\N{EN DASH}12")
            p.locator(".feedbackMatch").first.click()
            expect(p.locator(".feedbackNotes .resultRow")).to_have_count(12)
            p.locator("[data-more]").click()
            expect(p.locator(".feedbackNotes .resultRow")).to_have_count(24)
            expect(p.locator("[data-more]")).to_be_hidden()
            p.locator("[data-matches]").click()
            p.on("request", lambda request: requests.append(request.method))
            p.select_option("#feedbackSort", "recent")
            p.select_option("#feedbackFilter", "notes")
            expect(summary).to_have_text(f"{count - results.MAX_SETS} reports · {cases.MAX_CASES} cases")
            p.fill("#feedbackSearch", "not-a-real-report")
            expect(summary).to_have_text("No reports match these filters.")
            p.fill("#feedbackSearch", "PILOT Cafe\u0301 lantern")
            expect(summary).to_have_text("1 report · 1 case")
            ensure(not requests, "Filter transmitted a request")
            p.locator(".feedbackMatch").click()
            expect(p.locator("#raw")).to_have_count(0)
            expect(p.locator(".resultNote")).to_have_text(NOTE)
            for width in (320, 390, 768, 1280):
                p.set_viewport_size({"width": width, "height": 844})
                ensure(
                    p.evaluate("""() => document.documentElement.scrollWidth <= innerWidth + 1 &&
                    [...document.querySelectorAll('dialog[open],.dialogBody,button')].every(el =>
                    !el.getClientRects().length || el.scrollWidth <= el.clientWidth + 2)"""),
                    "Clipped note",
                )
            with p.expect_download() as download:
                click(p, "result-one")
            path = out / "case.json"
            download.value.save_as(path)
            ensure(path.read_bytes() == results.pack_json(expected), "Different input or a private field")
            ensure(len(requests) == 1, "Unexpected download requests")
            click(p, "result-open")
            expect(p.locator("#dialogTitle")).to_have_text("Playtest details")
            expect(p.locator(".resultNote").last).to_have_text(NOTE)
            click(p, "result-delete")
            click(p, "forget-results")
            expect(p.locator('[data-storage="results"]')).to_contain_text("1 more batch")
            p.keyboard.press("Escape")
            expect(p.locator(".serviceWarning")).to_contain_text("1 more batch")
            health = json.loads(cli("health"))
            ensure(health["results_slots_free"] == 1 and health["ready"], "Stale capacity")
            ensure(not errors, "Feedback browser error")
            browser.close()
        check = json.loads(
            subprocess.check_output(
                [CLI, "check", path, "--game", GAME, "--preview", "--strict-pixels"],
                timeout=60,
                env=dict(os.environ, PTM_STATE_DIR=str(state)),
            )
        )
        ensure(check["passed"] and check["tested"] == 1, "Downloaded case failed its original move")
    save(
        out / "feedback.json",
        {
            "timestamp": datetime.now(UTC).isoformat(),
            "hardware": False,
            "batches": results.MAX_SETS,
            "simulated_reports": count,
            "distinct_boards": cases.MAX_CASES,
            "open_ms": opened,
            "search_requests": 0,
            "verified_note": True,
            "single_fixture_identical": True,
            "strict_replay": check["passed"],
            "full_warning": True,
            "slots_after_removal": health["results_slots_free"],
            "browser_errors": errors,
        },
    )
    print(f"Opened in {opened} ms. Search stayed local. The matching test reproduced both frames.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / ".build/feedback-limit")
    exercise(parser.parse_args().out.resolve())
