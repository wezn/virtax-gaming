"""Rehearse a real handback, including refresh, clipboard denial and tab-storage fallback."""

import argparse
import json
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from serve.game import ROOT
from tools.prove import ensure, save
from tools.walkthrough import action, click, studio


def explore(out, open_studio, check, finish):
    """Play the bundled puzzle without putting a winning route in the walkthrough."""

    def tap(p, col, row):
        board = p.locator("canvas[data-pilot]")
        box = board.bounding_box()
        scale = min(box["width"] / 640, box["height"] / 360)
        board.tap(
            position={
                "x": box["width"] / 2 + (158 + 62 * col - 320) * scale,
                "y": box["height"] / 2 + (58 + 60 * row - 180) * scale,
            }
        )

    with (
        tempfile.TemporaryDirectory(dir=out) as state_dir,
        studio(out / "play.log", True, fast=True, play=True, state_dir=Path(state_dir)) as (cli, _),
    ):

        def status():
            return json.loads(cli("status"))

        p = open_studio(cli("link"))
        pilot = p.locator("canvas[data-pilot]")
        undo = p.locator('[data-do="undo"]')
        expect(undo).to_be_disabled()
        check(p, "board")
        first = status()["source"]["sha"]
        action(p, "new-board")
        p.wait_for_selector('[data-do="new-board"]:enabled')
        start = status()["source"]["sha"]
        ensure(start != first, "New board repeated the previous layout")
        tap(p, 1, 2)
        expect(pilot).to_have_attribute("data-pilot", "1,2")
        click(p, "new-board")
        expect(p.locator("#dialogTitle")).to_have_text("Play a different board?")
        check(p, "change-board")
        p.keyboard.press("Escape")
        action(p, "undo", key="z")
        expect(undo).to_be_disabled()
        ensure(status()["source"]["sha"] == start, "Cancel or undo changed the layout")
        click(p, "practice")
        p.wait_for_url("**/play")
        p.wait_for_selector('[data-do="move"]:enabled')
        p.set_viewport_size({"width": 390, "height": 844})
        check(p, "puzzle")
        tap(p, 3, 2)
        expect(p.locator("#toast")).to_contain_text("next to your astronaut")
        expect(undo).to_be_disabled()
        tap(p, 0, 3)
        expect(pilot).to_have_attribute("data-pilot", "0,3")
        action(p, "retry", key="r")
        expect(pilot).to_have_attribute("data-pilot", "0,2")
        ensure(status()["room"]["seats"][0]["game"]["sha"] == start, "Retry changed the board")
        action(p, "move", key="ArrowUp")
        expect(pilot).to_have_attribute("data-pilot", "0,1")
        p.reload()
        expect(undo).to_be_enabled()
        action(p, "undo")
        expect(pilot).to_have_attribute("data-pilot", "0,2")
        p.evaluate("Object.defineProperty(document, 'fullscreenEnabled', {value: false})")
        click(p, "expand")
        expect(p.locator(".expandedPlayer .gamepad")).to_be_visible()
        tap(p, 1, 2)
        expect(pilot).to_have_attribute("data-pilot", "1,2")
        check(p, "puzzle-expanded")
        for width, height in [(844, 390), (667, 375), (520, 320), (568, 320)]:
            p.set_viewport_size({"width": width, "height": height})
            expect(p.locator(".starProgress")).to_be_visible()
            screen = p.locator(".screen").bounding_box()
            ensure(screen["height"] >= height - 124, "Landscape controls squeezed the board")
            ensure(p.locator(".under").bounding_box()["width"] <= width, "Landscape toolbar clipped")
        tap(p, 2, 2)
        expect(pilot).to_have_attribute("data-pilot", "2,2")
        action(p, "undo")
        expect(pilot).to_have_attribute("data-pilot", "1,2")
        p.set_viewport_size({"width": 390, "height": 844})
        click(p, "expand")
        action(p, "move", key="ArrowLeft")
        expect(p.locator("#toast")).to_contain_text("blocked")
        expect(pilot).to_have_attribute("data-pilot", "1,2")
        action(p, "undo")
        expect(p.locator(".padInfo")).to_contain_text("Move 1")
        expect(p.locator("#toast")).to_be_hidden()
        check(p, "puzzle-moved")
        click(p, "report-note")
        action(p, "report")
        expect(p.locator(".submitted")).to_contain_text("Continue in studio")
        check(p, "puzzle-sent")
        click(p, "leave")
        p.wait_for_url("**/studio")
        p.wait_for_selector('[data-do="back"]:enabled')
        expect(pilot).to_have_attribute("data-pilot", "1,2")
        expect(undo).to_be_disabled()
        check(p, "puzzle-resumed")
        state = status()
        report = state["room"]["reports"][0]
        ensure(report["route"] == [3], "Undone or discarded moves in the return")
        returned = report["handoff"]["sha"]
        ensure(state["inspection"]["sha"] == returned != start, "The position changed in transit")
        tap(p, 1, 1)
        expect(pilot).to_have_attribute("data-pilot", "1,1")
        action(p, "undo")
        expect(undo).to_be_disabled()
        state = status()
        ensure(
            state["source"]["sha"] == start and state["inspection"]["sha"] == returned,
            "Studio undo crossed the handoff",
        )
        action(p, "back")
        p.reload()
        expect(p.locator('.pageTitle [data-do="take"]')).to_be_visible()
        finish(p)
        click(p, "new-board")
        p.wait_for_selector('[data-do="new-board"]:enabled')
        ensure(status()["source"]["sha"] != start, "Changing the puzzle after practice failed")
        p.close()


