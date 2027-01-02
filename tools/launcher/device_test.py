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


async def matching_browsers(stack, page):
    """Pick the right device even when the browser, OS and last four digits match."""
    agent = await page.evaluate("navigator.userAgent")
    async with fx.Browser(stack, agent) as first, fx.Browser(stack, agent) as second:
        for other, prefix in ((first, "11"), (second, "22")):
            assert await other.sign_in("alice") == (302, "/")
            # These two synthetic browser sessions have no dependent grants.
            # Give them deliberately colliding short IDs before listing them.
            session = stack.accounts.resolve(other.cookie().value)
            with stack.accounts.transaction() as db:
                db.execute(
                    "UPDATE sessions SET id = ? WHERE id = ?",
                    ("0" * 10 + prefix + "abcd", session.id),
                )
        await page.reload()
        rows = page.locator("#devices li")
        await expect(rows).to_have_count(3)
        others = rows.filter(has_not_text="this device")
        await expect(others).to_have_count(2)
        buttons = others.get_by_role("button")
        names = [await item.get_attribute("aria-label") for item in await buttons.all()]
        assert len(set(names)) == 2
        assert await page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        await others.filter(has_text="11abcd").get_by_role("button").click()
        await expect(rows).to_have_count(2)
        assert (await first.library())[0] == 401 and (await second.library())[0] == 200
        await others.get_by_role("button").click()
        await expect(rows).to_have_count(1)
        assert (await second.library())[0] == 401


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
            await matching_browsers(stack, page)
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
            player = next(item["id"] for item in stack.accounts.users() if item["label"] == "Alice")
            assert stack.accounts.expire(player, 7200)
            deadline = next(item["expires"] for item in stack.accounts.users() if item["id"] == player)
            local = await page.evaluate(
                """value => new Date(value * 1000).toLocaleString([], {dateStyle:'medium', timeStyle:'short'})""",
                deadline,
            )
            await review(page, ticket)
            await expect(page.locator("#access")).to_contain_text("Alice")
            await expect(page.locator("#duration")).to_contain_text(local)
            assert "30 days" not in await page.locator("#duration").inner_text()
            await page.locator("#approve").click()
            await expect(page.locator("#status")).to_contain_text("Approved")
            stack.offset += ticket["interval"]
            status, tokens = await app.poll(ticket["device_code"])
            assert status == 200 and (await app.use(tokens))["name"] == "Alice"
            await page.reload()
            device = page.locator("#devices li").filter(has_text="Virtax desktop")
            await expect(device).to_have_count(1)
            await expect(page.locator("#thisDevice")).to_contain_text(local)
            await expect(device).to_contain_text(local)
            assert await page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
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
                "trial_deadline": True,
                "matching_browsers": True,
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
