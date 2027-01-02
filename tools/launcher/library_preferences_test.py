"""Exercise existing browser preference keys with disposable Chromium profiles."""

import asyncio

from playwright.async_api import expect

from tools.launcher.library_fixture import studio
from tools.launcher.library_measure import visit


async def values(page):
    return await page.evaluate("Object.fromEntries(Object.entries(localStorage))")


async def migration(browser, frame):
    previous = {
        "virtax-height": "1440",
        "virtax-fps": "60",
        "virtax-quality": "high",
        "virtax-range-fps": "90",
        "virtax-range-quality": "ultra",
        "virtax-slipstream-fps": "30",
        "virtax-slipstream-quality": "economy",
        "virtax-layout": "de",
        "virtax-touch": "on",
        "virtax-show-stats": "on",
        "unrelated": "unchanged",
    }
    async with studio("other", frame) as (host, url), visit(browser, url, vm=True) as page:
        await page.evaluate("items => Object.assign(localStorage, items)", previous)
        await page.reload()
        await expect(page.locator("#pinStats input")).to_be_checked()
        await page.locator("#settings").click()
        dialog = page.get_by_role("dialog", name="Stream settings")
        height = dialog.get_by_role("combobox", name="Resolution", exact=True)
        fps = dialog.get_by_role("combobox", name="Frame rate", exact=True)
        tier = dialog.get_by_role("combobox", name="Video quality", exact=True)
        layout = dialog.get_by_role("combobox", name="Keyboard layout", exact=True)
        save = dialog.locator(".accent")
        await expect(dialog).to_have_accessible_description(
            "Browser defaults " + await page.locator("#applyHint").inner_text()
        )
        await expect(height).to_have_value("1440")
        await expect(fps).to_have_value("60")
        await expect(tier).to_have_value("high")
        await expect(page.locator("#layoutHint")).not_to_contain_text("Getting keyboard")
        if await layout.is_enabled():
            await expect(layout).to_have_value("de")
            await layout.select_option("us")
        await height.select_option("2160")
        await expect(fps).to_have_value("30")
        await page.keyboard.press("Escape")
        assert await values(page) == previous

        # An explicit fast desktop preference survives a reload, but
        # guests still inherit the ordinary rate and quality below.
        await page.locator("#settings").click()
        await fps.select_option("120")
        await tier.select_option("balanced")
        await save.click()
        previous["virtax-fastDesktop"] = "1440/120/balanced"
        assert await values(page) == previous
        await page.reload()
        await page.locator("#settings").click()
        await expect(height).to_have_value("1440")
        await expect(fps).to_have_value("120")
        await expect(tier).to_have_value("balanced")
        await page.keyboard.press("Escape")

        game = page.locator(".game[data-id=range]")
        settings = game.get_by_role("button", name="Stream settings for Vector Range")
        await settings.click()
        await expect(height).to_be_disabled()
        await expect(height).to_have_value("1080")
        await expect(fps).to_have_value("90")
        await expect(tier).to_have_value("ultra")
        await expect(layout).to_be_hidden()
        await fps.select_option("120")
        await tier.select_option("balanced")
        await save.click()
        updated = {**previous, "virtax-range-fps": "120", "virtax-range-quality": "balanced"}
        assert await values(page) == updated and not host.streams
        await page.reload()
        await game.locator(".card").click()
        await expect(page.locator("canvas")).to_be_focused()
        codec = host.streams[-1][1]["codec"]
        assert codec in ("av1", "av1-10")
        assert host.streams[-1] == ("range", {"codec": codec, "fps": 120, "quality": "balanced"})
        await expect(page.locator("#touch")).to_be_visible()
        await page.locator("#tune").click()
        await expect(page.locator("#settingsScope")).to_contain_text("Vector Range")
        await expect(page.locator("#inheritSetting")).to_be_hidden()
        await fps.select_option("30")
        await tier.select_option("high")
        await save.click()
        updated.update({"virtax-range-fps": "30", "virtax-range-quality": "high"})
        assert await values(page) == updated
        await page.locator("#leave").click()
        await expect(page.locator("#now small")).to_have_text("Paused in your VM")
        await settings.click()
        await dialog.get_by_role("checkbox").check()
        await expect(fps).to_be_disabled()
        await expect(fps).to_have_value("60")
        await expect(tier).to_have_value("high")
        await dialog.locator(".close").click()
        assert await values(page) == updated
        await settings.click()
        await dialog.get_by_role("checkbox").check()
        await save.click()
        inherited = {k: v for k, v in previous.items() if not k.startswith("virtax-range-")}
        assert await values(page) == inherited
        await page.reload()
        await page.locator("#resume").click()
        await expect(page.locator("canvas")).to_be_focused()
        assert host.streams[-1] == ("range", {"codec": codec, "fps": 60, "quality": "high"})
        assert await values(page) == inherited


