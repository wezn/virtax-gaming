"""Switch between two real, independently paused game VMs in the private test library."""

import argparse
import asyncio
from pathlib import Path

from playwright.async_api import expect

from tools.launcher import vm_test


async def move(browser, url, page, vm, errors, shots):
    """Two independent browser profiles, one machine and one input owner."""
    other = await browser.new_page(viewport={"width": 390, "height": 844})
    other.on("pageerror", lambda error: errors.append(str(error)))
    await other.add_init_script("""{
        const check = VideoDecoder.isConfigSupported.bind(VideoDecoder)
        VideoDecoder.isConfigSupported = q => q.codec.startsWith('av01') ?
            Promise.resolve({supported:false}) : check(q)
    }""")
    old = vm.state()["session"]["sid"]
    await other.goto(url.replace("/#", "/?view=vm#"))
    await expect(other.locator("#resume")).to_have_text("Move here")
    await other.locator("#resume").click()
    await expect(other.locator("#confirmTitle")).to_have_text("Move Slipstream here?")
    assert await other.evaluate("document.documentElement.scrollWidth <= innerWidth")
    if shots:
        await other.screenshot(path=shots / "move.png")
    await other.keyboard.press("Escape")
    await expect(page.locator("#stats")).to_contain_text("AV1")
    await page.locator("canvas").focus()
    await page.keyboard.down("Space")
    await expect(page.locator("#speed")).to_have_class("boost")
    await other.locator(".game[data-id=slipstream] .card").click()
    await other.locator("#confirm .accent").click()
    await expect(page.locator("#toast")).to_contain_text("moved to your other screen")
    await page.keyboard.up("Space")
    await expect(other.locator("#stats")).to_contain_text("H.264", timeout=15000)
    await expect(other.locator("#flight")).to_be_visible()
    await expect(other.locator("#speed")).not_to_have_class("boost")
    assert int(await other.locator("#hits").text_content()) >= 1
    assert vm.state()["session"]["sid"] == old
    await expect(page.locator("#resume")).to_have_text("Move here", timeout=6500)
    await page.locator("#resume").click()
    await page.locator("#confirm .accent").click()
    await expect(other.locator("#player")).to_be_hidden()
    await expect(page.locator("#stats")).to_contain_text("AV1", timeout=15000)
    assert vm.state()["session"]["sid"] == old
    assert int(await page.locator("#hits").text_content()) >= 1
    await other.close()
    print("Moved a live race between two browser profiles, released boost and kept the score")


