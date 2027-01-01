"""Exercise real private game VMs from Chromium in an isolated library on the GPU host.

This requires the same local worker and game builds as the VM games page.
No personal library, launch commands, saved profiles or sign-ins are used.
"""

import argparse
import asyncio
import signal
import time
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

from playwright.async_api import async_playwright, expect

from tools.launcher.standby import GAMES
from tools.launcher.vm_demo import check_idle, isolated, wait_for
from tools.viewer_link import simulated_link


@asynccontextmanager
async def library(games, *, windows=(), link=None):
    loop = asyncio.get_running_loop()
    owner = asyncio.current_task()
    original = signal.getsignal(signal.SIGTERM)
    loop.add_signal_handler(signal.SIGTERM, owner.cancel)
    try:
        async with isolated(games, windows=windows) as (port, url, units, _):
            async with async_playwright() as playwright, AsyncExitStack() as services:
                args = []
                if link:
                    proxy = await services.enter_async_context(simulated_link(port, **link))
                    # Keep the original library origin for Host and WebSocket checks.
                    args = [f"--host-resolver-rules=MAP 127.0.0.1:{port} 127.0.0.1:{proxy}"]
                browser = await playwright.chromium.launch(args=args)
                try:
                    yield browser, url, units
                finally:
                    await browser.close()
    finally:
        loop.remove_signal_handler(signal.SIGTERM)
        signal.signal(signal.SIGTERM, original)


async def flight(page):
    await expect(page.locator("#fly")).to_be_visible()
    await expect(page.locator("#course")).to_have_attribute("aria-valuenow", "0")
    await page.locator("#fly").click()
    await expect(page.locator("#fly")).to_be_hidden()
    await page.keyboard.down("Space")
    await expect(page.locator("#speed")).to_have_class("boost")
    await expect(page.locator("#hits")).to_have_text("1")
    await page.keyboard.up("Space")
    await expect(page.locator("#speed")).not_to_have_class("boost")
    await page.locator("#metrics").click()
    await expect(page.locator("#flightDelay")).to_contain_text("ms")
    assert await page.locator("#responseTest").is_hidden()
    return "#flightDelay"


async def shooting(page):
    await page.locator("#metrics").click()
    await page.locator("#measure").click()
    await expect(page.locator("#measured")).to_contain_text("ms", timeout=9000)
    assert await page.locator("#flight").is_hidden()
    return "#measured"


