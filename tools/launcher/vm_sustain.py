"""Measure continuous play in a private VM game over changing network conditions."""

import argparse
import asyncio
import itertools
import json
import math
import random
import time
from pathlib import Path

from tools.launcher.quality import STREAMS
from tools.launcher.standby import GAMES
from tools.launcher.vm_test import library, wait_for


class Conditions:
    """A repeatable link. Brief holds release queued bytes in order, like Wi-Fi retries."""

    def __init__(self, mbps, delay_ms, *, hold=None, every=0, dip=None, until=math.inf, seed=1):
        self.rate = mbps
        self.base = delay_ms
        self.dip = dip
        self.until = until
        self.disconnect = None
        rng = random.Random(seed)
        self.holds = []
        at = 2.0
        while hold and at < 3600:
            at += rng.uniform(0.5, 1.5) * every
            self.holds.append((at, at + rng.uniform(*hold) / 1000))
        self.begin()

    def begin(self):
        self.origin = time.monotonic()
        self.index = 0

    @property
    def now(self):
        return time.monotonic() - self.origin

    @property
    def mbps(self):
        if self.dip and self.now < self.until:
            period, length, low = self.dip
            if period - length <= self.now % period:
                return low
        return self.rate

    @property
    def delay_ms(self):
        now = self.now
        while self.index < len(self.holds) and self.holds[self.index][1] <= now:
            self.index += 1
        extra = 0
        if self.index < len(self.holds):
            start, end = self.holds[self.index]
            if start <= now:
                extra = (end - now) * 1000
        return self.base + extra


LINKS = {
    "local": lambda: None,
    "wan": lambda: Conditions(100, 20),
    # 802.11 contention: a 30-90 ms hold roughly every 2 seconds.
    "wifi": lambda: Conditions(60, 8, hold=(30, 90), every=2),
    # Rare but longer than the sender's stall limit.
    "rough": lambda: Conditions(60, 12, hold=(120, 260), every=8),
    # Barely above the default 1080p120 video rate.
    "edge": lambda: Conditions(36, 15),
    # 4 seconds in every 20 at a rate that cannot carry the stream.
    "dip": lambda: Conditions(80, 15, dip=(20, 4, 12)),
    # A collapse which needs the smallest picture.
    "cliff": lambda: Conditions(80, 15, dip=(22, 6, 2)),
    # One early drop, then a clean link. Delay should not stay behind.
    "once": lambda: Conditions(80, 15, dip=(10, 4, 12), until=10),
}


def at(ordered, q):
    return round(ordered[min(len(ordered) - 1, max(0, math.ceil(len(ordered) * q) - 1))], 2)


def spread(values):
    ordered = sorted(values)
    if not ordered:
        return None
    return {
        "p50": at(ordered, 0.5),
        "p95": at(ordered, 0.95),
        "p99": at(ordered, 0.99),
        "max": at(ordered, 1),
    }


def silence(sound):
    """Audible gaps between scheduled buffers, in milliseconds."""
    gaps = []
    for (when, duration, _), (following, *_rest) in itertools.pairwise(sound):
        gap = (following - when - duration) * 1000
        if gap > 0.5:
            gaps.append(gap)
    return gaps


def summary(data, fps):
    draws = data["at"]
    if len(draws) < 100:
        raise RuntimeError("Not enough frames")
    seconds = (draws[-1] - draws[0]) / 1000
    gaps = [b - a for a, b in itertools.pairwise(draws)]
    arrivals = [b - a for a, b in itertools.pairwise(data["arrived"])]
    period = 1000 / fps
    # How far on-screen motion departs from the game's own clock.
    judder = [
        abs((b - a) - (h - g))
        for (a, b), (g, h) in zip(itertools.pairwise(draws), itertools.pairwise(data["game"]), strict=True)
        if g is not None and h is not None and 0 < h - g < 500
    ]
    quiet = silence(data["sound"])
    minutes = seconds / 60
    result = {
        "seconds": round(seconds, 1),
        "fps": round(len(gaps) / seconds, 2),
        "gap_ms": spread(gaps),
        "arrival_gap_ms": spread(arrivals),
        "decode_draw_ms": spread([a - b for a, b in zip(draws, data["arrived"], strict=True)]),
        "input_ms": spread([i["ms"] for i in data["inputs"]]),
        "input_samples": len(data["inputs"]),
        "missed_inputs": data["missed"],
        # Per minute of play.
        "hitches": round(sum(g > max(25, 2.5 * period) for g in gaps) / minutes, 1),
        "freezes": round(sum(g > 100 for g in gaps) / minutes, 1),
        "frozen_ms": round(sum(g - period for g in gaps if g > max(25, 2.5 * period)) / minutes),
        "mbps": round(sum(data["bytes"]) * 8e-6 / seconds, 2),
        "changes": len(data["modes"]),
        "modes": [
            [round((m["at"] - data["started"]) / 1000, 1), m["kind"], m["height"], m["fps"]]
            for m in data["modes"]
        ],
        "reconnects": data["sockets"],
        "height": data["height"],
        "sound_gaps": round(len(quiet) / minutes, 1),
        "silent_ms": round(sum(quiet) / minutes),
        "sound_buffers": len(data["sound"]),
        "opus_packets": data["opus"],
        "sound_lead_ms": spread([(when - now) * 1000 for when, _, now in data["sound"]]),
    }
    if judder:
        result["judder_ms"] = spread(judder)
    return result


