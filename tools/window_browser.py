"""Exercise actual guest keys and window handbacks in a private one-seat room."""

import argparse
import json
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from serve import window
from tools.motion_test import READBACK, WATCH
from tools.prove import ensure
from tools.walkthrough import action, check_stream, click, studio
from tools.window_test import SOURCES, expected


def probe(directory):
    parser = argparse.ArgumentParser()
    window.arguments(parser, Path)
    args = [str(SOURCES / "pygame"), str(directory / "probe")]
    # Include keys also used for share, reset and fullscreen in the studio.
    for button in ("West=a", "North=r", "East=f", "South=s", "Leap=space", "Drop=Return"):
        args.extend(("--control", button))
    return window.build(parser.parse_args(args))


def exercise(browser, cli):
    errors = []

    def tab(url, width=1280):
        page = browser.new_page(viewport={"width": width, "height": 864})
        page.set_default_timeout(90000)
        page.on("pageerror", lambda err: errors.append(err.name))
        page.add_init_script(WATCH)
        page.goto(url)
        return page

    def verify(page, x, y, tick):
        page.wait_for_selector('[data-button="1"]:enabled')
        expect(page.locator(".padInfo")).to_contain_text(f"Move {tick}")
        expect(page.locator(".padInfo")).to_contain_text("Pygame")
        page.wait_for_function(
            f"""async sha => {{
              const c = document.querySelector('canvas[data-frame="0"][data-painted]')
              return c && await ({READBACK})() === sha
            }}""",
            arg=expected(x, y),
            timeout=8000,
            polling=120,
        )
        ensure(page.evaluate("document.body.scrollWidth <= innerWidth"), "Controls overflow the viewport")

    admin = tab(cli("link"))
    verify(admin, 0, 0, 0)
    expect(admin.locator(".gamepad kbd")).to_have_text(["A", "R", "F", "S", "Space", "Enter"])
    action(admin, "move", key="s")
    verify(admin, 0, 1, 1)
    action(admin, "move", key="r")
    verify(admin, 0, 0, 2)
    action(admin, "share")
    invite = admin.locator("#invite").input_value()
    click(admin, "close")
    wall = tab(cli("wall"), 1600)
    player = tab(invite, 390)
    verify(player, 0, 0, 2)
    for tick, (key, x, y) in enumerate((("f", 1, 0), ("1", 0, 0), ("Space", 2, 0), ("Enter", 2, 2)), 3):
        action(player, "move", key=key)
        verify(player, x, y, tick)
    click(player, "report-note")
    note = "A fresh run"
    player.locator("#message").press_sequentially(note)
    action(player, "report")
    action(admin, "take")
    data = json.loads(cli("status"))
    report = data["room"]["reports"][0]
    ensure(report["route"] == [3, 1, 5, 6] and report["note"] == note, "Wrong input or note")
    ensure(data["source"]["sha"] == expected(0, 0), "Source drifted")
    ensure(data["inspection"]["sha"] == expected(2, 2), "Takeover drifted")
    action(admin, "present")
    action(admin, "move", key="a")
    expect(admin.locator(".padInfo")).to_contain_text("Move 7")
    action(admin, "test")
    admin.wait_for_selector(".verdict.pass")
    check_stream(wall, "patch", "returned and replayed pixels match", note)
    for page in [admin, wall, player]:
        ensure("Score " not in page.locator("body").inner_text(), "Unexpected window score")
    ensure(not errors, f"Browser errors {errors}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hardware", action="store_true")
    parser.add_argument("--engine", choices=("chromium", "firefox", "webkit"), default="chromium")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as root, sync_playwright() as pw:
        work = Path(root)
        game = probe(work)
        with studio(
            work / "studio.log",
            not args.hardware,
            game=game.root,
            options=("--seats", "1"),
            state_dir=work / "state",
        ) as (cli, _):
            browser = getattr(pw, args.engine).launch()
            try:
                exercise(browser, cli)
            finally:
                browser.close()
    print(f"Passed {args.engine} window keys, pixels, handback, replay and stream")


if __name__ == "__main__":
    main()
