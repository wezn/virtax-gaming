"""Measure the same scripted keyboard journeys and failure states on two launcher builds."""

import argparse
import asyncio
import io
import json
import re
import statistics
from contextlib import asynccontextmanager
from pathlib import Path

from PIL import Image
from playwright.async_api import async_playwright, expect

from tools.launcher.library_fixture import PAD, SOFTWARE, av1_card, press, studio

# Observe the page without instrumenting its application code. Times use one browser clock.
TIMING = """{
  const marks = window.journey = {keys:0}
  addEventListener('keydown', () => marks.keys++, true)
  new MutationObserver(() => {
    const q = selector => document.querySelector(selector)
    if (marks.ready == null && q('#notice')?.hidden && q('.card')) marks.ready = performance.now()
    if (marks.play == null && q('#player')?.hidden === false) marks.play = performance.now()
    if (marks.picture == null && q('#connecting')?.hidden) marks.picture = performance.now()
  }).observe(document, {subtree:true, childList:true, attributes:true, attributeFilter:['hidden']})
}"""


@asynccontextmanager
async def visit(browser, url, *, vm=False, phone=False, pad=False, simulate_link=False):
    page = await browser.new_page(
        viewport={"width": 390, "height": 844} if phone else {"width": 1440, "height": 900},
        has_touch=phone,
        is_mobile=phone,
    )
    if simulate_link:
        # Chromium page emulation only. No changes to host networking or other tabs.
        cdp = await page.context.new_cdp_session(page)
        await cdp.send("Network.enable")
        await cdp.send(
            "Network.emulateNetworkConditions",
            {
                "offline": False,
                "latency": 80,
                "downloadThroughput": 1_250_000,
                "uploadThroughput": 1_250_000,
            },
        )
    errors = []
    page.set_default_timeout(5000)
    page.on("pageerror", lambda error: errors.append(error.name))
    await page.add_init_script(TIMING)
    if pad:
        await page.add_init_script(PAD)
    try:
        await page.goto(url.replace("/#", "/?view=vm#") if vm else url)
        # Align keyboard dispatch to the next animation frame. Playwright's
        # locator retry backoff would add hundreds of ms to a slow start.
        async with asyncio.timeout(5):
            await page.evaluate("""async () => {
              do { await new Promise(requestAnimationFrame) }
              while (!document.querySelector('#notice')?.hidden)
            }""")
        yield page
    finally:
        await page.close()
    assert not errors, errors


async def shot(page, out, name):
    if out:
        await page.evaluate("document.fonts.ready")
        if await page.evaluate("navigator.maxTouchPoints > 0"):
            # Native tap highlights can outlive a dialog opening. This is
            # outside the timed runs. Let them fade before recording the UI.
            await page.wait_for_timeout(320)
        await page.screenshot(path=out / (name + ".png"), animations="disabled")


async def focus_lost(page):
    # Count focus on the document body after a completed action, never transient blur events.
    await page.evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
    return await page.evaluate("document.activeElement === document.body")


async def tab_to(page, selector):
    for _ in range(20):
        if await page.locator(selector).evaluate("el => el === document.activeElement"):
            return
        await page.keyboard.press("Tab")
    raise AssertionError("Keyboard could not reach " + selector)


async def keyboard(browser, frame, case, *, layout_delay_ms=0, simulate_link=False):
    async with (
        studio(case, frame, layout_delay_ms=layout_delay_ms) as (host, url),
        visit(browser, url, simulate_link=simulate_link) as page,
    ):
        if case == "large":
            await page.keyboard.press("/")
            await page.keyboard.type("orbit")
            await page.keyboard.press("Enter")
            # On builds that leave an exact title among multiple matches, Tab to it.
            missed = await page.locator("#player").is_hidden()
            if missed:
                await tab_to(page, '.game[data-id="orbit"] .card')
                await page.keyboard.press("Enter")
        else:
            missed = False
            await tab_to(page, "#resume")
            await page.keyboard.press("Enter")
        await expect(page.locator("canvas")).to_be_focused()
        assert host.streams[0][0] == ("orbit" if case == "large" else "range")
        result = await page.evaluate("""() => {
          const scripts = performance.getEntriesByType('resource').filter(r => r.name.endsWith('.js'))
          return {...journey, scripts:scripts.length,
            scriptBytes:scripts.reduce((n,r) => n + r.decodedBodySize, 0),
            encodedScriptBytes:scripts.reduce((n,r) => n + r.encodedBodySize, 0)}
        }""")
        result["missedEnter"] = missed
        async with page.expect_response("**/api/library") as reply:
            await page.locator("#leave").click()
        await expect(page.locator("#now")).to_be_visible()
        # A large shelf can still be in flight after Chromium sees headers.
        # Separate the focus during that transition from the settled page.
        result["lostWhileReturning"] = await focus_lost(page)
        assert await (await reply.value).finished() is None
        result["lostOnReturn"] = await focus_lost(page)
        return result