async def run(shots=None, *, both=False):
    async with vm_test.library(["range", "slipstream"]) as (browser, url, units):
        page = await browser.new_page(viewport={"width": 1440, "height": 910})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        await page.goto(url)
        await page.locator("#vmTab").click()
        shooting, flight = units["range"], units["slipstream"]
        first = page.locator(".game[data-id=range]")
        second = page.locator(".game[data-id=slipstream]")
        score = "document.querySelector('canvas').getContext('2d').getImageData(690,75,1,1).data[1] > 160"

        async def playing(vm, wait_ms=15000):
            await expect(page.locator("#stats")).to_contain_text("fps", timeout=wait_ms)
            assert vm.state()["phase"] == "playing"
            assert sum(unit.state()["phase"] == "playing" for unit in units.values()) == 1
            return vm.state()["session"]["sid"]

        async def leave(vm):
            await page.locator("#leave").click()
            await vm_test.wait_for(vm, "paused")
            await expect(page.locator("#now small")).to_have_text("Paused in your VM")
            await expect(page.locator("#now strong")).to_have_text(vm.spec.name)

        async def switch(vm, *, ready=False, full=False):
            if full:
                await page.mouse.move(400, 3)
            await page.locator("#switchGame").click()
            item = page.locator(f'#gameChoices button[data-id="{vm.game}"]')
            await expect(item).to_contain_text("Ready to play" if ready else "Resume")
            if not ready:
                assert (await item.locator("img").get_attribute("src")).startswith("blob:")
            if shots:
                await page.screenshot(path=shots / f"switch-to-{vm.game}.png")
            await item.click()
            sid = await playing(vm)
            assert await page.evaluate("!!document.fullscreenElement") == full
            await expect(page.locator("#playing")).to_have_text(vm.spec.name)
            elapsed = await page.locator("#firstFrame").text_content()
            print(f"Switched to {vm.spec.name} in {elapsed}")
            return sid

        await first.locator(".standby").click()
        await vm_test.wait_for(shooting, "ready", 210)
        await expect(first.locator("small")).to_contain_text("Ready until", timeout=8000)
        if both:
            await second.locator(".standby").click()
            await vm_test.wait_for(flight, "ready", 60)
            await expect(second.locator("small")).to_contain_text("Ready until", timeout=8000)
        await first.locator(".card").click()
        initial = await playing(shooting)
        if not both:
            await expect(page.locator("#switchGame")).to_be_hidden()
        assert not await page.evaluate(score)
        await page.locator("canvas").click()
        async with asyncio.timeout(5):
            while not await page.evaluate(score):
                await page.wait_for_timeout(40)
        if both:
            race = await switch(flight, ready=True)
        else:
            await leave(shooting)
            # Boot another game from scratch while the first stays paused.
            await second.locator(".card").click()
            race = await playing(flight, 75000)
        assert shooting.state()["phase"] == "paused"
        await vm_test.flight(page)
        await page.keyboard.press("Escape")
        await page.locator("#switchGame").click()
        await page.keyboard.press("Escape")
        await expect(page.locator("canvas")).to_be_focused()
        assert flight.state()["phase"] == "playing"
        await page.locator("#full").click()
        await expect(page.locator("#full")).to_have_attribute("aria-label", "Exit fullscreen")
        assert await switch(shooting, full=True) == initial and await page.evaluate(score)
        assert flight.state()["phase"] == "paused"
        assert await switch(flight, full=True) == race
        assert shooting.state()["phase"] == "paused"
        await page.mouse.move(400, 3)
        await page.locator("#full").click()
        await expect(page.locator("#full")).to_have_attribute("aria-label", "Fullscreen")
        assert int(await page.locator("#hits").text_content()) >= 1
        await leave(flight)
        assert race != initial
        await expect(page.locator('.game .artwork img[src^="blob:"]')).to_have_count(2)
        assert not await page.evaluate("Object.values(localStorage).some(x => x.startsWith('blob:'))")
        if shots:
            await page.screenshot(path=shots / "paused.png")
        print("Switched in fullscreen and retained both games with tab-local previews")
        # Browser storage is not the source of either running session.
        await page.reload()
        await expect(page.locator("#vmTab")).to_have_attribute("aria-current", "page")
        await expect(page.locator('.game .artwork img[src^="blob:"]')).to_have_count(0)
        await expect(page.locator("#now strong")).to_have_text("Slipstream")
        await expect(page.locator("#otherPaused button")).to_have_text("Vector Range")
        for card in first, second:
            await expect(card.locator(".vm-play")).to_have_text("Resume")
            await expect(card.locator(".standby")).to_have_text("End session")
        if shots:
            await page.screenshot(path=shots / "switch.png")
            await page.set_viewport_size({"width": 390, "height": 844})
            assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            await page.screenshot(path=shots / "switch-mobile.png", full_page=True)
            await page.set_viewport_size({"width": 1440, "height": 910})
        await page.locator("#otherPaused button").click()
        assert await playing(shooting) == initial and await page.evaluate(score)
        assert flight.state()["phase"] == "paused"
        print("Vector Range retained its score while Slipstream played")
        await leave(shooting)
        await second.locator(".card").click()
        assert await playing(flight) == race
        await expect(page.locator("#fly")).to_be_hidden()
        assert int(await page.locator("#hits").text_content()) >= 1
        await leave(flight)
        print("Slipstream retained its race while Vector Range played")
        # End only the older VM and opt out of its next fresh copy.
        await first.locator(".standby").click()
        await expect(page.locator("#keepNext input")).to_be_checked()
        await page.locator("#keepNext input").uncheck()
        await page.locator("#confirm .danger").click()
        await vm_test.wait_for(shooting, "off", 30)
        await expect(page.locator("#otherPaused")).to_be_hidden()
        assert flight.state()["session"]["sid"] == race and flight.state()["phase"] == "paused"
        await page.locator("#resume").click()
        assert await playing(flight) == race
        await move(browser, url, page, flight, errors, shots)
        await page.locator("#player .end").click()
        if both:
            await page.locator("#keepNext input").uncheck()
        else:
            await expect(page.locator("#keepNext")).to_be_hidden()
        await page.locator("#confirm .danger").click()
        await vm_test.wait_for(flight, "off", 30)
        await expect(page.locator("#now")).to_be_hidden()
        assert not errors, errors
        print("Ended the selected VM only, resumed the other game, released both machines")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shots", type=Path)
    parser.add_argument(
        "--both", action="store_true", help="Preload both games and switch directly into a ready VM"
    )
    args = parser.parse_args()
    asyncio.run(run(args.shots, both=args.both))
