"""Drive the room controls from a real browser without revealing a link in a log."""

import argparse
import asyncio
from contextlib import AsyncExitStack
from pathlib import Path

from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect

from serve.admission import Limits
from serve.http import Gateway
from serve.preview import Preview
from serve.room import Studio
from serve.virtax import Virtax
from tools.prove import ensure
from tools.recovery_test import check_widths


async def check(engine, out):
    out.mkdir(parents=True, exist_ok=True)
    async with engine, async_playwright() as pw, AsyncExitStack() as stack:
        s = Studio(engine, limits=Limits(seats=1, queue=2))
        await s.boot()

        async def site(**kwargs):
            gate = Gateway(s, origins=set(), **kwargs)
            server = await stack.enter_async_context(TestServer(gate.app, host="127.0.0.1"))
            origin = str(server.make_url("/")).rstrip("/")
            gate.origins.add(origin)
            return origin

        guest = await site(viewer_only=True)
        origin = await site(viewer_url=guest)
        browser = await pw.chromium.launch()
        stack.push_async_callback(browser.close)
        errors = []

        drops = []

        async def lose_reply(route):
            # The isolated studio accepts the request. Only the browser's reply disappears.
            resp = await route.fetch()
            ensure(resp.ok, "Discarded request failed before its response could be dropped")
            drops.append(resp.status)
            await route.abort()

        async def page(url, *, phone=False, drop_join=False, storage=True):
            p = await browser.new_page(viewport={"width": 390, "height": 844} if phone else None)
            p.on("pageerror", lambda err: errors.append(err.name))
            if not storage:
                await p.add_init_script("""Object.defineProperty(window, 'sessionStorage', {
                    get() { throw new DOMException('Unavailable', 'SecurityError') }
                })""")
            if drop_join:
                await p.route("**/api/join", lose_reply, times=1)
                # Hold the opening picture after the state has reached the page.
                # Controls must not become live until both have arrived.
                held = asyncio.Event()
                backlog = []
                released = False
                await p.add_init_script("""{
                    const Native = WebSocket
                    window.WebSocket = class extends Native {
                      constructor(...args) {
                        super(...args)
                        this.addEventListener('message', () => {window.firstUpdate = true})
                      }
                    }
                }""")

                def route_live(route):
                    server = route.connect_to_server()

                    def incoming(msg):
                        if not released and (backlog or isinstance(msg, bytes)):
                            backlog.append((route, msg))
                            held.set()
                        else:
                            route.send(msg)

                    server.on_message(incoming)

                await p.route_web_socket("**/api/live*", route_live)
            p.set_default_timeout(45000)
            await p.goto(url)
            await p.wait_for_function("!location.hash")
            if drop_join:
                await asyncio.wait_for(held.wait(), 12)
                await p.wait_for_function("window.firstUpdate === true")
                await expect(p.locator("#power")).to_have_count(0)
                released = True
                for route, msg in backlog:
                    route.send(msg)
            return p

        admin = await page(origin + "/studio#" + s.secret)
        await admin.wait_for_selector("#power:enabled")
        await check_widths(admin)

        async def click(op, where=None):
            scope = where or admin
            await scope.locator(f'[data-do="{op}"]:visible').first.click()

        popup = admin.locator("dialog[open]")
        await click("share-private")
        await popup.locator("#invite").wait_for()
        await check_widths(admin)
        private = await popup.locator("#invite").input_value()
        ensure(private.startswith(guest + "/play#"), "Private pass should use the viewer origin")
        one = await page(private, phone=True, drop_join=True)
        await one.wait_for_selector("#power:enabled")
        await expect(popup).to_contain_text("Pass closed")
        stale = await page(private)
        await expect(stale.locator(".blank")).to_contain_text("expired")
        await stale.close()
        await click("access", popup)
        await check_widths(admin)
        await click("new-pass", popup)
        pass_two = await popup.locator("#invite").input_value()
        await click("close", popup)
        await click("access")
        await click("revoke", popup)
        await expect(popup).to_contain_text("Unused passes · 0")
        stale = await page(pass_two)
        await expect(stale.locator(".blank")).to_contain_text("expired")
        await stale.close()
        await click("public", popup)
        invitation = await popup.locator("#invite").input_value()
        await click("close", popup)
        two = await page(invitation, phone=True)
        await expect(two.locator(".queue")).to_contain_text("#1")
        await click("access")
        await click("pause", popup)
        await expect(popup).to_contain_text("New arrivals paused")
        await check_widths(admin)
        await admin.screenshot(path=out / "room-controls.png")
        three = await page(invitation)
        await expect(three.locator(".blank")).to_contain_text("paused")
        await two.reload()
        await expect(two.locator(".queue")).to_contain_text("#1")
        await click("resume", popup)
        await expect(popup).to_contain_text("Open on this computer")
        await click("reload", three)
        await expect(three.locator(".queue")).to_contain_text("#2")
        await click("remove-confirm", popup)
        await click("remove-waiter", popup)
        await expect(two.locator(".blank")).to_contain_text("Session closed")
        await expect(three.locator(".queue")).to_contain_text("#1")
        await click("rotate-confirm", popup)
        await click("rotate", popup)
        new_link = await popup.locator("#invite").input_value()
        ensure(new_link != invitation, "Expected fresh chat link")
        await click("close", popup)
        stale = await page(invitation)
        await expect(stale.locator(".blank")).to_contain_text("expired")
        await stale.close()
        await three.reload()
        await expect(three.locator(".queue")).to_contain_text("#1")
        await one.route("**/api/action", lose_reply, times=1)
        async with one.expect_response(lambda response: response.url.endswith("/api/action")) as retry:
            await click("dash", one)
        ensure((await retry.value).ok, "The repeated move failed")
        ensure(drops == [200, 200] and s.room.runs == 1 and s.room.count == 3, "Duplicate move or ticket")
        await click("report-note", one)
        note = "I can finish this after a reload."
        await one.fill("#message", note)
        await one.reload()
        await click("report-note", one)
        await expect(one.locator("#message")).to_have_value(note)
        await click("report", one)
        await expect(admin.locator(".return")).to_contain_text(note, timeout=30000)
        await expect(one.locator(".submitted")).to_contain_text("Run sent")
        ensure(await one.evaluate("sessionStorage.getItem('ptm.draft')") is None, "Draft was retained")
        await click("leave", one)
        await three.wait_for_selector("#power:enabled")
        await expect(three.locator(".identity")).to_have_text("Echo")
        await click("access")
        await click("pause", popup)
        await expect(popup).to_contain_text("New arrivals paused")
        four = await page(new_link, phone=True, storage=False)
        await expect(four.locator(".blank")).to_contain_text("paused")
        await click("resume", popup)
        await expect(popup).to_contain_text("Open on this computer")
        await click("close", popup)
        await click("reload", four)
        await expect(four.locator(".queue")).to_contain_text("#1")
        await expect(four.locator("#toast")).to_contain_text("storage is blocked")
        await click("leave", three)
        await four.wait_for_selector("#power:enabled")
        await click("dash", four)
        await click("report-note", four)
        await four.fill("#message", "Still here after going offline")
        await four.context.set_offline(True)
        await expect(four.locator("#connection")).to_contain_text("Offline")
        await expect(four.locator('[data-do="report"]')).to_be_disabled()
        await expect(four.locator("main")).to_have_js_property("inert", True)
        await four.context.set_offline(False)
        await expect(four.locator("main")).to_have_js_property("inert", False, timeout=15000)
        await expect(four.locator("#message")).to_have_value("Still here after going offline")
        await click("report", four)
        await expect(four.locator(".submitted")).to_contain_text("Run sent", timeout=20000)
        ensure(s.room.count == 4 and len(s.room.reports) == 2, "Reconnect changed players or reports")
        await click("end-confirm")
        await click("end", popup)
        await expect(four.locator(".blank")).to_contain_text("Thanks for playing")
        await expect(four.locator("main")).to_have_js_property("inert", False)
        await admin.wait_for_selector('[data-do="share"]:enabled')
        ensure(not errors, f"Browser errors: {errors}")
        print(engine.label, "· admission, retries, draft, offline recovery and blocked storage verified")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hardware", action="store_true")
    parser.add_argument("--out", type=Path, default=Path(".build/access"))
    args = parser.parse_args()
    asyncio.run(check(Virtax() if args.hardware else Preview(fast=True), args.out))
