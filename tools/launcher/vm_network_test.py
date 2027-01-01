"""Change the speed of a test browser's loopback link during a real Virtax game."""

import argparse
import asyncio
import re
import time

from playwright.async_api import expect

from tools.launcher import vm_test
from tools.viewer_link import Link


async def change(page, vm, link, sockets, picture, *, mbps, delay, recover=False):
    """Observe the stream, verify real input, then restore the original target."""
    stats = page.locator("#stats")
    sid = vm.state()["session"]["sid"]
    before = len(sockets)
    normal = link.mbps, link.delay_ms
    target = await page.locator("#streamMode").text_content()
    start = time.monotonic()
    link.mbps, link.delay_ms = mbps, delay
    restore = page.locator("#restore")
    await expect(restore).to_be_visible(timeout=9000)
    elapsed = time.monotonic() - start
    # A second adjustment can follow the first if the link is still draining.
    sizes = "360|540|720"
    await expect(stats).to_contain_text(re.compile(f"^({sizes})p"), timeout=9000)
    await expect(page.locator("#streamMode")).to_contain_text(re.compile(f"({sizes})p"))
    if vm.game == "range":
        await page.locator("#measure").click()
        response = page.locator("#measured")
        await expect(response).to_contain_text("ms", timeout=9000)
    else:
        await page.locator("canvas").focus()
        await page.keyboard.down("Space")
        await expect(page.locator("#speed")).to_have_class("boost")
        await page.keyboard.up("Space")
        await expect(page.locator("#speed")).not_to_have_class("boost")
        response = page.locator("#flightDelay")
        await expect(response).to_contain_text("ms")
    print(
        vm.game,
        f"{mbps} Mbps, {delay * 2} ms added round trip",
        f"adjusted after {elapsed:.2f} s",
        await stats.inner_text(),
        "response",
        await response.inner_text(),
        flush=True,
    )
    if recover:
        # Stay slow through at least one full set of delivery samples.
        # An eager return to the original bitrate would cause another stall.
        while time.monotonic() - start < 10:
            assert await restore.is_visible()
            await page.wait_for_timeout(200)
    link.mbps, link.delay_ms = normal
    if recover:
        before_rise = time.monotonic()
        await expect(restore).to_be_hidden(timeout=45000)
        print(f"Original video target recovered automatically in {time.monotonic() - before_rise:.2f} s")
    else:
        await restore.click()
        await expect(restore).to_be_hidden()
    await expect(stats).to_contain_text(picture, timeout=9000)
    await expect(page.locator("#streamMode")).to_have_text(target)
    assert len(sockets) == before, "A video adjustment disconnected the game"
    assert vm.state()["session"]["sid"] == sid


async def roam(page, vm, link, sockets):
    """Change path latency, then walk down and back up a range of link speeds."""
    initial = link.delay_ms
    sid = vm.state()["session"]["sid"]
    target = await page.locator("#streamMode").text_content()
    stats = page.locator("#stats")
    restore = page.locator("#restore")
    for delay in (10, 38, 68, 26, initial):
        link.delay_ms = delay
        await page.wait_for_timeout(2700)
        await expect(stats).to_contain_text(re.compile(r"1[012]\d fps"), timeout=6000)
        await expect(restore).to_be_hidden()
        print(f"{delay * 2} ms added round trip", await stats.inner_text(), flush=True)
    for mbps in (25, 15, 9, 12, 25, 100):
        link.mbps = mbps
        await page.wait_for_timeout(5300)
        await expect(stats).to_contain_text("fps", timeout=6000)
        print(f"{mbps} Mbps", await stats.inner_text(), await page.locator("#rtt").inner_text(), flush=True)
    await expect(restore).to_be_hidden(timeout=45000)
    await expect(page.locator("#streamMode")).to_have_text(target)
    assert len(sockets) == 1 and vm.state()["session"]["sid"] == sid


