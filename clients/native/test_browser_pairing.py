"""The real app beside a real browser. Set VIRTAX_TEST_CHROMIUM to a trusted Chromium."""

import os

import pytest

from .desktop import fixture
from .test_desktop import Keyring, pictures, running, saved  # noqa: F401

CHROMIUM = os.environ.get("VIRTAX_TEST_CHROMIUM")


@pytest.mark.skipif(not CHROMIUM, reason="Set VIRTAX_TEST_CHROMIUM to pair with a real browser")
async def test_invite_pair_play_and_remove_in_chromium(window, tmp_path, pictures):  # noqa: F811
    from playwright.async_api import async_playwright, expect

    from tools.launcher import accounts_test as account

    keyring = Keyring()
    async with fixture.library(pictures) as stack, async_playwright() as pw:
        chromium = await pw.chromium.launch(executable_path=CHROMIUM, chromium_sandbox=True)
        page = await chromium.new_page(ignore_https_errors=True)
        try:
            async with running(stack, tmp_path, keyring, origin="") as driver:
                await driver.on("setup")
                invite = stack.invite_url(stack.invite(["range"], name="Alice"))
                driver.lib.SDL_SetClipboardText(invite.encode())
                await driver.key(25, modifiers=0x40)  # Ctrl+V
                await driver.key(40)
                await driver.on("sign-in")
                await driver.choose("stay")
                await driver.choose("go")
                await driver.on("pair")
                await driver.choose("open")
                await driver.until(lambda: driver.opened)
                # A new player's invite opens first. They sign in, then go to Account.
                assert driver.opened == [invite]
                await page.goto(driver.opened[0])
                await expect(page.locator("#invited")).to_be_visible()
                await page.locator("#remember").check()
                await page.locator("#start").click()
                await account.provider_sign_in(page, "alice")
                await account.library_ready(page, stack)
                await page.goto(stack.origin + "/account")
                await expect(page.locator("#pairCode")).to_have_value("")
                await page.locator("#pairCode").fill(stack.codes[-1])
                await page.locator("#review").click()
                await expect(page.locator("#compareCode")).to_have_text(stack.codes[-1])
                await expect(page.locator("#duration")).to_contain_text("30 days")
                await page.locator("#approve").click()
                await expect(page.locator("#status")).to_contain_text("Approved")

                await driver.on("library")
                assert [i.label for i in driver.app.ui.view.items if i.kind == "card"] == ["Vector Range"]
                assert keyring.saved[stack.origin] not in (tmp_path / "settings.json").read_text()
                await driver.choose(("play", "range"))
                await driver.until(
                    lambda: stack.rooms and next(iter(stack.rooms.values()))[0].machine.streams
                )

                # Removing the device in the browser ends the game here and the stored sign-in.
                await page.reload()
                device = page.locator("#devices li").filter(has_text="Virtax desktop")
                await expect(device).to_have_count(1)
                await device.get_by_role("button").click()
                await expect(device).to_have_count(0)
                await driver.on("sign-in")
                assert stack.origin not in keyring.saved
            assert saved(tmp_path)["origin"] == stack.origin
        finally:
            await chromium.close()
