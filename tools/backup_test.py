"""Rehearse restoration into an empty state directory. Keep credentials and game data out of evidence."""

import argparse
import json
import os
import shutil
import subprocess
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from serve.game import ROOT
from tools.prove import ensure, save
from tools.walkthrough import CLI, action, click, studio

GAME = ROOT / ".build/startrail"


def capture(browser, out, source, hardware):
    with studio(
        out / "capture.log", not hardware, fast=True, game=GAME, options=("--seats", "1"), state_dir=source
    ) as (cli, _):
        admin = browser.new_page()
        admin.set_default_timeout(240000)
        admin.goto(cli("link"))
        admin.wait_for_selector('[data-do="move"]:enabled')
        action(admin, "move", key="3")
        player = browser.new_page()
        player.set_default_timeout(90000)
        player.goto(cli("share"))
        player.wait_for_selector('[data-do="move"]:enabled')
        action(player, "move", key="2")
        click(player, "report-note")
        player.fill("#message", "Preserve this exact board.")
        action(player, "report")
        admin.wait_for_selector('[data-do="take"]:enabled')
        click(admin, "results")
        action(admin, "save-results")
        expect(admin.locator(".resultRow")).to_have_count(1)
        click(admin, "close")
        action(admin, "take")
        admin.wait_for_selector('[data-do="move"]:enabled')
        state = json.loads(cli("status"))
        run = state["room"]["reports"][0]
        ensure(run["handoff"]["sha"] == state["inspection"]["sha"], "Capture drift")
        data = {"start": state["source"]["sha"], "returned": run["handoff"]["sha"]}
        if hardware:
            click(admin, "keep-confirm")
            action(admin, "keep")
            expect(admin.locator("#invite")).to_have_value("./ptm review " + run["id"])
            click(admin, "close")
            action(admin, "move", key="3")
            data["continued"] = json.loads(cli("status"))["inspection"]["sha"]
        action(admin, "back")
        click(admin, "end-confirm")
        action(admin, "end")
        click(admin, "results")
        click(admin, "result-open")
        click(admin, "result-check")
        admin.check("#strictPixels")
        action(admin, "result-run")
        expect(admin.locator("#dialog")).to_contain_text("1 of 1 passed", timeout=20000)
        action(admin, "result-history-save")
        admin.wait_for_selector('[data-do="result-history-rerun"]')
        player.close()
        admin.close()
    return run["id"], data


def reopen(browser, out, fresh, key, frames):
    with studio(out / "reopened.log", False, review=key, state_dir=fresh) as (cli, _):
        admin = browser.new_page()
        admin.set_default_timeout(240000)
        admin.goto(cli("link"))
        admin.wait_for_selector('[data-do="move"]:enabled')
        state = json.loads(cli("status"))
        ensure(state["archived"] and state["source"]["sha"] == frames["start"], "Start changed")
        ensure(state["inspection"]["sha"] == frames["returned"], "Return changed")
        ensure(state["room"]["reports"][0]["note"] == "Preserve this exact board.", "Missing report")
        action(admin, "move", key="3")
        ensure(json.loads(cli("status"))["inspection"]["sha"] == frames["continued"], "Next move changed")
        admin.close()