def luminance(rgb):
    values = [c / 255 for c in rgb]
    linear = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in values]
    return sum(v * weight for v, weight in zip(linear, (0.2126, 0.7152, 0.0722), strict=True))


async def cover_contrast(browser, frame, out=None):
    """Conservative contrast against a completely white local cover."""
    ratios = {}
    async with studio("bright", frame) as (_, url):
        for device, phone in (("desktop", False), ("phone", True)):
            async with visit(browser, url, phone=phone) as page:
                await page.emulate_media(reduced_motion="reduce")
                if phone:
                    await page.set_viewport_size({"width": 320, "height": 568})
                else:
                    await page.locator("#next").hover()
                art = page.locator("#backdrop img")
                await expect(art).to_have_attribute("src", re.compile("blob:.*"))
                await art.evaluate("img => img.decode()")
                await page.evaluate("document.fonts.ready")
                await shot(page, out, "bright-" + device)
                # Hide only the foreground, leaving the gradient, control
                # background and layout in place. For light ink the brightest
                # background gives the lowest contrast.
                ink = await page.evaluate("""() => {
                  const result = {}
                  for (const selector of ['h1', '#via span', '#next svg', '#prev svg', '#save svg']) {
                    const node = document.querySelector(selector)
                    const r = node.getBoundingClientRect()
                    result[selector] = {
                      color:getComputedStyle(node).color.match(/[0-9]+/g).map(Number),
                      bounds:[Math.ceil(r.left),Math.ceil(r.top),Math.floor(r.right),Math.floor(r.bottom)]
                    }
                    node.style.visibility = 'hidden'
                  }
                  return result
                }""")
                with Image.open(io.BytesIO(await page.screenshot(animations="disabled"))) as image:
                    ratios[device] = {}
                    for selector, item in ink.items():
                        brightest = [high for _, high in image.crop(item["bounds"]).getextrema()[:3]]
                        ratio = (luminance(item["color"]) + 0.05) / (luminance(brightest) + 0.05)
                        ratios[device][selector] = round(ratio, 2)
    return ratios


async def additions(browser, frame, out, *, phone, discover):
    async with studio("additions", frame) as (host, url), visit(browser, url, phone=phone) as page:

        async def choose(button):
            if phone:
                await button.tap()
            else:
                await button.click()

        async with page.expect_response("**/api/library"):
            await choose(page.locator("nav [data-tab=library]"))
        if discover:
            if not await page.locator("#find").is_visible():
                return None
            name = "Sky Race"
            await choose(page.locator("#find"))
            await choose(page.get_by_role("checkbox", name="Sky Race Steam"))
            dialog = page.locator("#discovery")
        else:
            if not await page.locator("#add").is_visible():
                return None
            name = "Custom Arcade"
            await choose(page.locator("#add"))
            dialog = page.locator("#shortcut")
            await dialog.locator("input[name=number]").fill("2852")
            await dialog.locator("input[name=title]").fill(name)
        await choose(dialog.locator(".accent"))
        await expect(dialog).to_be_hidden()
        target = page.locator(".card").filter(has_text=name)
        key = ("discovery" if discover else "manual") + ("-phone" if phone else "-desktop")
        await shot(page, out, "added-" + key)
        focused = await page.locator(".card:focus strong").all_text_contents() == [name]
        cards = await page.locator(".card").count()
        presses = 0
        while not await target.count() and presses < 12:
            await choose(page.locator("#more"))
            presses += 1
        await expect(target).to_have_count(1)
        assert not host.streams and not host.desktop and not host.library.describe()["recent"]
        return {"focused": focused, "initialCards": cards, "showMorePresses": presses}


