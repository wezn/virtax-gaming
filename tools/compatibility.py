"""Run one complete playtest in each selected browser, optionally with local axe-core checks."""

import argparse
import re
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from serve.game import ROOT
from tools.prove import ensure, save
from tools.walkthrough import action, click, studio


def exercise(browser, engine, out, axe=None):
    errors, violations, checked = [], [], []

    def page(url, width):
        p = browser.new_page(viewport={"width": width, "height": 846}, reduced_motion="reduce")
        p.set_default_timeout(30000)
        p.on("pageerror", lambda e: errors.append(e.name))
        if axe:
            p.add_init_script(path=axe)
        p.goto(url)
        p.wait_for_function("!location.hash")
        return p

    def audit(p, name, *, small=False):
        p.evaluate("document.fonts.ready")
        original = p.viewport_size
        if small:
            for width in (320, 375, 568, 768, 1024):
                p.set_viewport_size({"width": width, "height": 800})
                fits = p.evaluate("""() => document.documentElement.scrollWidth <= innerWidth + 1 &&
                    [...document.querySelectorAll('dialog[open],button')].every(el =>
                    !el.getClientRects().length || el.scrollWidth <= el.clientWidth + 2)""")
                if not fits:
                    violations.append({"view": name, "rule": "horizontal-overflow", "width": width})
            p.set_viewport_size(original)
        if axe:
            issues = p.evaluate("""async () => {
               const {violations} = await axe.run(document, {
                 runOnly: {type: 'tag', values: ['wcag2a','wcag2aa','wcag21a','wcag21aa','wcag22aa']},
                 resultTypes: ['violations']
               })
               return violations.map(i=>({rule:i.id,targets:i.nodes.map(n=>n.target.join(' '))}))
            }""")
            violations.extend({"view": name, **issue} for issue in issues)
        checked.append(name)
        if engine == "chromium":
            p.screenshot(path=out / (name + ".png"), animations="disabled")

    out.mkdir(parents=True, exist_ok=True)
    with (
        tempfile.TemporaryDirectory(dir=out) as state,
        studio(
            out / "studio.log",
            True,
            fast=True,
            options=("--seats", "1", "--queue", "2", "--ready-seconds", "120"),
            state_dir=Path(state),
        ) as (cli, _),
    ):
        admin = page(cli("link"), 1280)
        admin.wait_for_selector('[data-do="share"]:enabled')
        frame = admin.locator("canvas[data-frame='0']")
        expect(frame).to_have_attribute("data-painted", re.compile(r"\d+"))
        audit(admin, "studio", small=True)
        click(admin, "setup")
        expect(admin.locator(".setupSteps")).to_contain_text("This computer only")
        admin.locator(".setupSteps summary").click()
        audit(admin, "stream-setup", small=True)
        admin.keyboard.press("Escape")
        click(admin, "games")
        audit(admin, "trusted-builds", small=True)
        admin.locator("button.gameChoice:enabled").first.click()
        audit(admin, "confirm-game", small=True)
        admin.keyboard.press("Escape")
        click(admin, "health")
        admin.wait_for_selector(".healthPanel")
        click(admin, "check-viewer")
        expect(admin.locator(".viewerCheck [role=status]")).to_contain_text("Local check passed")
        audit(admin, "health", small=True)
        check_url = admin.locator(".viewerCheck .deviceLink").get_attribute("href")
        ensure(check_url.endswith("/check") and "#" not in check_url, "Unexpected viewer diagnostic link")
        phone = page(check_url + "#discard-this-fragment", 390)
        ensure(phone.url == check_url, "Kept a fragment on the connection check")
        button = phone.locator("#testConnection")
        status = phone.locator("#checkResult")
        expect(button).to_be_enabled()
        audit(phone, "device-check", small=True)
        phone.route("**/ready", lambda route: route.fulfill(status=503, json={"ready": False}), times=1)
        button.click()
        expect(phone.locator("#studioResult")).to_have_text("Not ready")
        expect(phone.locator("#liveResult")).to_have_text("Skipped")
        audit(phone, "device-check-unavailable", small=True)
        phone.route("**/ready", lambda route: route.fulfill(status=200, body="unknown page"), times=1)
        button.click()
        expect(phone.locator("#studioResult")).to_have_text("Unreachable")
        expect(status).not_to_contain_text("unknown page")
        audit(phone, "device-check-offline", small=True)
        button.click()
        expect(status).to_contain_text("Connection passed")
        audit(phone, "device-check-passed", small=True)
        phone.route_web_socket("**/api/live", lambda ws: ws.on_message(lambda _: ws.send('{"retry":true}')))
        phone.reload()
        button.click()
        expect(phone.locator("#liveResult")).to_have_text("Failed")
        expect(status).to_contain_text("another network")
        audit(phone, "device-check-blocked", small=True)
        phone.close()
        admin.keyboard.press("Escape")
        expect(admin.locator("dialog")).not_to_be_visible()
        click(admin, "wall")
        expect(admin.locator("#streamStatus")).to_have_text("No stream view connected")
        audit(admin, "stream-idle", small=True)
        wall = page(cli("wall"), 1504)
        expect(admin.locator("#streamStatus")).to_have_text("1 stream view connected")
        audit(admin, "stream-connected", small=True)
        admin.keyboard.press("Escape")
        lobby = page(cli("lobby"), 390)
        lobby.wait_for_selector(".lobbyWait")
        expect(lobby.locator(".deviceLink")).to_have_attribute("href", "/check")
        expect(lobby.locator(".deviceLink")).to_have_attribute("rel", "noopener noreferrer")
        audit(lobby, "lobby", small=True)
        click(admin, "lobby")
        admin.wait_for_selector('[data-do="lobby-keep-confirm"]')
        audit(admin, "lobby-controls", small=True)
        click(admin, "lobby-keep-confirm")
        audit(admin, "keep-lobby", small=True)
        action(admin, "lobby-keep")
        expect(admin.locator("[data-lobby]")).to_contain_text("Link kept")
        audit(admin, "kept-lobby", small=True)
        admin.keyboard.press("Escape")
        admin.wait_for_selector('[data-do="share-lobby"]:enabled')
        audit(admin, "share-to-lobby", small=True)
        invite = cli("share")
        cli("list-room")
        lobby.wait_for_selector("#enterRound:enabled")
        expect(lobby.locator(".deviceLink")).to_have_attribute("href", "/check")
        audit(lobby, "listed", small=True)
        lobby.locator("#enterRound").click()
        lobby.wait_for_selector("#power:enabled")
        active = lobby
        queued = page(invite, 375)
        queued.wait_for_selector(".queue")
        audit(queued, "queued", small=True)
        click(queued, "sharing")
        expect(queued.locator("#dialog")).to_contain_text("exported tests")
        audit(queued, "sharing", small=True)
        expect(wall.locator(".tile")).to_have_count(2)
        audit(wall, "wall")
        audit(active, "player", small=True)
        expect(active.locator(".playDisclosure")).to_contain_text("may appear on stream")
        active.locator("#power").focus()
        for _ in range(6):
            active.keyboard.press("ArrowRight")
        expect(active.locator("#power")).to_have_value("85")
        active.locator('[data-do="dash"]').focus()
        active.keyboard.press("Enter")
        active.wait_for_selector('[data-do="report-note"]:enabled')
        audit(active, "return", small=True)
        click(active, "report-note")
        expect(active.locator("#message")).to_be_focused()
        note = "Text stays in the private studio."
        active.fill("#message", note)
        audit(active, "draft", small=True)
        active.reload()
        active.wait_for_selector('[data-do="report-note"]:enabled')
        click(active, "report-note")
        expect(active.locator("#message")).to_have_value(note)
        action(active, "report")
        expect(active.locator(".submitted")).to_contain_text("Run sent")
        queued.wait_for_selector('[data-do="start-turn"]:enabled')
        expect(queued.locator("#dialog")).to_be_hidden()
        audit(queued, "turn-offer", small=True)
        queued.locator('[data-do="start-turn"]').focus()
        action(queued, "start-turn", key="Enter")
        queued.wait_for_selector("#power:enabled")
        audit(active, "sent", small=True)
        expect(active.locator(".submitted button")).to_have_text("Back to lobby")
        expect(active.locator("[data-until]")).to_have_count(0)
        click(active, "leave")
        active.wait_for_selector("#enterRound")
        expect(active.locator("#enterRound")).to_contain_text("Join the queue again")
        expect(active.locator(".lobbySent")).to_contain_text("Run sent")
        ensure(active.evaluate("!sessionStorage.getItem('ptm.seat')"), "A stale seat survived the return")
        audit(active, "back-in-lobby", small=True)
        audit(queued, "promoted")
        expect(queued.locator("#power")).to_have_value("55")
        click(admin, "access")
        admin.wait_for_selector(".roomControls")
        audit(admin, "controls", small=True)
        click(admin, "close")
        audit(admin, "live", small=True)
        action(admin, "take")
        admin.wait_for_selector('[data-do="test"]:enabled')
        audit(admin, "review", small=True)
        expect(wall.locator("body")).not_to_contain_text(note)
        action(admin, "back")
        click(admin, "end-confirm")
        audit(admin, "save-and-end", small=True)
        click(admin, "close")
        click(admin, "results")
        click(admin, "result-auto")
        audit(admin, "auto-batches", small=True)
        action(admin, "result-auto-on")
        admin.wait_for_selector('[data-do="result-auto-off"]')
        audit(admin, "auto-enabled", small=True)
        action(admin, "result-auto-off")
        admin.wait_for_selector('[data-do="result-auto"]')
        action(admin, "save-results")
        expect(admin.locator(".resultRow")).to_have_count(1)
        audit(admin, "results", small=True)
        click(admin, "result-back")
        click(admin, "result-collect")
        audit(admin, "collect", small=True)
        action(admin, "collect-results")
        expect(admin.locator(".resultRow")).to_have_count(1)
        audit(admin, "collected", small=True)
        click(admin, "close")
        action(queued, "dash")
        click(queued, "report-note")
        action(queued, "report")
        expect(admin.locator(".return")).to_have_count(1)
        click(admin, "end-confirm")
        action(admin, "save-end")
        expect(queued.locator(".blank")).to_contain_text("Thanks for playing")
        audit(queued, "closed", small=True)
        click(admin, "results")
        click(admin, "result-find")
        expect(admin.locator("#feedbackCount")).to_contain_text("2 reports")
        admin.select_option("#feedbackFilter", "notes")
        expect(admin.locator("#feedbackCount")).to_have_text("1 report · 1 case")
        audit(admin, "feedback-search", small=True)
        admin.locator(".feedbackMatch").click()
        expect(admin.locator(".feedbackNotes .resultNote")).to_have_text(note)
        audit(admin, "feedback-group", small=True)
        admin.locator("[data-matches]").click()
        expect(admin.locator("#feedbackFilter")).to_have_value("notes")
        click(admin, "result-back")
        click(admin, "result-open")
        admin.wait_for_selector('[data-do="result-check"]:enabled')
        audit(admin, "saved-details", small=True)
        click(admin, "result-combine")
        admin.wait_for_selector("#pickBatches")
        admin.locator("#pickBatches input:not(:checked)").check()
        audit(admin, "choose-batches", small=True)
        click(admin, "result-preview")
        expect(admin.locator("#dialogTitle")).to_contain_text("Combined tests")
        audit(admin, "combined", small=True)
        click(admin, "result-check")
        audit(admin, "confirm-tests", small=True)
        action(admin, "result-run")
        expect(admin.locator("#dialog")).to_contain_text("2 of 2 passed")
        audit(admin, "test-report", small=True)
        click(admin, "result-feedback")
        expect(admin.locator("#dialogTitle")).to_contain_text("Player reports for test")
        audit(admin, "test-feedback", small=True)
        click(admin, "result-last")
        click(admin, "result-back")
        admin.wait_for_selector('[data-do="result-last"]')
        audit(admin, "reopen-report", small=True)
        click(admin, "result-last")
        action(admin, "result-history-save")
        admin.wait_for_selector('[data-do="result-history-rerun"]')
        audit(admin, "saved-report", small=True)
        click(admin, "result-history")
        expect(admin.locator("#dialogTitle")).to_have_text("Test history")
        audit(admin, "history", small=True)
        click(admin, "result-history-open")
        click(admin, "result-history-rerun")
        action(admin, "result-run")
        expect(admin.locator("#dialog")).to_contain_text("2 of 2 passed")
        action(admin, "result-history-save")
        click(admin, "result-history-compare")
        expect(admin.locator(".checkDelta")).to_contain_text("2 unchanged")
        audit(admin, "compare-reports", small=True)
        click(admin, "result-history-delete")
        audit(admin, "delete-report", small=True)
        action(admin, "result-history-forget")
        expect(admin.locator(".savedRow")).to_have_count(1)
        for p in (queued, active, admin, wall):
            p.close()
    report = {
        "browser": engine,
        "version": browser.version,
        "checked": checked,
        "axe": bool(axe),
        "violations": violations,
        "errors": errors,
    }
    save(out / "compatibility.json", report)
    print(
        f"{engine} {browser.version} checked {len(checked)} views. {len(violations)} issues, {len(errors)} exceptions.",
        flush=True,
    )
    return not errors and not violations


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--engines", nargs="+", choices=("chromium", "firefox", "webkit"), default=["chromium"]
    )
    parser.add_argument("--out", type=Path, default=ROOT / ".build/compatibility")
    parser.add_argument("--axe", type=Path, help="Path to a local axe.min.js")
    args = parser.parse_args()
    failed = []
    with sync_playwright() as pw:
        for name in args.engines:
            browser = getattr(pw, name).launch()
            try:
                if not exercise(browser, name, args.out.resolve() / name, args.axe):
                    failed.append(name)
            finally:
                browser.close()
    ensure(not failed, "See compatibility reports for " + ", ".join(failed))
