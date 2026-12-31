"""Measure a private VM game in local Chromium, optionally through a limited loopback link."""

import argparse
import asyncio
import itertools
import json
import math
import statistics
from pathlib import Path

from playwright.async_api import expect

from tools.launcher.quality import STREAMS
from tools.launcher.standby import GAMES
from tools.launcher.vm_test import library, wait_for


def distribution(values):
    ordered = sorted(values)
    return {
        "median": round(statistics.median(ordered), 2),
        "p95": round(ordered[math.ceil(len(ordered) * 0.95) - 1], 2),
    }


def summary(record):
    draws = record["draws"]
    if len(draws) < 2 or not record["inputs"] or not record["first"]:
        raise RuntimeError("Not enough frames for a timing sample")
    if not 0 < record["first"] < record["response"] < record["released"]:
        raise RuntimeError("Invalid opening frame or input sequence")
    seconds = (draws[-1] - draws[0]) / 1000
    return {
        "first_frame_ms": round(record["first"], 2),
        "play_to_response_ms": round(record["response"], 2),
        "play_to_release_ms": round(record["released"], 2),
        "input_ms": distribution(record["inputs"]),
        "decode_and_draw_ms": distribution(record["decode"]),
        "frame_gap_ms": distribution([b - a for a, b in itertools.pairwise(draws)]),
        "canvas_fps": round((len(draws) - 1) / seconds, 2),
        "video_mbps": round(sum(record["sizes"][1:]) * 8e-6 / seconds, 2),
        "height": record["height"],
        "reconnects": record["sockets"] - 1,
        "automatic_changes": record["changes"],
        "input_samples_ms": [round(v, 2) for v in record["inputs"]],
    }


def aggregate(runs):
    """Weight each trial equally for startup and each key edge equally for input."""
    medians = {
        key: round(statistics.median(r[key] for r in runs), 2)
        for key in ("first_frame_ms", "play_to_response_ms", "canvas_fps", "resume_ms")
        if all(key in r for r in runs)
    }
    samples = [ms for r in runs for ms in r["input_samples_ms"]]
    changes = [c for r in runs for c in r.get("changes", ())]
    result = {
        "run_count": len(runs),
        "medians": medians,
        "input_samples": len(samples),
        "input_ms": distribution(samples),
        "reconnects": sum(r["reconnects"] for r in runs),
        "automatic_changes": sum(r["automatic_changes"] for r in runs),
    }
    if changes:
        result["video_changes"] = len(changes)
        result["switch_gap_ms"] = distribution([c["gap_ms"] for c in changes])
        result["longest_gap_ms"] = max(c["max_gap_ms"] for c in changes)
    return result


async def switches(page, vm, args):
    sockets = []
    page.on("websocket", sockets.append)
    sequence = [
        (120, "high"),
        (60, "high"),
        (30, "economy"),
        (90, "balanced"),
        (120, "balanced"),
        # The next fresh VM is primed at the last requested setting.
        # Leave it at the trial's original mode, even for 120 fps runs.
        (args.fps, args.quality),
    ]
    previous = vm.state()["session"]["sid"]
    measurements = []
    for fps, tier in sequence:
        await page.locator("#tune").click()
        modes = page.locator("[name=fps]")
        quality = page.locator("[name=quality]")
        if not await modes.locator(f'option[value="{fps}"]').count() or (
            await modes.input_value() == str(fps) and await quality.input_value() == tier
        ):
            await page.keyboard.press("Escape")
            continue
        await modes.select_option(str(fps))
        await quality.select_option(tier)
        await page.locator("#quality .accent").click()
        async with asyncio.timeout(8):
            while await page.evaluate("modeChanges.length") <= len(measurements):
                await page.wait_for_timeout(20)
        await page.wait_for_timeout(850)
        data = await page.evaluate("modeChanges.at(-1)")
        measurements.append({"fps": fps, "quality": tier, **{k: round(v, 2) for k, v in data.items()}})
        if sockets or vm.state()["session"]["sid"] != previous:
            raise RuntimeError("Video change reconnected or replaced the guest")
    return measurements