async def run(game, *, h264=False, long_link=False, recover=False, roaming=False):
    link = Link(100, 68 if long_link else 22)
    async with vm_test.library([game], link={"profile": link}) as (browser, url, units):
        vm = units[game]
        page = await browser.new_page(viewport={"width": 1440, "height": 900})
        errors, sockets = [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("websocket", sockets.append)
        await page.add_init_script("""
            localStorage.setItem('virtax-fps', '120')
            localStorage.setItem('virtax-quality', 'high')
        """)
        if h264:
            await page.add_init_script("""{
                const check = VideoDecoder.isConfigSupported.bind(VideoDecoder)
                VideoDecoder.isConfigSupported = c => c.codec.startsWith('av01')
                    ? Promise.resolve({supported:false}) : check(c)
            }""")
        await page.goto(url)
        await page.locator("#vmTab").click()
        card = page.locator(f'.game[data-id="{game}"]')
        await card.locator(".standby").click()
        await vm_test.wait_for(vm, "ready", 210)
        await expect(card.locator("small")).to_contain_text("Ready until", timeout=10000)
        if roaming:
            # A path change while browsing must not cost another handshake
            # at Play or turn an untouched reservation into a live session.
            ticket = vm.state()["ticket"]
            assert len(sockets) == 1
            async with page.expect_websocket(lambda ws: ws.url.endswith("/stream/ready"), timeout=8500):
                assert await link.disconnect()
            assert len(sockets) == 2 and sockets[0].is_closed()
            sockets.pop(0)
            state = vm.state()
            assert state["phase"] == "ready" and state["ticket"] == ticket and not state["session"]
            print("Idle connection restored before Play. The original VM stayed ready.", flush=True)
        await card.locator(".card").click()
        stats = page.locator("#stats")
        await expect(stats).to_contain_text("H.264" if h264 else "AV1", timeout=15000)
        # Slipstream sends fast H.264 in a size that software decoders manage.
        picture = "720p" if h264 and game == "slipstream" else f"{vm.spec.height}p"
        await expect(stats).to_contain_text(picture)
        sid = vm.state()["session"]["sid"]
        if game == "range":
            await page.locator("canvas").click()
            await page.locator("#metrics").click()
        else:
            await vm_test.flight(page)
        await expect(page.locator("#rtt")).to_contain_text("ms")
        assert len(sockets) == 1
        if roaming:
            await roam(page, vm, link, sockets)
        for speed, delay in [(5, 35), (3, 30), (2, 60)] if game == "range" else [(2, 50)]:
            await change(
                page, vm, link, sockets, picture, mbps=speed, delay=delay, recover=recover and speed == 2
            )
        assert await page.evaluate("localStorage.getItem('virtax-quality')") == "high"
        assert await page.evaluate("localStorage.getItem('virtax-fps')") == "120"
        # This time interrupt TCP for real. Only this isolated relay's
        # sockets are affected. Keep the VM, score and owner session.
        assert await link.disconnect()
        await vm_test.wait_for(vm, "paused", 6)
        await expect(stats).to_contain_text(picture, timeout=15000)
        assert len(sockets) == 2 and vm.state()["session"]["sid"] == sid
        if game == "range":
            assert await page.evaluate(
                "document.querySelector('canvas').getContext('2d').getImageData(690,75,1,1).data[1]>160"
            )
        else:
            assert int(await page.locator("#hits").text_content()) >= 1
        assert not errors, errors
        print("All quality changes stayed connected. One forced disconnect resumed the original game.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--game", choices=["range", "slipstream"], default="range")
    parser.add_argument("--h264", action="store_true", help="Simulate a browser without AV1")
    parser.add_argument("--long-link", action="store_true", help="Start with a 136 ms round trip")
    parser.add_argument("--recover", action="store_true", help="Wait for automatic recovery after 2 Mbps")
    parser.add_argument("--roam", action="store_true", help="Also exercise changing RTT and moderate links")
    args = parser.parse_args()
    asyncio.run(
        run(args.game, h264=args.h264, long_link=args.long_link, recover=args.recover, roaming=args.roam)
    )
