"""Time individual synthetic inputs to their first matching canvas draw in a disposable VM."""

import argparse
import asyncio
import itertools
import json
import math
import statistics
import time
from pathlib import Path
from unittest.mock import patch

from playwright.async_api import expect

from tools.launcher import server, vm_test


def clock():
    return time.monotonic_ns() / 1e6


async def align(page):
    # Each browser reading is bracketed by host timestamps. Include 0.1 ms
    # for Chromium timer quantization in the best round trip's error bound.
    samples = []
    for _ in range(12):
        start = clock()
        stamp = await page.evaluate("performance.now()")
        end = clock()
        samples.append(((end - start) / 2 + 0.1, (end + start) / 2 - stamp))
    return min(samples)


class Relay:
    """Time only the disposable library's VM bridge. No changes in the player or services."""

    forward = staticmethod(server.forward)

    def __init__(self):
        self.inputs = []
        self.video = {}

    async def trace(self, source, target, audio, *, video=False, keyboard=None):
        async def messages():
            async for msg in source:
                row = None
                if video and isinstance(msg.data, bytes) and msg.data[:1] in (b"\x01", b"\x08"):
                    self.video[int.from_bytes(msg.data[1:5], "little")] = clock()
                elif (
                    not video
                    and isinstance(msg.data, str)
                    and msg.data.startswith(('["move",', '["key","Space",', '["key","ArrowRight",'))
                ):
                    row = {"relay": clock()}
                    self.inputs.append(row)
                yield msg
                if row is not None:
                    row["forwarded"] = clock()

        # The ping reply is sent to the WebSocket that provided the inputs.
        class Source:
            __aiter__ = staticmethod(messages)
            send_bytes = getattr(source, "send_bytes", None)

        await self.forward(Source(), target, audio, video=video, keyboard=keyboard)


def distribution(times):
    values = sorted(times)
    median = statistics.median(values)
    p95 = values[math.ceil(0.95 * len(values)) - 1]
    p99 = values[math.ceil(0.99 * len(values)) - 1]
    return {
        "p50": round(median, 2),
        "p95": round(p95, 2),
        "p99": round(p99, 2),
        "jitter_p95_minus_p50": round(p95 - median, 2),
    }


def summary(rows):
    stages = [
        "event",
        "received",
        "sent",
        "relay",
        "forwarded",
        "video",
        "packet",
        "decode",
        "decoded",
        "draw",
    ]
    pairs = [("event", "draw"), *itertools.pairwise(stages)]
    return {f"{a}_to_{b}": distribution([r[b] - r[a] for r in rows]) for a, b in pairs}


async def sweep(page, count):
    # Chromium's compatibility mousemove completes each Playwright step.
    # Never wait for the guest or decoder between successive movements.
    path = [64, 192, 320, 448, 512, 384, 256, 128]
    await page.evaluate("steps => beginSweep(steps)", path)
    for i in range(count):
        await page.mouse.move(700 + path[i % len(path)], 400)
    await page.wait_for_timeout(500)
    data = await page.evaluate("endSweep()")
    rows = data["sweep"]
    if len(rows) != count:
        raise RuntimeError("Lost mouse step")
    positions = sorted(data["positions"], key=lambda p: p["frame"])
    return match_frames(rows, positions)


def match_frames(rows, positions):
    # A missing position is an unobserved picture, even if the final
    # displacement is perfect. Never match a later visit to the same spot.
    cursor = 0
    previous = None
    for picture in positions:
        if previous == picture["position"]:
            continue
        previous = picture["position"]
        for i in range(cursor, min(cursor + 8, len(rows))):
            if rows[i]["sent"] > picture["packet"]:
                break
            if rows[i]["position"] == previous:
                if i + 8 < len(rows) and rows[i + 8]["sent"] <= picture["packet"]:
                    raise RuntimeError("Ambiguous sweep cycle")
                rows[i].update(picture)
                cursor = i + 1
                break
    return rows