async def trial(browser, url, vm, link, args, *, setup=None):
    page = await browser.new_page(viewport={"width": 1456, "height": 864})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        if setup:
            await setup(page)
        await page.add_init_script(path=Path(__file__).with_suffix(".js"))
        await page.add_init_script(f"""
            localStorage.setItem("virtax-fps", "{args.fps}")
            localStorage.setItem("virtax-quality", "{args.quality}")
        """)
        if args.h264:
            await page.add_init_script("""{
                const check = VideoDecoder.isConfigSupported.bind(VideoDecoder)
                VideoDecoder.isConfigSupported = c => c.codec.startsWith('av01')
                    ? Promise.resolve({supported:false}) : check(c)
            }""")
        await page.goto(url)
        await page.locator("#vmTab").click()
        card = page.locator(f'.game[data-id="{vm.game}"]')
        if vm.state()["phase"] == "off":
            await card.locator(".standby").click()
        await wait_for(vm, "ready", 210)
        await card.locator("small", has_text="Ready until").wait_for(timeout=12000)
        await card.locator(".card").click()
        await page.locator("#stats", has_text="fps").wait_for(timeout=30000)
        if link:
            link.begin()
        data = await page.evaluate("([g, s]) => sustain(g, s)", [vm.game, args.seconds])
        if errors:
            raise RuntimeError(errors[0])
        return data, await page.locator("#stats").inner_text()
    finally:
        await page.close()


async def run(args):
    report = {"game": args.game, "fps": args.fps, "quality": args.quality, "label": args.label, "links": {}}
    for name in args.links:
        link = LINKS[name]()
        rows = report["links"][name] = []
        async with library([args.game], link={"profile": link} if link else None) as (browser, url, units):
            vm = units[args.game]
            for i in range(args.runs):
                data, stats = await trial(browser, url, vm, link, args)
                result = {**summary(data, args.fps), "stats": stats}
                rows.append(result)
                print(name, i + 1, json.dumps(result), flush=True)
                if args.out:
                    args.out.write_text(json.dumps(report, indent=2) + "\n")
                if args.raw:
                    args.raw.mkdir(exist_ok=True)
                    (args.raw / f"{args.label}-{args.game}-{name}-{i + 1}.json").write_text(
                        json.dumps(data)
                    )
                if i + 1 < args.runs:
                    await vm.end(vm.state()["session"]["sid"])
                    await wait_for(vm, "ready", 180)
    return report


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--game", choices=GAMES, default="range")
    parser.add_argument("--links", nargs="+", choices=LINKS, default=["local", "wan", "wifi"])
    parser.add_argument("--fps", type=int, default=120)
    parser.add_argument("--quality", choices=["economy", "balanced", "high", "ultra"], default="balanced")
    parser.add_argument("--seconds", type=float, default=45)
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--h264", action="store_true", help="Simulate a browser without AV1")
    parser.add_argument("--label", default="run")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--raw", type=Path, help="Directory for every frame's timings")
    args = parser.parse_args(argv)
    if args.fps not in STREAMS[GAMES[args.game].height]:
        parser.error("Unsupported frame rate for this game")
    if args.runs < 1 or args.seconds < 5:
        parser.error("Use at least one run of 5 seconds")
    return args


if __name__ == "__main__":
    asyncio.run(run(arguments()))
