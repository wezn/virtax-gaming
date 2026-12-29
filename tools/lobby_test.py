"""Repeat playtests through one chat link with a real browser and CLI on separate listeners."""

import argparse
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from serve.game import ROOT
from tools.prove import ensure, save
from tools.walkthrough import CLI, action, click, port_pair, studio


def restart(out, hardware):
    """Follow an opt-in lobby link across startup with one waiting phone still connected."""
    ports = port_pair()
    with tempfile.TemporaryDirectory(dir=out) as temp, sync_playwright() as pw:
        state = Path(temp)
        errors = []
        browser = pw.chromium.launch()

        def launch(name):
            return studio(
                out / (name + ".log"),
                not hardware,
                fast=True,
                options=("--seats", "1"),
                ports=ports,
                state_dir=state,
            )

        def offline(expected):
            command = [CLI, "close-lobby", "--offline", "--port", str(ports[0])]
            result = subprocess.run(
                command, capture_output=True, timeout=10, env=dict(os.environ, PTM_STATE_DIR=temp)
            )
            ensure(result.returncode == expected, "Unexpected offline revocation result")

        def tab():
            page = browser.new_page(viewport={"width": 320, "height": 800})
            page.set_default_timeout(90000)
            page.on("pageerror", lambda e: errors.append(e.name))
            return page

        owner, phone = tab(), tab()
        with launch("original") as (cli, _):
            creator, wall = cli("link"), cli("wall")
            owner.goto(creator)
            owner.wait_for_selector('[data-do="share"]:enabled')
            click(owner, "lobby")
            action(owner, "lobby-open")
            link = cli("lobby")
            click(owner, "lobby-keep-confirm")
            expect(owner.locator("#dialogTitle")).to_contain_text("Keep this lobby link")
            action(owner, "lobby-keep")
            expect(owner.locator("[data-lobby]")).to_contain_text("Link kept")
            ensure(cli("lobby", "--keep") == link, "Keep replaced the existing link")
            offline(2)
            ensure(cli("share", "--lobby") == link, "One-step share returned the wrong audience URL")
            invitation = cli("share")
            phone.goto(link)
            expect(phone.locator("#enterRound")).to_be_enabled(timeout=15000)
            ensure(link.split("#")[1] not in cli("status") + cli("health") + cli("metrics"), "Exposed key")
        with launch("restart") as (cli, _):
            owner.goto(cli("link"))
            owner.wait_for_selector('[data-do="share"]:enabled')
            ensure(creator != cli("link") and wall != cli("wall"), "Old private link reused")
            restored = json.loads(cli("status"))["lobby"]
            ensure(restored["kept"] and not restored["listed"] and cli("lobby") == link, "Lobby changed")
            expect(phone.locator(".lobbyWait")).to_be_visible(timeout=15000)
            ensure(cli("share") != invitation, "Old play invitation reused")
            ensure(not json.loads(cli("status"))["lobby"]["listed"], "Automatically listed a new round")
            cli("list-room")
            expect(phone.locator("#enterRound")).to_be_enabled(timeout=15000)
            phone.locator("#enterRound").click()
            phone.wait_for_selector("#power:enabled")
            cli("rekey", "all")
            ensure(not json.loads(cli("status"))["lobby"], "Full reset kept a link")
            action(phone, "dash")
            expect(phone.locator('[data-do="report-note"]')).to_be_visible()
        with launch("revoked") as (cli, _):
            owner.goto(cli("link"))
            owner.wait_for_selector('[data-do="share"]:enabled')
            ensure(not json.loads(cli("status"))["lobby"], "Revoked lobby returned at startup")
            phone.goto(link)
            expect(phone.locator(".blank")).to_contain_text("Lobby closed")
            ensure(cli("lobby", "--keep") != link, "Recreated an old lobby key")
        offline(0)
        ensure(not list(state.glob("lobby-*.json")) and not errors, "Failed to retire lobby")
        browser.close()
        save(
            out / "lobby-restart.json",
            {
                "hardware": hardware,
                "launches": 3,
                "same_waiting_link": True,
                "listed_on_restart": False,
                "fresh_private_links": True,
                "played_after_restart": True,
                "reset_verified": True,
                "offline_revocation": True,
                "browser_errors": errors,
            },
        )
        print(
            "One waiting tab across a restart, opt-in relisting, private key rotation and revocation verified."
        )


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

        def busy(route):
            route.fulfill(status=429, headers={"Retry-After": "3"}, json={"error": "Busy, try again."})

        # A spectator burst must leave the last picture in place, pause
        # admission until fresh counts arrive, and never join on a retry.
        wide.route("**/api/lobby", busy, times=1)
        started = time.monotonic()
        wide.evaluate("dispatchEvent(new Event('online'))")
        button = wide.locator("#enterRound")
        expect(button).to_have_text("Waiting for an update")
        expect(button).to_be_disabled()
        expect(wide.locator(".lobbyPoster img")).to_be_visible()
        wide.evaluate("dispatchEvent(new Event('online'))")
        expect(button).to_be_enabled(timeout=10000)
        ensure(time.monotonic() - started >= 3, "Retried a lobby poll too early")
        wide.route("**/api/lobby/enter", busy, times=1)
        started = time.monotonic()
        button.click()
        expect(button).to_have_text("Busy, try again.")
        wide.evaluate("dispatchEvent(new Event('online'))")
        expect(button).to_be_enabled(timeout=10000)
        ensure(time.monotonic() - started >= 3, "Retried a lobby entry too early")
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
        click(viewer_tab, "discard-turn")
        viewer_tab.wait_for_url("**/lobby")
        expect(viewer_tab.locator(".lobbyWait")).to_be_visible()
        click(owner, "end-confirm")
        action(owner, "end")
        owner.wait_for_selector('[data-do="share"]:enabled')
        viewer_tab.route("**/api/lobby/poster/*", busy)
        action(owner, "share-lobby")
        expect(owner.locator(".roomFoot")).to_contain_text("Listed in lobby")
        ensure(status()["lobby"]["listed"], "Missing one-step listing")
        expect(viewer_tab.locator(".lobbyPlaceholder")).to_have_text("Preview unavailable", timeout=12000)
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
            "one_step_listing": True,
            "retry_after_observed": True,
            "joined_without_preview": True,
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
    restart(opts.out, opts.hardware)
