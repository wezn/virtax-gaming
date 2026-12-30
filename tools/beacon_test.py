"""Play Beacon Bay through the monitor and finish the last puzzle from a handback."""

import argparse
import json
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright

from serve import window
from serve.game import ROOT
from tools.motion_test import READBACK, WATCH
from tools.prove import ensure
from tools.tap_test import tap_at
from tools.walkthrough import action, click, studio

ROUTES = ((2, 10, 11), (3, 7, 9, 11), (0, 5, 7, 9, 11))
# Inspect the actual lights at the three towers. No access to game code or state.
TOWERS = """channel => {
  const ctx = document.querySelector('[data-frame="' + channel + '"]').getContext('2d')
  return [175, 355, 535].map(y => ctx.getImageData(1116, y, 1, 1).data[0] > 240)
}"""


def build(path):
    parser = argparse.ArgumentParser()
    window.arguments(parser, Path)
    return window.build(
        parser.parse_args(
            [
                str(ROOT / "examples/beacon-bay"),
                str(path),
                "--tap",
                "--title",
                "Beacon Bay",
                "--press-ms",
                "12",
                "--step-ms",
                "950",
                "--settle-ms",
                "84",
                "--startup-ms",
                "950",
            ]
        )
    )


def exercise(browser, cli):
    errors, hashes = [], []

    def page(link, phone=False):
        p = browser.new_page(
            viewport={"width": 390 if phone else 1366, "height": 844},
            is_mobile=phone and browser.browser_type.name != "firefox",
            has_touch=phone,
            device_scale_factor=2 if phone else 1,
        )
        p.set_default_timeout(150000)
        p.add_init_script(WATCH)
        p.on("pageerror", lambda error: errors.append(str(error)))
        if phone:

            def packet(msg):
                if isinstance(msg, str) and 0 in (data := json.loads(msg)).get("updates", []):
                    hashes.append(data["room"]["game"]["sha"])

            p.on("websocket", lambda ws: ws.on("framereceived", packet))
        p.goto(link)
        p.wait_for_selector("button[data-tap]:enabled")
        return p

    def move(p, index):
        x, y = (130, 600) if index is None else (335 + 200 * (index % 4), 220 + 180 * (index // 4))
        hashes.clear()
        tap_at(p, x / 1280, y / 720, touch=p == player)
        p.wait_for_selector("button[data-tap]:enabled")
        if p == player:
            ensure(hashes and p.evaluate(READBACK, 0) == hashes[-1], "Player pixels differ from monitor")

    creator = page(cli("link"))
    opening = creator.evaluate(READBACK, 0)
    player = page(cli("share"), phone=True)
    ensure(player.evaluate(READBACK, 0) == opening, "Fork opened on the wrong frame")
    player.evaluate("window.samples = []")
    move(player, 0)
    poses = player.evaluate("() => Promise.all(samples.map(monitorHash))")
    player.evaluate("window.samples = null")
    order = iter(hashes)
    ensure(len(poses) >= 2 and all(h in order for h in poses), "Invalid dial animation")
    move(player, None)
    ensure(player.evaluate(READBACK, 0) == opening, "Undo changed the board")
    for level, route in enumerate(ROUTES):
        ensure(sum(player.evaluate(TOWERS, 0)) == 1, "Wrong number of starting lights")
        for index in route[:-1]:
            move(player, index)
        ensure(not all(player.evaluate(TOWERS, 0)), "Puzzle won too early")
        if level == len(ROUTES) - 1:
            break
        move(player, route[-1])
        ensure(all(player.evaluate(TOWERS, 0)), "Missing lighthouse")
        move(player, None)
    returned = player.evaluate(READBACK, 0)
    click(player, "report-note")
    action(player, "report")
    action(creator, "take")
    creator.wait_for_selector("button[data-tap]:enabled")
    ensure(creator.evaluate(READBACK, 4) == returned, "Handback changed the board")
    move(creator, ROUTES[-1][-1])
    ensure(all(creator.evaluate(TOWERS, 4)), "Final lighthouse did not light")
    move(creator, None)
    ensure(creator.evaluate(READBACK, 4) == opening, "Play again did not reset all bays")
    ensure(json.loads(cli("status"))["source"]["sha"] == opening, "Source changed")
    ensure(not errors, f"Browser exceptions: {errors}")
    print(f"All three bays, {len(poses)} exact moving frames, undo, handback and restart passed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hardware", action="store_true")
    parser.add_argument("--engine", choices=("chromium", "firefox", "webkit"), default="chromium")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as root, sync_playwright() as pw:
        work = Path(root)
        game = build(work / "game")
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


if __name__ == "__main__":
    main()