async def trial(browser, url, vm, relay, args):
    page = await browser.new_page(
        viewport={"width": 1456, "height": 864}, has_touch=args.source in ("touch", "drag")
    )
    try:
        errors = []
        page.on("pageerror", lambda error: errors.append(type(error).__name__))
        await page.add_init_script(path=Path(__file__).with_suffix(".js"))
        await page.add_init_script("""localStorage.setItem('virtax-fps','120')
            localStorage.setItem('virtax-quality','balanced')
            localStorage.setItem('virtax-touch','on')""")
        await page.goto(url)
        await page.locator("#vmTab").click()
        await page.evaluate("setupProbe()")
        card = page.locator(f'.game[data-id="{vm.game}"]')
        await card.locator(".standby").click()
        await vm_test.wait_for(vm, "ready", 210)
        await expect(card.locator("small")).to_contain_text("Ready until", timeout=12000)
        await card.locator(".card").click()
        await expect(page.locator("#stats")).to_contain_text("AV1", timeout=30000)
        await page.locator("canvas").focus()
        if args.source in ("mouse", "sweep"):
            await page.mouse.click(700, 400)
            await page.keyboard.press("r")
        if args.source in ("touch", "drag"):
            # The Start flight prompt covers and hides the touch controls.
            await page.locator("#fly").click()
            await expect(page.locator("#flightPrompt")).to_be_hidden()
            cdp = await page.context.new_cdp_session(page)
            box = await page.locator("#trigger" if args.source == "touch" else "#stick").bounding_box()
            if not box:
                raise RuntimeError("Touch control unavailable after starting flight")
            finger = {
                "x": box["x"] + box["width"] * (0.5 if args.source == "touch" else 0.75),
                "y": box["y"] + box["height"] / 2,
            }
        await page.wait_for_timeout(400)
        before = await align(page)
        rows = []
        relay.inputs.clear()
        if args.source == "sweep":
            rows = await sweep(page, args.samples)
        for i in range(0 if rows else args.samples):
            await page.wait_for_timeout(23 + (17 * i) % 43)
            down = i % 2 == 0
            await page.evaluate("([source, down]) => armProbe(source,down)", [args.source, down])
            if args.source == "mouse":
                await page.mouse.move(764 if down else 700, 400)
            elif args.source in ("touch", "drag"):
                await cdp.send(
                    "Input.dispatchTouchEvent",
                    {"type": "touchStart" if down else "touchEnd", "touchPoints": [finger] if down else []},
                )
            row = await page.evaluate("result")
            if len(relay.inputs) != i + 1:
                raise RuntimeError("Missing or duplicate relay input")
            rows.append(row)
        after = await align(page)
        stats = await page.evaluate("probeStats()")
        if errors or len(relay.inputs) != args.samples:
            raise RuntimeError("Script error or incorrect relay input count")
        if stats["changes"] or stats["sockets"] != 1:
            raise RuntimeError(
                f"Unmatched stream with {stats['sockets']} sockets and {stats['changes']} mode changes"
            )
        visible = [r for r in rows if "draw" in r]
        if len(visible) < 2 or "draw" not in rows[-1]:
            raise RuntimeError("Missing final response")
        draws = [t for t in stats["draws"] if rows[0]["event"] <= t <= rows[-1]["draw"]]
        fps = (len(draws) - 1) * 1000 / (draws[-1] - draws[0])
        error = max(before[0], after[0]) + abs(before[1] - after[1]) / 2
        offset = (before[1] + after[1]) / 2
        for row, marks in zip(rows, relay.inputs, strict=True):
            row.update({k: v - offset for k, v in marks.items()})
            if "frame" in row:
                row["video"] = relay.video[row["frame"]] - offset
        return dict(
            chromium=browser.version,
            game=vm.game,
            source=args.source,
            samples=len(rows),
            delay_ms=args.delay,
            canvas_fps=round(fps, 2),
            clock_uncertainty_ms=round(error, 3),
            clock_offset_ms=round(offset, 3),
            quality="balanced",
            codec="AV1",
            height=vm.spec.height,
            requested_fps=120,
            unseen=len(rows) - len(visible),
            summary_ms=summary(visible),
            events=rows,
        )
    finally:
        await page.close()


async def run(args):
    game = "slipstream" if args.source in ("pad", "touch", "stick", "drag") else "range"
    link = {"mbps": 100, "delay_ms": args.delay} if args.delay else None
    relay = Relay()
    with patch.object(server, "forward", relay.trace):
        async with vm_test.library([game], link=link) as (browser, url, units):
            report = await trial(browser, url, units[game], relay, args)
    args.out.write_text(json.dumps(report, indent=2) + "\n")
    print({k: v for k, v in report.items() if k != "events"})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source", choices=["mouse", "sweep", "key", "pad", "touch", "stick", "drag"], required=True
    )
    parser.add_argument("--samples", type=int, default=120)
    parser.add_argument("--delay", type=int, choices=[0, 40], default=0)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.samples < 2 or args.samples % 2:
        parser.error("Use an even number of transitions")
    asyncio.run(run(args))