def exercise(browser, out, hardware=False, axe=None):
    out.mkdir(exist_ok=True, parents=True)
    errors, checked, issues = [], [], []
    engine = browser.browser_type.name

    def open_studio(url, *, blocked=False):
        p = browser.new_page(
            viewport={"width": 1280, "height": 900}, reduced_motion="reduce", has_touch=not blocked
        )
        p.set_default_timeout(180000 if hardware else 20000)
        p.on("pageerror", lambda err: errors.append(err.name))
        if axe:
            p.add_init_script(path=axe)
        if blocked:
            p.add_init_script("""Object.defineProperty(window, "sessionStorage", {
                get() { throw new DOMException("Storage unavailable", "SecurityError") }
            })""")
        p.goto(url)
        p.wait_for_selector('[data-do="practice"]:enabled')
        ensure("Worker unavailable" not in p.locator("#main").inner_text(), "False startup warning")
        ensure(p.evaluate("!location.hash"), "Studio credential left in URL")
        return p

    def check(p, name):
        original = p.viewport_size
        p.evaluate("document.fonts.ready")
        for width in (320, 390, 768, 1024, 1280):
            p.set_viewport_size({"width": width, "height": 844 if width < 480 else 900})
            fits = p.evaluate("""() => document.documentElement.scrollWidth <= innerWidth + 1 &&
                [...document.querySelectorAll('dialog[open], button, a.btn')].every(n =>
                  !n.getClientRects().length || n.scrollWidth <= n.clientWidth + 2)""")
            if not fits:
                issues.append({"view": name, "width": width, "rule": "horizontal-overflow"})
            if engine == "chromium" and width in (390, 1280):
                p.screenshot(path=out / f"{name}-{width}.png", full_page=True, animations="disabled")
        p.set_viewport_size(original)
        if axe:
            violations = p.evaluate("""async () => (await axe.run(document, {
                runOnly: {type: 'tag', values: ['wcag2a','wcag2aa','wcag21a','wcag21aa','wcag22aa']},
                resultTypes: ['violations']
            })).violations.map(i => ({rule:i.id,targets:i.nodes.map(n=>n.target.join(' '))}))""")
            issues.extend({"view": name, **issue} for issue in violations)
        checked.append(name)

    def finish(p):
        click(p, "end-confirm")
        action(p, "end")
        p.wait_for_selector('[data-do="practice"]:enabled')

    with (
        tempfile.TemporaryDirectory(dir=out) as state_dir,
        studio(out / "studio.log", not hardware, fast=True, state_dir=Path(state_dir)) as (cli, _),
    ):
        url = cli("link")
        p = open_studio(url)
        expect(p.locator("canvas[data-frame='0'][data-painted]")).to_have_js_property("width", 1280)
        expect(p.locator(".roomPlan")).to_contain_text("3 seats")
        check(p, "start")
        click(p, "setup")
        check(p, "setup")
        p.locator('.setupSteps [data-do="wall"]').click()
        p.evaluate("""() => Object.defineProperty(navigator, 'clipboard', {configurable: true, value: {
            writeText() { return Promise.reject(new DOMException('Denied', 'NotAllowedError')) }
        }})""")
        click(p, "copy-wall")
        p.wait_for_selector("#copyHelp")
        expect(p.locator("#invite")).to_have_attribute("type", "password")
        expect(p.locator('[data-do="reveal"]')).to_be_focused()
        check(p, "clipboard-denied")
        click(p, "reveal")
        ensure(
            p.locator("#invite").evaluate("""n => n === document.activeElement &&
               n.selectionStart === 0 && n.selectionEnd === n.value.length"""),
            "Manual copy selection failed",
        )
        click(p, "reveal")
        expect(p.locator("#invite")).to_have_attribute("type", "password")
        p.evaluate("""() => Object.defineProperty(navigator, 'clipboard', {value: {
            async writeText(text) { window.copied = text === document.querySelector('#invite').value &&
                text.startsWith(location.origin + '/wall#') }
        }})""")
        click(p, "copy-wall")
        expect(p.locator("dialog")).to_be_hidden()
        ensure(p.evaluate("window.copied"), "Copied the wrong OBS link")

        def revoke_before_join(route):
            cli("rotate")
            route.continue_()

        p.route("**/api/join", revoke_before_join, times=1)
        click(p, "practice")
        p.wait_for_selector('.blank a[href="/studio"]')
        expect(p.locator(".blank")).to_contain_text("Practice turn closed")
        check(p, "expired")
        p.locator('.blank a[href="/studio"]').click()
        click(p, "practice-again")
        p.wait_for_url("**/play")
        p.wait_for_selector("#power:enabled")
        ensure(len(p.context.pages) == 1, "Practice opened another tab")
        ensure(p.evaluate("!location.hash && !location.search"), "Practice URL contains a ticket")
        expect(p.locator('[data-do="leave"]')).to_have_text("Back to studio")
        click(p, "expand")
        expect(p.locator(".expandedPlayer #power")).to_be_visible()
        native = p.evaluate("!!document.fullscreenElement")
        click(p, "expand")
        expect(p.locator("body.expandedPlayer")).to_have_count(0)
        ensure(p.evaluate("!document.fullscreenElement"), "Native fullscreen still open")
        click(p, "leave")
        p.wait_for_url("**/studio")
        click(p, "practice-again")
        p.wait_for_url("**/play")
        p.reload()
        p.wait_for_selector("#power:enabled")
        check(p, "practice")
        p.set_viewport_size({"width": 390, "height": 844})
        down = p.locator('[data-do="power-down"]')
        up = p.locator('[data-do="power-up"]')
        for _ in range(9):
            up.tap()
        expect(up).to_be_disabled()
        expect(p.locator("#power")).to_have_value("100")
        for _ in range(3):
            down.tap()
        expect(p.locator("#power")).to_have_value("85")
        expect(p.locator("#strength")).to_have_text("85%")
        action(p, "dash")
        expect(p.locator(".result")).to_contain_text("Gate bypassed", timeout=15000)
        click(p, "report-note")
        if p.evaluate("matchMedia('(pointer: coarse)').matches"):
            expect(p.locator("#message")).not_to_be_focused()
        note = "I dashed through the gate."
        p.fill("#message", note)
        p.keyboard.press("Escape")
        click(p, "leave")
        check(p, "unsent")
        click(p, "send-first")
        expect(p.locator("#message")).to_have_value(note)
        action(p, "report")
        expect(p.locator(".submitted")).to_contain_text("Back to studio")
        expect(p.locator("[data-until]")).to_have_count(0)
        check(p, "sent")
        click(p, "leave")
        p.wait_for_url("**/studio")
        p.wait_for_selector('[data-do="take"]:enabled')
        expect(p.locator('.pageTitle [data-do="take"]')).to_have_text("Take over my run")
        expect(p.locator(".returns")).to_contain_text(note)
        expect(p.locator(".roomFoot")).to_contain_text("Passes only")
        ensure(
            p.evaluate("""() => !location.hash && !location.search &&
            ['ptm.seat', 'ptm.draft', 'ptm.join', 'ptm.invite', 'ptm.practice'].every(k => !sessionStorage.getItem(k))"""),
            "Private ticket or draft left behind",
        )
        expect(p.locator(".seats")).not_to_contain_text("Resetting", timeout=25000)
        check(p, "handback")
        action(p, "take")
        p.wait_for_selector('[data-do="test"]:enabled')
        snapshot = json.loads(cli("status"))
        handed = snapshot["room"]["reports"][0]["handoff"]
        ensure(snapshot["inspection"]["sha"] == handed["sha"], "The takeover changed the picture")
        check(p, "takeover")
        action(p, "jump")
        continued = json.loads(cli("status"))["inspection"]["tick"]
        ensure(continued > handed["tick"], "The takeover did not advance the game")
        action(p, "test")
        p.wait_for_selector(".verdict.pass")
        expect(p.locator(".testView")).to_contain_text("19 of 19")
        check(p, "patch")
        action(p, "back")
        finish(p)
        p.close()

        # The original studio tab must survive in browsers without sessionStorage.
        host = open_studio(url, blocked=True)
        click(host, "practice")
        host.wait_for_selector("dialog[open] [data-pass]")
        check(host, "no-storage")
        with host.expect_popup() as opened:
            host.locator("dialog a").click()
        other = opened.value
        other.wait_for_selector("#power:enabled")
        ensure(other.evaluate("!window.opener && !location.hash"), "Fallback retained access to the studio")
        expect(other.locator('[data-do="leave"]')).to_have_text("Leave seat")
        expect(host.locator("#dialogTitle")).to_have_text("Pass closed")
        click(other, "leave")
        other.wait_for_selector(".blank")
        other.close()
        host.keyboard.press("Escape")
        finish(host)
        host.close()

        # A kit game's send button sits outside the monitor. It must follow
        # the picture when a phone declines the native fullscreen request.
        kit = open_studio(url)
        click(kit, "games")
        kit.locator(".gameChoice:enabled", has_text="Startrail").first.click()
        action(kit, "game-confirm")
        kit.wait_for_selector('[data-do="move"]:enabled')
        click(kit, "practice")
        kit.wait_for_url("**/play")
        kit.wait_for_selector('[data-do="move"]:enabled')
        kit.evaluate("""() => Object.defineProperty(document, "fullscreenEnabled", {value: false})""")
        kit.set_viewport_size({"width": 390, "height": 844})
        click(kit, "expand")
        action(kit, "move")
        kit.wait_for_selector('.expandedPlayer [data-do="report-note"]:enabled')
        check(kit, "expanded")
        for width, height in [(320, 568), (568, 320), (844, 390), (390, 844)]:
            kit.set_viewport_size({"width": width, "height": height})
            fits = kit.evaluate("""() => ['.screen', '.under .timer', '[data-do="expand"]',
              '[data-do="report-note"]'].every(selector => {
                 const rect = document.querySelector(selector).getBoundingClientRect()
                 return rect.width > 0 && rect.height > 0 && rect.top >= -1 && rect.bottom <= innerHeight + 1
              })""")
            if not fits:
                issues.append({"view": "expanded", "width": width, "rule": "clipped-controls"})
        click(kit, "report-note")
        action(kit, "report")
        expect(kit.locator(".submitted")).to_contain_text("Run sent")
        kit.keyboard.press("Escape")
        expect(kit.locator(".pageTitle")).to_be_visible()
        click(kit, "leave")
        kit.wait_for_url("**/studio")
        expect(kit.locator('.pageTitle [data-do="take"]')).to_have_text("Take over my run")
        finish(kit)
        kit.close()
    ensure(url.split("#")[-1] not in (out / "studio.log").read_text(), "Creator key logged")
    if not hardware:
        explore(out, open_studio, check, finish)
    result = {
        "timestamp": datetime.now(UTC).isoformat(),
        "browser": engine,
        "version": browser.version,
        "hardware": hardware,
        "axe": bool(axe),
        "checked": checked,
        "errors": errors,
        "violations": issues,
        "returned_in_same_tab": True,
        "reloaded": True,
        "blocked_storage_fallback": True,
        "private_clipboard_fallback": True,
        "expired_pass_recovered": True,
        "native_fullscreen": native,
        "expanded_kit_submission": True,
        "takeover": True,
        "takeover_frame": handed["sha"],
        "returned_tick": handed["tick"],
        "continued_tick": continued,
        "patch_verified": True,
    }
    save(out / "practice.json", result)
    print(
        f"{engine} checked {len(checked)} practice views, {len(issues)} issues, {len(errors)} exceptions.",
        flush=True,
    )
    ensure(not errors and not issues, "See practice.json for details")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hardware", action="store_true")
    parser.add_argument(
        "--engines", nargs="+", choices=("chromium", "firefox", "webkit"), default=["chromium"]
    )
    parser.add_argument("--axe", type=Path)
    parser.add_argument("--out", type=Path, default=ROOT / ".build/practice")
    args = parser.parse_args()
    with sync_playwright() as pw:
        for name in args.engines:
            browser = getattr(pw, name).launch()
            try:
                exercise(browser, args.out.resolve() / name, args.hardware, args.axe)
            finally:
                browser.close()
