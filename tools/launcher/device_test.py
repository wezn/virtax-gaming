"""Trusted Chromium approval with a cookie-free test viewer and simulated VMs."""

import asyncio
import json
import tempfile
import time
from pathlib import Path

from playwright.async_api import async_playwright, expect

from tools.launcher import accounts_fixture as fx
from tools.launcher import accounts_test as browser
from tools.launcher.device_fixture import Native


async def review(page, ticket):
    code = ticket["user_code"]
    await page.locator("#pairCode").fill(code.lower().replace("-", ""))
    await page.locator("#review").click()
    await expect(page.locator("#consent")).to_be_visible()
    await expect(page.locator("#compareCode")).to_have_text(code)
    assert code not in page.url and ticket["device_code"] not in page.url
    assert not await page.evaluate(
        "code => [localStorage, sessionStorage].some(store => JSON.stringify(store).includes(code))",
        code,
    )


async def exercise(pw, folder, stack):
    async with Native(stack) as app, fx.Browser(stack) as bob:
        await bob.sign_in("bob", invite=stack.invite(["range"], name="Bob"))
        ticket = await app.request_code()
        context, page = await browser.profile(pw, folder / "trusted")
        try:
            errors = []
            page.on("pageerror", lambda exc: errors.append(type(exc).__name__))
            await browser.redeem(page, stack, stack.invite(["range"], name="Alice"), "alice")
            await browser.library_ready(page, stack)
            await page.goto(ticket["verification_uri"])
            await expect(page.locator("#name")).to_have_text("Alice")
            await expect(page.locator("#pairCode")).to_have_value("")
            await page.set_viewport_size({"width": 360, "height": 740})
            await review(page, ticket)
            await expect(page.locator("#duration")).to_contain_text("30 days")
            assert await page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            await page.locator("#deny").click()
            await expect(page.locator("#status")).to_contain_text("Access denied")
            assert await app.poll(ticket["device_code"]) == (400, {"error": "access_denied"})
            alternate = await app.request_code(remember=False)
            await review(page, alternate)
            await expect(page.locator("#duration")).to_contain_text("Temporary")
            await page.locator("#switch").click()
            await browser.provider_sign_in(page, "bob")
            await expect(page.locator("#name")).to_have_text("Bob")
            await expect(page.locator("#pairCode")).to_have_value("")
            await review(page, alternate)
            await page.locator("#deny").click()
            await expect(page.locator("#status")).to_contain_text("Access denied")
            assert await app.poll(alternate["device_code"]) == (400, {"error": "access_denied"})
            await page.locator("#signout").click()
            await page.wait_for_url(stack.origin + "/signin")
            await page.goto(stack.origin + "/account")
            await page.locator("#remember").check()
            await page.locator("#start").click()
            await browser.provider_sign_in(page, "alice")
            await expect(page.locator("#name")).to_have_text("Alice")
            stack.offset += 11 * 60
            ticket = await app.request_code()
            await page.locator("#pairCode").fill(ticket["user_code"])
            await page.locator("#review").click()
            await expect(page.locator("#status")).to_contain_text("Sign in again")
            await page.locator("#status button").click()
            await browser.provider_sign_in(page, "alice")
            await expect(page.locator("#status")).to_contain_text("Confirmed")
            await review(page, ticket)
            await expect(page.locator("#access")).to_contain_text("Alice")
            await page.locator("#approve").click()
            await expect(page.locator("#status")).to_contain_text("Approved")
            stack.offset += ticket["interval"]
            status, tokens = await app.poll(ticket["device_code"])
            assert status == 200 and (await app.use(tokens))["name"] == "Alice"
            await page.reload()
            device = page.locator("#devices li").filter(has_text="Virtax desktop")
            await expect(device).to_have_count(1)
            _, _, stream = await app.launch("range")
            _, _, other = await bob.launch("range")
            try:
                assert await fx.frame(stream) and await fx.frame(other)
                t0 = time.monotonic()
                await device.get_by_role("button").click()
                assert await fx.closed(stream, 3) == 4401
                removed_ms = round((time.monotonic() - t0) * 1000)
                await expect(device).to_have_count(0)
                assert (await app.renew(tokens["refresh_token"]))[0] == 400
                assert await fx.frame(other)
            finally:
                await stream.close()
                await other.close()
            assert not errors
            return {
                "vms": "simulated",
                "consent": True,
                "account_switch": True,
                "lost_device_ms": removed_ms,
                "peer_playing": True,
            }
        finally:
            await context.close()


async def main():
    with tempfile.TemporaryDirectory() as folder:
        async with fx.stack(b"test", native_pairing=True) as stack, async_playwright() as pw:
            print(json.dumps(await exercise(pw, Path(folder), stack)))


if __name__ == "__main__":
    asyncio.run(main())
