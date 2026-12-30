"""Check taps, drags and keyboard aiming in real player, studio and takeover views."""

import argparse
import hashlib
import json
import tempfile
from pathlib import Path

from PIL import Image
from playwright.sync_api import expect, sync_playwright

from serve import window
from serve.game import PPM_HEADER
from tools.motion_test import READBACK, WATCH
from tools.prove import ensure
from tools.walkthrough import action, click, studio
from tools.window_test import SOURCES


def expected(web, position):
    # Independent reference for a 480x360 window with side bars or a 720p Canvas.
    factor, margin = (1, 0) if web else (2, 160)
    x, y = position
    x, y = margin + x * factor, y * factor
    image = Image.new("RGB", (1280, 720), (4, 5, 9))
    image.paste((16, 32, 48), (margin, 0, 1280 - margin, 720))
    image.paste((240, 192, 64), (x - 24, y - 24, x + 24, y + 24))
    return hashlib.sha256(PPM_HEADER + image.tobytes()).hexdigest()


def screen_position(p, fx, fy, size):
    width, height = size
    # Target the visible field using only the screen bounds and game aspect.
    # Do not derive these coordinates from the overlay under test.
    screen = p.locator(".monitor .screen").first
    screen.scroll_into_view_if_needed()
    box = screen.bounding_box()
    scale = min(box["width"] / 1280, box["height"] / 720)
    game_scale = min(1280 / width, 720 / height) * scale
    x = box["x"] + box["width"] / 2 + (fx - 0.5) * width * game_scale
    y = box["y"] + box["height"] / 2 + (fy - 0.5) * height * game_scale
    return round(x), round(y)


def tap_at(p, fx, fy, *, size=(1280, 720), touch=False):
    width, height = size
    x, y = screen_position(p, fx, fy, size)
    with p.expect_response(lambda r: r.url.endswith("/api/action"), timeout=15000) as response:
        (p.touchscreen.tap if touch else p.mouse.click)(x, y)
    ensure(response.value.ok, "Game rejected a tap")
    pos = response.value.request.post_data_json["tap"]
    # Browsers round to a whole CSS pixel before hit testing on touch devices.
    ensure(abs(pos[0] - fx * width) < 6 and abs(pos[1] - fy * height) < 6, f"Wrong target {pos}")
    return pos


def drag_to(p, start, end, size, *, touch=False):
    x, y = screen_position(p, *start, size)
    to_x, to_y = screen_position(p, *end, size)
    if touch:
        session = p.context.new_cdp_session(p)

        def dispatch(kind, points):
            session.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": points})

        dispatch("touchStart", [{"x": x, "y": y}])
        dispatch("touchMove", [{"x": to_x, "y": to_y}])
    else:
        p.mouse.move(x, y)
        p.mouse.down()
        p.mouse.move(to_x, to_y, steps=5)
    expect(p.locator("[data-drag][data-aiming] i")).to_be_visible()
    with p.expect_response(lambda r: r.url.endswith("/api/action"), timeout=15000) as response:
        if touch:
            dispatch("touchEnd", [])
            session.detach()
        else:
            p.mouse.up()
    ensure(response.value.ok, "Game rejected a drag")
    move = response.value.request.post_data_json["drag"]
    for pos, frac, limit in zip(move, (*start, *end), (*size, *size), strict=True):
        ensure(abs(pos - frac * limit) < 6, f"Incorrect drag endpoints {move}")
    return move