async def scenarios(browser, frame, out):
    observations = {}
    if out:
        observations["additions"] = {
            method + "-" + device: await additions(browser, frame, out, phone=phone, discover=discover)
            for device, phone in (("phone", True), ("desktop", False))
            for method, discover in (("manual", False), ("discovery", True))
        }
        observations["whiteCoverContrast"] = await cover_contrast(browser, frame, out)
        for case in ("large", "paused"):
            async with studio(case, frame) as (_, url), visit(browser, url) as page:
                await shot(page, out, case)
        async with studio("other", frame) as (_, url), visit(browser, url, vm=True, pad=True) as page:
            await page.set_viewport_size({"width": 1920, "height": 1080})
            await press(page, 15)
            await shot(page, out, "controller")
        async with studio("other", frame) as (_, url), visit(browser, url, vm=True, phone=True) as page:
            await page.locator("#settings").tap()
            await shot(page, out, "settings")
            await page.locator("#quality .close").tap()
            gear = page.locator(".game[data-id=slipstream] .game-settings")
            if await gear.is_visible():
                await gear.tap()
                await shot(page, out, "settings-vm")
        async with studio("discovery", frame) as (_, url), visit(browser, url, phone=True) as page:
            await page.locator('nav [data-tab="library"]').tap()
            if await page.locator("#find").is_visible():
                await page.locator("#find").tap()
                await page.get_by_role("checkbox", name="Sky Race Steam").tap()
                await shot(page, out, "discovery")
    async with studio("empty", frame) as (_, url), visit(browser, url, phone=True) as page:
        await shot(page, out, "empty")
        observations["empty"] = await page.locator("main h2:visible").first.inner_text()
        if out and await page.locator("#setupHost").is_visible():
            await page.locator("#setupHost").tap()
            await shot(page, out, "setup-host")
            if await page.locator("#setupExamples").is_visible():
                for launcher in ("steam", "prism"):
                    await page.locator(f"[data-example={launcher}]").tap()
                    await shot(page, out, "setup-" + launcher)
            await page.locator("#setupOther").tap()
            await shot(page, out, "setup-vm")
    async with studio("large", frame) as (_, url), visit(browser, url) as page:
        await page.locator("nav [data-tab=favorites]").click()
        await tab_to(page, ".game[data-id=orbit] .favorite")
        await page.keyboard.press("Enter")
        await expect(page.locator(".game")).to_have_count(1)
        observations["lostOnUnfavorite"] = await focus_lost(page)
        async with page.expect_response("**/api/library"):
            await page.locator("nav [data-tab=library]").click()
        await expect(page.locator(".game").first).to_be_visible()
        await shot(page, out, "library")
        observations["mountedCards"] = await page.locator(".game").count()
    async with studio("missing", frame) as (host, url), visit(browser, url) as page:
        errors = []
        page.on(
            "response", lambda response: errors.append(response.status) if response.status >= 400 else None
        )
        await page.locator(".game[data-id=broken] .card").click()
        await expect(page.locator("#player")).to_be_hidden()
        await page.locator(
            "#toast:not([hidden]), dialog[open], [role=alert]:not(:empty):visible"
        ).first.wait_for()
        observations["missingErrors"] = errors
        assert not host.streams
        await shot(page, out, "missing")
    async with studio("slow", frame) as (host, url), visit(browser, url, vm=True) as page:
        await page.locator(".game[data-id=range] .card").click()
        await expect(page.locator("#loadInLibrary")).to_be_visible()
        await shot(page, out, "slow")
        async with page.expect_response("**/api/library"):
            await page.locator("#loadInLibrary").click()
        assert host.machines["range"].phase == "loading" and not host.streams
        observations["lostOnBackground"] = await focus_lost(page)
    async with studio("expired", frame) as (host, url), visit(browser, url, vm=True) as page:
        host.machines["range"].set_phase("off")
        async with page.expect_response("**/api/library"):
            await page.locator(".game[data-id=range] .card").click()
        await expect(page.locator("#player")).to_be_hidden()
        assert not host.streams and not host.desktop
        await shot(page, out, "expired")
        observations["lostOnExpiry"] = await focus_lost(page)
    async with studio("paused", frame) as (host, url), visit(browser, url, pad=True) as page:
        await page.evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        await press(page, 0)
        observations["padResumeFromHome"] = await page.locator("#player").is_visible()
    async with studio("other", frame) as (host, url), visit(browser, url, vm=True) as first:
        await first.locator(".game[data-id=range] .card").click()
        await expect(first.locator("canvas")).to_be_focused()
        async with visit(browser, url, phone=True) as page:
            await expect(page.locator("#resume")).to_have_text("Move here")
            await page.locator("#resume").tap()
            await shot(page, out, "move")
            await page.locator("#confirm .close").tap()
            assert len(host.streams) == 1 and host.machines["range"].phase == "playing"
    return observations


async def run(args):
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
    frame = av1_card()
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(args=SOFTWARE)
        report = {"chromium": browser.version, "simulated": True, "layoutDelayMs": args.layout_delay_ms}
        if args.simulate_link:
            report["simulatedBrowserLink"] = {"latencyMs": 80, "mbps": 10}
        for case in ("large", "paused"):
            await keyboard(browser, frame, case)  # Warm the decoder and host keyboard catalog.
            runs = [
                await keyboard(
                    browser,
                    frame,
                    case,
                    layout_delay_ms=args.layout_delay_ms,
                    simulate_link=args.simulate_link,
                )
                for _ in range(args.runs)
            ]
            report[case] = {
                "medianMs": {
                    k: round(statistics.median(r[k] for r in runs), 1) for k in ("ready", "play", "picture")
                },
                "runs": runs,
            }
        report["scenarios"] = await scenarios(browser, frame, args.out)
        await browser.close()
    if args.out:
        (args.out / "results.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="Save synthetic PNGs and individual measurements")
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument(
        "--simulate-link",
        action="store_true",
        help="Apply 80 ms latency and 10 Mbps in Chromium to the measured journeys",
    )
    parser.add_argument("--layout-delay-ms", type=int, default=0, help="Simulate slow keyboard discovery")
    options = parser.parse_args()
    if options.runs < 1 or not 0 <= options.layout_delay_ms <= 3000:
        parser.error("Use at least one run and between 0 and 3000 ms of keyboard delay.")
    asyncio.run(run(options))