async def check(page, vm, codec, *, keep, shots):
    name = vm.game
    card = page.locator(f'.game[data-id="{name}"]')
    standby = card.locator(".standby")

    async def shot(stage):
        if shots:
            await page.screenshot(path=shots / f"{name}-{stage}.png")

    await expect(card).to_be_visible()
    check_idle()
    if keep:
        before = time.monotonic()
        # Rapid Keep ready followed by Play must use the same reservation.
        await card.evaluate("""card => {
            card.querySelector('.standby').click()
            card.querySelector('.card').click()
        }""")
        await expect(page.locator("#connecting p")).to_contain_text("return to the library")
        assert vm.state()["keep"]
        await expect(page.locator("#bootSteps [aria-current=step]")).to_be_visible()
        await shot("boot")
        await page.locator("#loadInLibrary").click()
        await expect(page.locator("#shell")).to_be_visible()
        await wait_for(vm, "ready", 200)
        print(name, "ready in", round(time.monotonic() - before, 2), "s")
        await expect(card.locator("small")).to_contain_text("Ready until", timeout=6000)
        await shot("ready")
    await card.locator(".card").click()
    await expect(page.locator("#stats")).to_contain_text(codec, timeout=15000 if keep else 210000)
    await expect(page.locator("#bootSteps")).to_be_hidden()
    assert vm.state()["phase"] == "playing"
    session = vm.state()["session"]
    assert session["app"] == name and session["virtual"] and session["keep"] == keep
    await shot("play")
    result = await (flight(page) if name == "slipstream" else shooting(page))
    await expect(page.locator("#rtt")).to_contain_text("ms")
    await expect(page.locator("#decodeTime")).to_contain_text("ms")
    await expect(page.locator("#frameTime")).to_contain_text("ms")
    await page.locator("#vmInfo summary").click()
    await expect(page.locator("#vmGraphics")).to_contain_text("VirGL" if name == "slipstream" else "Venus")
    await expect(page.locator("#vmTime")).to_contain_text("Prepared in")
    await expect(page.locator("#vmRAM")).to_contain_text("MiB", timeout=6000)
    await expect(page.locator("#vmCPU")).to_contain_text("%", timeout=6000)
    if name == "range":
        await expect(page.locator("#vmSource")).to_contain_text("shader hits")
    print(
        name,
        "first frame",
        await page.locator("#firstFrame").inner_text(),
        "input",
        await page.locator(result).inner_text(),
        await page.locator("#stats").inner_text(),
        "VM usage",
        await page.locator("#vmCPU").inner_text(),
        await page.locator("#vmRAM").inner_text(),
    )
    await shot("metrics")
    await page.keyboard.press("Escape")
    await expect(page.locator("#performance")).to_be_hidden()
    await page.locator("#metrics").click()
    await page.locator("#pinStats input").check()
    await expect(page.locator("#performance")).to_be_hidden()
    await expect(page.locator("#liveStats")).to_be_visible()
    await expect(page.locator("#pinnedFps")).to_contain_text("fps")
    await expect(page.locator("#pinnedPing")).to_contain_text("ms RTT")
    await expect(page.locator("#pinnedSize")).to_have_text(f"{vm.spec.height}p")
    await expect(page.locator("canvas")).to_be_focused()
    await page.locator("#full").click()
    await expect(page.locator("#full")).to_have_attribute("aria-label", "Exit fullscreen")
    await expect(page.locator("#liveStats")).to_be_visible()
    await shot("stats")
    await page.mouse.move(400, 1)
    await page.locator("#full").click()
    await expect(page.locator("#full")).to_have_attribute("aria-label", "Fullscreen")
    # Headless Chromium keeps background pages visible. Exercise its normal
    # visibility handler and verify the real VM paused in the worker.
    await page.evaluate("""() => {
        Object.defineProperty(document,'hidden',{configurable:true,value:true})
        document.dispatchEvent(new Event('visibilitychange'))
    }""")
    await wait_for(vm, "paused")
    await expect(page.locator("#liveStats")).to_be_hidden()
    await page.evaluate("""() => {
        delete document.hidden
        document.dispatchEvent(new Event('visibilitychange'))
    }""")
    await expect(page.locator("#stats")).to_contain_text(codec, timeout=15000)
    assert vm.state()["session"]["sid"] == session["sid"]
    if codec == "AV1":
        # Some browsers advertise AV1 and fail only when decoding. Fail the
        # 10-bit and the 8-bit decoder on a live VM, then use real H.264.
        await page.evaluate("""() => {
            const original = VideoDecoder.prototype.decode, failed = new Set()
            VideoDecoder.prototype.decode = function (chunk) {
                if (failed.size < 2) failed.add(this)
                if (!failed.has(this)) return original.call(this, chunk)
                throw new DOMException('test decoder loss', 'EncodingError')
            }
        }""")
        await expect(page.locator("#stats")).to_contain_text("H.264", timeout=15000)
        assert vm.state()["session"]["sid"] == session["sid"]
        assert await page.evaluate("localStorage.getItem('virtax-fps')") is None
        print(name, "live decoder fallback preserved the VM")
    await page.locator("#leave").click()
    await wait_for(vm, "paused")
    await page.reload()
    await expect(page.locator("#now small")).to_have_text("Paused in your VM")
    await page.locator("#resume").click()
    await expect(page.locator("#stats")).to_contain_text(codec, timeout=15000)
    assert vm.state()["session"]["sid"] == session["sid"]
    await expect(page.locator("#liveStats")).to_be_visible()
    await page.locator("#metrics").click()
    await page.locator("#pinStats input").uncheck()
    await page.keyboard.press("Escape")
    await expect(page.locator("#liveStats")).to_be_hidden()
    if name == "slipstream":
        assert await page.locator("#fly").is_hidden()
        assert int(await page.locator("#hits").text_content()) >= 1
    await page.locator("#tune").click()
    await expect(page.locator("[name=height]")).to_have_value(str(vm.spec.height))
    await expect(page.locator("[name=height]")).to_be_disabled()
    fps = 120 if await page.locator('[name=fps] option[value="120"]').count() else 30
    await page.locator("[name=fps]").select_option(str(fps))
    await page.locator("[name=quality]").select_option("high")
    new_sockets = []
    page.on("websocket", new_sockets.append)
    await page.locator("#quality .accent").click()
    await expect(page.locator("#stats")).to_contain_text(codec, timeout=15000)
    await expect(page.locator("#tune")).to_be_enabled()
    page.remove_listener("websocket", new_sockets.append)
    assert not new_sockets, "Changing settings disconnected a live viewer"
    assert vm.state()["session"]["fps"] == fps
    await expect(page.locator("canvas")).to_be_focused()
    assert await page.evaluate("localStorage.getItem('virtax-fps')") is None
    assert await page.evaluate("id => localStorage.getItem('virtax-' + id + '-fps')", name) == str(fps)
    assert vm.state()["session"]["sid"] == session["sid"]
    if name == "slipstream":
        assert int(await page.locator("#hits").text_content()) >= 1
        await page.keyboard.press("r")
        await expect(page.locator("#hits")).to_have_text("0")
        await expect(page.locator("#course")).to_have_attribute("aria-valuenow", "0")
    ticket = vm.state()["ticket"]
    await page.locator("#player .end").click()
    await page.locator("#confirm .danger").click()
    await expect(page.locator("#shell")).to_be_visible()
    await expect(page.locator("#now")).to_be_hidden()
    if keep:
        await page.locator("#vmTab").click()
        await wait_for(vm, "ready", 45)
        assert vm.state()["ticket"] != ticket
        await expect(card.locator("small")).to_contain_text("Ready until", timeout=6000)
        await standby.click()
    await wait_for(vm, "off", 30)
    print(name, "pause, resume, video change, end and release passed")


async def run(games, *, keep=True, h264=False, shots=None):
    async with library(games) as (browser, url, units):
        page = await browser.new_page(viewport={"width": 1366, "height": 790})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        if h264:
            await page.add_init_script("""{
                const check = VideoDecoder.isConfigSupported.bind(VideoDecoder)
                VideoDecoder.isConfigSupported = config => config.codec.startsWith('av01') ?
                    Promise.resolve({supported:false}) : check(config)
            }""")
        await page.goto(url)
        await page.locator("#vmTab").click()
        for vm in units.values():
            await check(page, vm, "H.264" if h264 else "AV1", keep=keep, shots=shots)
            assert not errors, errors


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--game", choices=GAMES)
    parser.add_argument("--once", action="store_true", help="Exercise Play without preloading")
    parser.add_argument("--h264", action="store_true", help="Simulate a browser without AV1")
    parser.add_argument("--shots", type=Path)
    args = parser.parse_args()
    asyncio.run(
        run([args.game] if args.game else GAMES, keep=not args.once, h264=args.h264, shots=args.shots)
    )
