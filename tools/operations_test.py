"""Rehearse a timed playtest, OBS key rotation and an operator lockout on isolated ports."""

import argparse
import json
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from tools.prove import ensure
from tools.walkthrough import action, click, studio


def exercise(browser, cli, out):
    owner = cli("link")
    errors = []

    def state():
        return json.loads(cli("status"))["room"]

    def page(url, *, phone=False):
        window = browser.new_page(viewport={"width": 320, "height": 780} if phone else None)
        window.on("pageerror", lambda exc: errors.append(exc.name))
        window.set_default_timeout(60000)
        window.goto(url)
        return window

    creator = page(owner)
    creator.wait_for_selector("#power:enabled")
    url = cli("share")
    viewer = page(url, phone=True)
    viewer.wait_for_selector("#power:enabled")
    waiter = page(url)
    expect(waiter.locator(".queue")).to_contain_text("#1")
    old = cli("wall")
    wall = page(old)
    expect(wall.locator(".tile")).to_have_count(2)
    click(creator, "wall")
    expect(creator.locator("#streamStatus")).to_have_text("1 stream view connected")
    extra = page(old)
    expect(creator.locator("#streamStatus")).to_have_text("2 stream views connected")
    extra.close()
    expect(creator.locator("#streamStatus")).to_have_text("1 stream view connected")
    click(creator, "wall-reset-confirm")
    click(creator, "wall-reset")
    expect(wall.locator(".blank")).to_contain_text("Stream view closed")
    expect(wall.locator("body")).not_to_contain_text("./ptm")
    fresh = cli("wall")
    ensure(fresh != old and cli("link") == owner, "Retired the wrong credentials")
    expect(creator.locator("#invite")).to_have_value(fresh)
    expect(creator.locator("#streamStatus")).to_have_text("No stream view connected")
    click(creator, "close")
    replacement = page(fresh)
    expect(replacement.locator(".tile")).to_have_count(2)
    action(viewer, "dash")
    click(viewer, "report-note")
    viewer.fill("#message", "I was writing this when my turn was extended.")
    expect(viewer.locator("#dialog #timeWarning")).to_be_visible()
    before = state()
    click(creator, "access")
    expect(creator.locator("#dialog #timeWarning")).to_be_visible()
    action(creator, "extend-room")
    expect(creator.locator("#timeWarning")).to_be_hidden()
    action(creator, "extend-turn")
    expect(viewer.locator("#timeWarning")).to_be_hidden()
    after = state()
    ensure(abs(after["expires"] - before["expires"] - 600000) < 10, "Wrong room extension")
    ensure(
        110000 < after["seats"][0]["deadline"] - before["seats"][0]["deadline"] < 165000,
        "Wrong turn extension",
    )
    expect(viewer.locator("#message")).to_have_value("I was writing this when my turn was extended.")
    creator.set_viewport_size({"width": 390, "height": 844})
    creator.screenshot(path=out / "timers.png")
    creator.set_viewport_size({"width": 320, "height": 780})
    ensure(
        creator.evaluate(
            "document.documentElement.scrollWidth===innerWidth && document.querySelector('dialog').scrollWidth===document.querySelector('dialog').clientWidth"
        ),
        "Room controls clipped",
    )
    cli("lobby")
    cli("list-room")
    output = cli("rekey", "all")
    ensure("#" not in output and urlsplit(owner).fragment not in output, "Rekey printed credentials")
    expect(creator.locator(".blank")).to_contain_text("Studio disconnected")
    expect(replacement.locator(".blank")).to_contain_text("Stream view closed")
    new_owner = cli("link")
    ensure(new_owner != owner and cli("wall") != fresh, "Credential replacement incomplete")
    new = page(new_owner)
    expect(new.locator("main")).to_contain_text("Joins paused")
    expect(waiter.locator(".queue")).to_contain_text("#1")
    retired = page(url)
    expect(retired.locator(".blank")).to_contain_text("expired")
    action(viewer, "report")
    expect(viewer.locator(".submitted")).to_contain_text("Run sent")
    expect(new.locator(".return")).to_contain_text("when my turn was extended")
    waiter.wait_for_selector("#power:enabled")
    ensure(state()["joined"] == 2 and len(state()["reports"]) == 1, "Seats changed during rekey")
    click(new, "end-confirm")
    action(new, "end")
    expect(waiter.locator(".blank")).to_contain_text("Session closed")
    ensure(not errors, f"Browser exceptions {errors}")
    print(
        "Room and turn extensions, in-progress draft, OBS and creator replacement, promotion and revocation verified."
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hardware", action="store_true")
    parser.add_argument("--out", type=Path, default=Path(".build/operations"))
    args = parser.parse_args()
    args.out.mkdir(exist_ok=True, parents=True)
    options = ("--seats", "1", "--minutes", "1", "--turn-seconds", "60")
    with (
        studio(args.out / "studio.log", not args.hardware, fast=True, options=options) as (cli, _),
        sync_playwright() as pw,
    ):
        browser = pw.chromium.launch()
        try:
            exercise(browser, cli, args.out)
        finally:
            browser.close()
