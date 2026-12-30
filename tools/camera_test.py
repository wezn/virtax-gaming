"""Reconnect during three long pans on the latency- and bandwidth-limited HTTPS viewer."""

import argparse
import json
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

from serve.game import ROOT
from tools.motion_test import READBACK, WATCH
from tools.prove import ensure, save
from tools.proxy_test import proxied_studio
from tools.viewer_link import DELAY_MS, MBPS
from tools.window_journal import long_chart


def exercise(browser, cli):
    creator = browser.new_page()
    creator.goto(cli("link"))
    creator.wait_for_selector('[data-do="share"]:enabled', timeout=180000)
    page = browser.new_page(ignore_https_errors=True)
    sockets, errors = [], []

    def listen(ws):
        messages = {"scheme": urlsplit(ws.url).scheme, "sizes": [], "hashes": [], "kinds": []}
        sockets.append(messages)

        def receive(packet):
            if isinstance(packet, bytes):
                messages["sizes"].append(len(packet) - 1)
            elif 0 in (data := json.loads(packet)).get("updates", []):
                messages["hashes"].append(data["room"]["game"]["sha"])
                region = data.get("regions", {}).get("0", {})
                kind = "full" if not region else "pan" if "pan" in region else "patch"
                messages["kinds"].append(kind)

        ws.on("framereceived", receive)

    page.on("websocket", listen)
    page.on("pageerror", lambda error: errors.append(error.name))
    page.add_init_script(WATCH)
    page.goto(cli("share"))
    ready = '[data-button="3"]:enabled'
    page.wait_for_selector(ready)
    ensure(len(sockets) == 1 and sockets[0]["scheme"] == "wss", "No secure viewer socket")
    report = []
    for tick, key in enumerate(("ArrowRight", "ArrowDown", "ArrowLeft"), 1):
        # Drop only the live view. The independent input request should still
        # complete exactly once. Test the timer and an immediate online event.
        page.evaluate("""() => {
            window.samples = []
            window.last = document.querySelector('canvas[data-frame="0"]').dataset.painted
        }""")
        with page.expect_response(lambda r: r.url.endswith("/api/action")) as reply:
            page.keyboard.press(key)
            page.wait_for_function(
                """() => document.querySelector('canvas[data-frame="0"]').dataset.painted !== last"""
            )
            page.evaluate("dispatchEvent(new Event('offline'))")
            page.wait_for_function("() => document.querySelector('main').inert")
            if tick == 2:
                page.evaluate("dispatchEvent(new Event('online'))")
        ensure(reply.value.ok, "Move failed")
        page.wait_for_function("() => !document.querySelector('main').inert")
        page.wait_for_selector(ready)
        page.evaluate("new Promise(ok => requestAnimationFrame(() => requestAnimationFrame(ok)))")
        elapsed = page.evaluate("Math.round(performance.now() - inputAt)")
        ensure(len(sockets) == tick + 1 and not errors, "Unexpected socket or browser error")
        data = sockets[-1]
        game = json.loads(cli("status"))["room"]["seats"][0]["game"]
        ensure(game["tick"] == tick, "Input repeated or lost")
        ensure(game["sha"] == page.evaluate(READBACK, 0) == data["hashes"][-1], "Wrong landing")
        actual = page.evaluate("() => Promise.all(samples.map(monitorHash))")
        expected = iter(sockets[-2]["hashes"] + data["hashes"])
        ensure(len(actual) >= 2 and all(sha in expected for sha in actual), "Corrupt moving picture")
        kinds = data["kinds"]
        ensure(data["scheme"] == "wss" and len(data["sizes"]) == len(kinds), "Missing packets")
        ensure(kinds[0] == "full" and kinds.count("full") == 1 and "pan" in kinds, "Lost pan reference")
        row = {
            "tick": tick,
            "bytes": sum(data["sizes"]),
            "frames": len(kinds),
            "full": kinds.count("full"),
            "pan": kinds.count("pan"),
            "painted": len(actual),
            "elapsed_ms": elapsed,
            "guest_ms": game["timings"]["duration_ms"],
        }
        report.append(row)
        print(row, flush=True)
    return report


def run(hardware, caddy):
    with (
        tempfile.TemporaryDirectory() as work,
        proxied_studio(
            caddy,
            hardware=hardware,
            constrained=True,
            game=long_chart(Path(work)).root,
            options=("--seats", "1"),
        ) as (cli, _, _, _),
        sync_playwright() as driver,
    ):
        browser = driver.chromium.launch()
        try:
            moves = exercise(browser, cli)
            state = json.loads(cli("status"))
            ensure(state["hardware"] == hardware, "Wrong engine")
            return {
                "browser": browser.version,
                "engine": state["engine"],
                "renderer": state["source"]["renderer"],
                "one_way_delay_ms": DELAY_MS,
                "mbps_per_direction_per_connection": MBPS,
                "moves": moves,
            }
        finally:
            browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--caddy", default="caddy")
    parser.add_argument("--hardware", action="store_true")
    parser.add_argument("--out", type=Path, default=ROOT / ".build/camera.json")
    args = parser.parse_args()
    result = run(args.hardware, args.caddy)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    save(args.out, result)