async def trial(browser, url, vm, args):
    page = await browser.new_page(viewport={"width": 1456, "height": 864})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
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
        await page.evaluate("() => armStartup()")
        card = page.locator(f'.game[data-id="{vm.game}"]')
        if not args.once:
            if vm.state()["phase"] == "off":
                await card.locator(".standby").click()
            await wait_for(vm, "ready", 210)
            await expect(card.locator("small")).to_contain_text("Ready until", timeout=12000)
        await card.locator(".card").click()
        await expect(page.locator("#stats")).to_contain_text("fps", timeout=220000 if args.once else 30000)
        await page.wait_for_timeout(3000 if args.mbps else 400)
        data = await page.evaluate("n => measureGame(n)", args.samples)
        if errors:
            raise RuntimeError(errors[0])
        active = vm.state()["session"]
        if len(data["inputs"]) != args.samples or not active or not active["virtual"]:
            raise RuntimeError("The game did not complete the input test")
        stats = await page.locator("#stats").inner_text()
        resume = {}
        if args.resume:
            await page.locator("#leave").click()
            await wait_for(vm, "paused")
            await expect(page.locator("#now small")).to_contain_text("Paused")
            await page.wait_for_timeout(1200)
            await page.locator("#resume").click()
            await expect(page.locator("#stats")).to_contain_text("fps", timeout=20000)
            resume = {"resume_ms": round(await page.evaluate("window.resumeTime"), 2)}
            if vm.state()["session"]["sid"] != active["sid"] or errors:
                raise RuntimeError("The original game did not resume cleanly")
        modes = {"changes": await switches(page, vm, args)} if args.switch else {}
        if errors:
            raise RuntimeError(errors[0])
        return {
            "prepared_ms": active["preparationMs"],
            "codec": "CPU" if "CPU" in stats else "H.264" if "H.264" in stats else "AV1",
            **summary(data),
            **resume,
            **modes,
        }
    finally:
        await page.close()


async def run(args):
    link = {"mbps": args.mbps, "delay_ms": args.delay} if args.mbps else None
    async with library([args.game], link=link) as (browser, url, units):
        vm = units[args.game]
        report = {
            "game": args.game,
            "chromium": browser.version,
            "preloaded": not args.once,
            "requested_fps": args.fps,
            "quality": args.quality,
            "simulated_link": link,
            "runs": [],
        }
        for i in range(args.runs):
            result = await trial(browser, url, vm, args)
            report["runs"].append(result)
            report["summary"] = aggregate(report["runs"])
            print(
                args.game, i + 1, {k: v for k, v in result.items() if k != "input_samples_ms"}, flush=True
            )
            if args.out:
                args.out.write_text(json.dumps(report, indent=2) + "\n")
            if i + 1 < args.runs:
                await vm.end(vm.state()["session"]["sid"])
                await wait_for(vm, "off" if args.once else "ready", 180)
        totals = report["summary"]
        timing, controls = totals["medians"], totals["input_ms"]
        print(
            f"{args.runs} runs · median {timing['canvas_fps']:g} fps · "
            f"Play to picture {timing['first_frame_ms']:g} ms · "
            f"Play to response {timing['play_to_response_ms']:g} ms\n"
            f"{totals['input_samples']} input changes · median {controls['median']:g} ms · "
            f"p95 {controls['p95']:g} ms · {totals['reconnects']} reconnects"
        )
    return report


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--game", choices=GAMES, default="range")
    parser.add_argument("--fps", type=int, default=60)
    parser.add_argument("--quality", choices=["economy", "balanced", "high", "ultra"], default="balanced")
    parser.add_argument("--runs", type=int, default=1, help="Use a fresh game each time")
    parser.add_argument("--samples", type=int, default=72, help="Even count of press and release events")
    parser.add_argument("--once", action="store_true", help="Include VM preparation after Play")
    parser.add_argument("--resume", action="store_true", help="Also time Resume on the same VM")
    parser.add_argument("--switch", action="store_true", help="Measure live video changes after play")
    parser.add_argument("--h264", action="store_true", help="Simulate a browser without AV1")
    parser.add_argument("--mbps", type=float, help="Simulated Mbps per connection in each direction")
    parser.add_argument(
        "--delay", type=float, default=0, help="Extra milliseconds each way on the test link"
    )
    parser.add_argument("--out", type=Path, help="Write timings including individual input samples")
    args = parser.parse_args(argv)
    if args.fps not in STREAMS[GAMES[args.game].height]:
        parser.error("Unsupported frame rate for this game and codec")
    if args.runs < 1 or args.samples < 2 or args.samples % 2:
        parser.error("Use positive runs and a positive even number of samples")
    if args.mbps is not None and (not math.isfinite(args.mbps) or args.mbps <= 0):
        parser.error("Use a positive simulated link speed")
    if args.delay and (not args.mbps or not math.isfinite(args.delay) or args.delay < 0):
        parser.error("Use --mbps with a non-negative delay")
    return args


if __name__ == "__main__":
    asyncio.run(run(arguments()))
