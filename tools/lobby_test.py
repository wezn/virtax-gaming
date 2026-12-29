"""Repeat playtests through one chat link with a real browser and CLI on separate listeners."""

import argparse
import json
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from serve.game import ROOT
from tools.prove import ensure, save
from tools.walkthrough import action, click, studio


def check(out, hardware=False):
    out.mkdir(parents=True, exist_ok=True)
    with (
        studio(
            out / "studio.log",
            not hardware,
            game=ROOT / ".build/startrail",
            options=("--seats", "1", "--queue", "1"),
        ) as (cli, viewer),
        sync_playwright() as pw,
    ):
        browser = pw.chromium.launch()
        errors = []

        def tab(url, width):
            page = browser.new_page(viewport={"width": width, "height": 834})
            page.set_default_timeout(50000)
            page.on("pageerror", lambda e: errors.append(e.name))
            page.goto(url)
            page.wait_for_function("!location.hash")
            return page

        def status():
            value = cli("status")
            ensure(lobby.split("#")[1] not in value, "Credential exposed by CLI")
            return json.loads(value)

        def show(page, name):
            page.evaluate("document.fonts.ready")
            page.screenshot(path=out / (name + ".png"), animations="disabled")

        def fits(page):
            original = page.viewport_size
            for width in (320, 360, 390, 480, 768, 820, 1024, 1280):
                page.set_viewport_size({"width": width, "height": 800})
                ensure(
                    page.evaluate("""() => document.documentElement.scrollWidth <= innerWidth &&
                    [...document.querySelectorAll('button')].every(n => !n.getClientRects().length ||
                    n.scrollWidth <= n.clientWidth + 2)"""),
                    f"Overflow at {width}",
                )
            page.set_viewport_size(original)

        owner = tab(cli("link"), 1280)
        owner.wait_for_selector('[data-do="share"]:enabled')
        click(owner, "lobby")
        action(owner, "lobby-open")
        panel = owner.locator("dialog[open]")
        lobby = panel.locator("#invite").input_value()
        ensure(
            lobby == cli("lobby") and lobby.startswith(f"http://127.0.0.1:{viewer}/lobby#"),
            "Lobby address mismatch",
        )
        fits(owner)
        click(panel, "close")
        viewer_tab = tab(lobby, 390)
        expect(viewer_tab.locator(".lobbyWait")).to_be_visible()
        fits(viewer_tab)
        show(viewer_tab, "waiting")
        action(owner, "share")
        expect(panel.locator("[data-link]")).to_have_count(1)
        click(panel, "lobby")
        action(owner, "lobby-list")
        expect(panel).to_contain_text("Listed in the lobby")
        click(panel, "close")
        expect(viewer_tab.locator(".lobbyPoster img")).to_have_js_property(
            "naturalWidth", 640, timeout=12000
        )
        show(viewer_tab, "phone")
        fits(viewer_tab)
        wide = tab(lobby, 1440)
        expect(wide.locator(".lobbyPoster img")).to_have_js_property("naturalWidth", 640)
        show(wide, "desktop")
        ensure(status()["room"]["joined"] == 0, "Lobby reserved a game")
        viewer_tab.locator("#enterRound").click()
        viewer_tab.wait_for_selector('[data-button="1"]:enabled')
        expect(wide.locator("#enterRound")).to_have_text("Join the queue", timeout=10000)
        cli("hide-room")
        expect(wide.locator(".lobbyWait")).to_be_visible(timeout=10000)
        viewer_tab.reload()
        viewer_tab.wait_for_selector('[data-button="1"]:enabled')
        action(viewer_tab, "move")
        click(viewer_tab, "leave")
        viewer_tab.locator('a[href="/lobby"]').click()
        expect(viewer_tab.locator(".lobbyWait")).to_be_visible()
        click(owner, "end-confirm")
        action(owner, "end")
        owner.wait_for_selector('[data-do="share"]:enabled')
        action(owner, "share")
        expect(panel.locator("[data-link]")).to_have_count(1)
        click(panel, "close")
        ensure(not status()["lobby"]["listed"], "Published without creator action")
        cli("list-room")
        expect(viewer_tab.locator("#enterRound")).to_be_enabled(timeout=12000)
        viewer_tab.locator("#enterRound").click()
        viewer_tab.wait_for_selector('[data-button="1"]:enabled')
        ensure(status()["room"]["joined"] == 1, "Duplicate or missing player")
        click(owner, "lobby")
        click(panel, "lobby-confirm")
        action(owner, "lobby-close")
        expect(wide.locator(".blank")).to_contain_text("Lobby closed", timeout=10000)
        action(viewer_tab, "move")
        ensure(not errors, f"Page errors {errors}")
        browser.close()
    save(
        out / "lobby.json",
        {
            "hardware": hardware,
            "rounds": 2,
            "visitors": 2,
            "automatic_admissions": 0,
            "resume_after_hide": True,
            "revoked": True,
        },
    )
    print(
        "Two opt-in rounds, no automatic admissions, return to lobby, hidden round and revocation verified."
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / ".build/lobby")
    parser.add_argument("--hardware", action="store_true")
    opts = parser.parse_args()
    check(opts.out, opts.hardware)