def exercise(browser, cli, web, drag=False):
    errors = []
    width, height = (1280, 720) if web else (480, 360)

    def page(url, *, phone=False):
        p = browser.new_page(
            viewport={"width": 390 if phone else 1366, "height": 850},
            has_touch=phone,
            is_mobile=phone and browser.browser_type.name != "firefox",
            device_scale_factor=2 if phone else 1,
        )
        p.set_default_timeout(120000)
        p.on("pageerror", lambda err: errors.append(str(err)))
        p.add_init_script(WATCH)
        p.goto(url)
        return p

    def check(p, position, tick, channel=0):
        p.wait_for_selector("button[data-tap]:enabled")
        expect(p.locator(".padInfo")).to_contain_text(f"Move {tick}")
        expected_sha = expected(web, position)
        actual = p.evaluate(READBACK, channel)
        ensure(actual == expected_sha, f"Incorrect pixels at {position}, tick {tick}: {actual}")
        ensure(p.evaluate("document.body.scrollWidth <= innerWidth"), "Tap UI overflow")

    def send(p, fx, fy, *, touch=False):
        return tap_at(p, fx, fy, size=(width, height), touch=touch)

    admin = page(cli("link"))
    check(admin, [width // 2, height // 2], 0)
    if not web:
        admin.locator(".screen").first.click(position={"x": 3, "y": 60})
        ensure(json.loads(cli("status"))["source"]["tick"] == 0, "A side bar consumed a move")
    size = width, height
    if drag:
        # Releasing in a side bar or pressing Escape must not spend a move,
        # including the compatibility click browsers send after pointer-up.
        for cancel in (False, True):
            admin.mouse.move(*screen_position(admin, 0.5, 0.5, size))
            admin.mouse.down()
            admin.mouse.move(*screen_position(admin, 0.25 if cancel else -0.1, 0.75, size))
            if cancel:
                admin.keyboard.press("Escape")
            admin.mouse.up()
        ensure(json.loads(cli("status"))["source"]["tick"] == 0, "A cancelled drag consumed a move")
        opening = drag_to(admin, (0.5, 0.5), (0.25, 0.75), size)[2:]
    else:
        opening = send(admin, 0.25, 0.75)
    check(admin, opening, 1)
    action(admin, "share")
    invite = admin.locator("#invite").input_value()
    click(admin, "close")
    player = page(invite, phone=True)
    check(player, opening, 1)
    if drag:
        first = drag_to(
            player, (0.25, 0.75), (0.75, 0.25), size, touch=browser.browser_type.name == "chromium"
        )
    else:
        first = send(player, 0.75, 0.25, touch=True)
    check(player, first[-2:], 2)
    click(player, "expand")
    player.wait_for_selector(".expandedPlayer .screen")
    player.wait_for_function("document.querySelector('.screen').clientHeight > 300")
    second = send(player, 0.375, 0.625, touch=True)
    check(player, second, 3)
    route = [first, second]
    if not web:
        action(player, "move", key="a")
        second = [second[0] - 32, second[1]]
        route.append(1)
        check(player, second, 4)
    click(player, "report-note")
    action(player, "report")
    action(admin, "take")
    tick = 1 + len(route)
    check(admin, second, tick, 4)
    data = json.loads(cli("status"))
    ensure(data["room"]["reports"][0]["route"] == route, "Lost a click in the route")
    ensure(data["source"]["sha"] == expected(web, opening), "Source changed")
    third = send(admin, 0.625, 0.375)
    check(admin, third, tick + 1, 4)
    admin.locator("[data-tap]").focus()
    if drag:
        admin.keyboard.press("Space")
        admin.keyboard.press("ArrowLeft")
        admin.keyboard.press("Escape")
        admin.keyboard.press("ArrowRight")
        admin.keyboard.press("Space")
        admin.keyboard.press("ArrowRight")
        expect(admin.locator("[data-aiming] i")).to_be_visible()
    admin.keyboard.press("Shift+ArrowRight")
    action(admin, "move", key="Enter")
    check(admin, [third[0] + 1 + (width // 32 if drag else 0), third[1]], tick + 2, 4)
    action(admin, "test")
    admin.wait_for_selector(".verdict.pass")
    ensure(not errors, f"Browser errors {errors}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hardware", action="store_true")
    parser.add_argument("--web", action="store_true", help="Test a tap-only HTML5 Canvas")
    parser.add_argument(
        "--drag", action="store_true", help="Test pointer capture, cancellation and keyboard dragging"
    )
    parser.add_argument("--engine", choices=("chromium", "firefox", "webkit"), default="chromium")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as root, sync_playwright() as pw:
        work = Path(root)
        wrapper = argparse.ArgumentParser()
        window.arguments(wrapper, Path)
        fixture = SOURCES / ("web" if args.web else "taps")
        options = [] if args.web else ["--control", "Left=a"]
        if args.drag:
            options.extend(["--drag", "--press-ms", "110", "--step-ms", "380"])
        game = window.build(wrapper.parse_args([str(fixture), str(work / "game"), "--tap", *options]))
        with studio(
            work / "studio.log",
            not args.hardware,
            game=game.root,
            options=("--seats", "1"),
            state_dir=work / "state",
        ) as (cli, _):
            browser = getattr(pw, args.engine).launch()
            try:
                exercise(browser, cli, args.web, args.drag)
            finally:
                browser.close()
    print(f"{args.engine} {game.window} passed desktop, touch, expanded player, takeover and replay")


if __name__ == "__main__":
    main()
