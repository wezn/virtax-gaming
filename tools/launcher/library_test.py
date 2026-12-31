"""Offline Chromium regression tests for the library. See library_measure for comparison runs."""

import asyncio
import re

from playwright.async_api import async_playwright, expect

from tools.launcher.library import read, write
from tools.launcher.library_fixture import SOFTWARE, av1_card, game, studio
from tools.launcher.library_measure import keyboard, scenarios, visit


async def search(browser, frame):
    async with studio("large", frame) as (host, url):
        settings = read(host.library.config)
        settings["apps"].extend(
            [game("a", "Two Moons"), game("b", "Two Moons"), game("no-art", "Palette", cover="gone.png")]
        )
        write(host.library.config, settings)
        async with visit(browser, url) as page:
            query = page.get_by_role("searchbox", name="Search your library")
            await page.keyboard.press("Control+k")
            await expect(query).to_be_focused()
            await query.fill("luna cafe")
            await expect(page.locator(".card strong")).to_have_text("Café Luna")
            await query.fill("two moons")
            await page.keyboard.press("Enter")
            await expect(page.locator(".card").first).to_be_focused()
            assert not host.streams
            await page.keyboard.press("Escape")
            await expect(query).to_have_value("")
            await expect(page.locator("nav [aria-current]")).to_be_focused()
            await page.locator("#all").click()
            await expect(page.locator("#more")).to_be_visible()
            await page.locator("#more").click()
            await expect(page.locator(".card").nth(48)).to_be_focused()
            await page.keyboard.press("/")
            await query.fill("palette")
            await expect(page.locator(".card .scene svg")).to_be_visible()
            await query.fill("495")
            await page.keyboard.press("ArrowDown")
            await expect(page.locator(".card")).to_be_focused()
            await page.keyboard.press("Enter")
            await expect(page.locator("canvas")).to_be_focused()
            assert host.streams[0][0] == "star-495"


async def responsive(browser, frame):
    async with studio("large", frame) as (_, url), visit(browser, url, phone=True) as page:
        await page.emulate_media(reduced_motion="reduce")
        await page.locator("#all").tap()
        await expect(page.locator(".card").first).to_be_visible()
        for width, height in [(320, 568), (390, 844), (640, 400), (768, 1024), (1920, 1080), (2560, 1440)]:
            await page.set_viewport_size({"width": width, "height": height})
            assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
            await expect(page.locator(".game[data-id=long] .card")).to_have_accessible_name(
                re.compile("Cobalt" * 13)
            )
            assert await page.locator(".card").first.evaluate(
                "e => getComputedStyle(e).transitionDuration === '0s'"
            )
        await page.set_viewport_size({"width": 320, "height": 568})
        await page.locator(".game[data-id=orbit] .favorite").tap()
        await expect(page.locator(".game[data-id=orbit] .favorite")).to_have_attribute(
            "aria-pressed", "false"
        )
        await page.reload()
        await expect(page.locator(".game[data-id=orbit] .favorite")).to_have_attribute(
            "aria-pressed", "false"
        )


async def discovery(browser, frame):
    async with studio("discovery", frame) as (host, url), visit(browser, url, phone=True) as page:
        await page.set_viewport_size({"width": 320, "height": 640})
        await page.locator('nav [data-tab="library"]').tap()
        find = page.get_by_role("button", name="Find games")
        await find.tap()
        dialog = page.get_by_role("dialog", name="Find games")
        await expect(dialog.get_by_role("checkbox")).to_have_count(7)
        assert await dialog.evaluate("e => e.scrollWidth <= e.clientWidth")
        await dialog.get_by_role("checkbox", name="Sky Race Steam").tap()
        await dialog.get_by_role("button", name="Close").tap()
        assert not host.library.state.exists()
        await find.tap()
        add = dialog.get_by_role("button", name="Add selected")
        await expect(add).to_be_disabled()
        await dialog.get_by_role("searchbox").fill("cafe")
        await expect(dialog.get_by_role("checkbox")).to_have_count(1)
        await dialog.get_by_role("checkbox").tap()
        await expect(add).to_be_enabled()
        (host.library.config.parent / "steamapps/appmanifest_6.acf").unlink()
        await add.tap()
        await expect(dialog.get_by_role("alert")).to_contain_text("selection changed")
        await dialog.get_by_role("button", name="Check again").tap()
        await expect(dialog.get_by_role("checkbox")).to_have_count(6)
        await dialog.get_by_role("checkbox", name="Emerald Isles Prism").tap()
        await dialog.get_by_role("checkbox", name="Sky Race Steam").tap()
        await add.tap()
        await expect(dialog).to_be_hidden()
        await page.reload()
        await page.locator('nav [data-tab="library"]').tap()
        for name in ("Emerald Isles", "Sky Race"):
            await expect(page.locator(".card strong").filter(has_text=name)).to_have_count(1)
        assert not host.streams and not host.desktop and not host.library.describe()["recent"]


async def run():
    frame = av1_card()
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(args=SOFTWARE)
        for case, keys in [("large", 7), ("paused", 1)]:
            sample = await keyboard(browser, frame, case)
            assert sample["keys"] == keys and not sample["lostOnReturn"] and not sample["missedEnter"]
        observations = await scenarios(browser, frame, None)
        assert not any(value for key, value in observations.items() if key.startswith("lost")), observations
        assert observations["mountedCards"] <= 48
        await search(browser, frame)
        await responsive(browser, frame)
        await discovery(browser, frame)
        await browser.close()
    print("Offline library journeys passed in Chromium with a simulated desktop and VMs")


if __name__ == "__main__":
    asyncio.run(run())