def exercise(browser, out, hardware):
    started = time.monotonic()
    private = Path(tempfile.mkdtemp(dir=out, prefix="disposable-"))
    source, backup, fresh = private / "original", private / "snapshot", private / "restored"
    report = {"timestamp": datetime.now(UTC).isoformat(), "hardware": hardware}

    def command(folder, *args):
        proc = subprocess.run(
            [CLI, *args],
            cwd=private,
            capture_output=True,
            text=True,
            env={**os.environ, "PTM_STATE_DIR": str(folder), "QUAY_FAST": "1"},
            timeout=480,
        )
        ensure(proc.returncode == 0, f"{args[0]} failed: {proc.stderr[-500:]}")
        return proc.stdout

    key, frames = capture(browser, out, source, hardware)
    ensure(not list((source / "workers").glob("ptm-*")), "Original resources remain")
    result = command(source, "results").split()[0]
    check = command(source, "history").split()[0]
    command(source, "export-check", check, "before.xml")
    small = private / "feedback"
    cases = private / "report-only"
    lightweight = json.loads(command(source, "backup", small.name, "--results-only"))
    ensure(lightweight["runs"] == 0 and not list((small / "library").iterdir()), "VM in results backup")
    ensure(lightweight["checks"] == lightweight["result_sets"] == 1, "Results backup incomplete")
    pinned = (small.name, "--sha256", lightweight["metadata_sha256"])
    listed = command(cases, "verify-backup", *pinned, "--list")
    index = json.loads(listed)["inventory"]
    ensure(
        not cases.exists()
        and index["checks"][0]["result_ids"] == [result]
        and index["result_sets"][0]["id"] == result
        and "Preserve this exact board." not in listed,
        "Unsafe or incomplete backup index",
    )
    command(cases, "restore", *pinned, "--check", check)
    ensure(not command(cases, "results") and not (cases / "library").exists(), "Copied unrelated data")
    command(cases, "export-check", check, "selected.xml")
    ensure((private / "before.xml").read_bytes() == (private / "selected.xml").read_bytes(), "Wrong test")
    command(cases, "restore", *pinned, "--result", result)
    ensure(result in command(cases, "results"), "Failed to add the selected batch")
    report.update(results_only_bytes=lightweight["bytes"], selected_report=True, selected_batch=True)
    start = time.monotonic()
    data = json.loads(command(source, "backup", backup.name))
    ensure(
        data["runs"] == int(hardware) and data["result_sets"] == data["checks"] == 1, "Incomplete backup"
    )
    report["backup_ms"] = round((time.monotonic() - start) * 1000)
    report["bytes"] = data["bytes"]
    print(f"Created and checked {data['bytes']} bytes.", flush=True)
    # Make the original directory unavailable, including all old credentials and leases.
    source.rename(private / "unavailable")
    ensure(json.loads(command(fresh, "verify-backup", backup.name)) == data, "Different manifest")
    remaining = json.loads(command(cases, "restore", backup.name, "--results-only", "--dry-run"))
    ensure(remaining["new_bytes"] == remaining["selected_runs"] == 0, "Selected an unrelated game")
    if hardware:
        match = json.loads(command(cases, "restore", backup.name, "--run", key, "--dry-run"))
        ensure(match["new_runs"] == 1 and match["selected_result_sets"] == 0, "Wrong game selected")
        report["selected_run_bytes"] = match["new_bytes"]
    plan = json.loads(command(fresh, "restore", backup.name, "--dry-run"))
    ensure(not fresh.exists() and plan["new_bytes"] == data["bytes"], "Dry-run wrote files or skipped data")
    start = time.monotonic()
    restored = json.loads(command(fresh, "restore", backup.name))
    ensure(restored == plan | {"dry_run": False}, "Restore differed from the plan")
    report["restore_ms"] = round((time.monotonic() - start) * 1000)
    ensure(json.loads(command(fresh, "restore", backup.name))["new_bytes"] == 0, "Retry rewrote files")
    report.update(dry_run=True, verified=True, retry_skipped=True)
    command(fresh, "export-check", check, "after.xml")
    ensure((private / "before.xml").read_bytes() == (private / "after.xml").read_bytes(), "JUnit changed")
    report["saved_junit_identical"] = True
    print("Verified, restored and retried in empty storage.", flush=True)
    if hardware:
        command(fresh, "verify", key)
        reopen(browser, out, fresh, key, frames)
        report["matched_frames"] = frames
        print("Restored start, return and next move match.", flush=True)
    command(fresh, "export-results", result, "tests.zip")
    suite = json.loads(
        command(fresh, "suite", "tests.zip", "--game", GAME, "--strict-pixels" if hardware else "--preview")
    )
    ensure(suite["passed"] == 1 and len(suite["cases"]) == 1, "Restored fixture failed")
    report["regression_passed"] = True
    ensure(not list((fresh / "workers").glob("ptm-*")), "Restored resources remain")
    shutil.rmtree(private)
    report["total_ms"] = round((time.monotonic() - started) * 1000)
    save(out / "backup.json", report)
    print("Saved regression passed after restore. Disposable files removed.", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hardware", action="store_true")
    parser.add_argument("--out", type=Path, default=ROOT / ".build/backup-test")
    args = parser.parse_args()
    args.out = args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            exercise(browser, args.out, args.hardware)
        finally:
            browser.close()