async def unavailable(browser, frame):
    async with studio("large", frame) as (_, url), visit(browser, url, phone=True) as page:
        await page.set_viewport_size({"width": 320, "height": 568})
        await page.evaluate("""Object.assign(localStorage, {
          'virtax-height':'720', 'virtax-fps':'NaN', 'virtax-quality':'missing', 'virtax-layout':'de'
        })""")
        await page.route("**/api/keyboards", lambda route: route.fulfill(json={}))
        await page.reload()
        await page.locator("#settings").tap()
        await expect(page.locator("#layoutHint")).to_contain_text("Using US keys")
        await expect(page.locator("[name=layout]")).to_be_disabled()
        for key, value in (("height", "1080"), ("fps", "60"), ("quality", "balanced")):
            await expect(page.locator(f"[name={key}]")).to_have_value(value)
        assert await page.locator("#quality").evaluate("d => d.scrollWidth <= d.clientWidth")
        await page.locator("#quality .accent").tap()
        assert (await values(page))["virtax-layout"] == "de"
        for failure in ("quota", "denied"):
            await page.add_init_script(
                """Storage.prototype.setItem = Storage.prototype.removeItem =
                    () => {throw new DOMException('full','QuotaExceededError')}"""
                if failure == "quota"
                else """Object.defineProperty(window,'localStorage', {
                    get() {throw new DOMException('no storage','SecurityError')}
                })"""
            )
            await page.reload()
            await page.locator("#settings").tap()
            await page.locator("[name=height]").select_option("900")
            await page.locator("#quality .accent").tap()
            await expect(page.locator("#toast")).to_contain_text("until you reload")
            await page.locator("#settings").tap()
            await expect(page.locator("#storageHint")).to_be_visible()
            await expect(page.locator("[name=height]")).to_have_value("900")
            await page.locator("#quality .close").tap()
            await page.locator(".game[data-id=orbit] .card").tap()
            await expect(page.locator("canvas")).to_be_focused()
            await page.locator("#leave").tap()
            await expect(page.locator("#now")).to_be_visible()
            await page.locator("#now .end").tap()
            await page.locator("#confirmAction").tap()
            await expect(page.locator("#now")).to_be_hidden()


async def slow_keyboards(browser, frame):
    async with studio("paused", frame) as (host, url), visit(browser, url) as page:
        waiting, release = asyncio.Event(), asyncio.Event()

        async def delay(route):
            waiting.set()
            await release.wait()
            await route.fulfill(json={})

        await page.route("**/api/keyboards", delay)
        try:
            await page.reload()
            await asyncio.wait_for(waiting.wait(), timeout=3)
            await expect(page.locator("#resume")).to_be_focused(timeout=2000)
            await page.keyboard.press("Enter")
            await expect(page.locator("canvas")).to_be_focused(timeout=2000)
            assert host.streams[-1][0] == "range"
        finally:
            release.set()
        await page.unroute_all(behavior="wait")
