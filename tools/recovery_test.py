"""Exercise the studio's seat recovery with a deliberate interruption in this test process only."""

import argparse
import asyncio
from unittest.mock import patch

from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect

from serve.http import Gateway
from serve.preview import Preview
from serve.room import Studio
from serve.virtax import Virtax
from tools.prove import ensure


async def check_widths(page):
    await page.evaluate("document.fonts.ready")
    for width in (320, 360, 390, 520, 768, 924, 1024, 1280, 1440):
        await page.set_viewport_size({"width": width, "height": 820})
        fits = await page.evaluate("""() => {
          if (document.documentElement.scrollWidth > innerWidth) return false
          return [...document.querySelectorAll('button:enabled,dialog[open],input')].every(node => {
            if (!node.offsetHeight) return true
            const box = node.getBoundingClientRect()
            return box.left >= -1 && box.right <= innerWidth + 1 &&
              (node.tagName !== 'BUTTON' || node.scrollWidth <= node.clientWidth + 2)
          })
        }""")
        ensure(fits, f"Content clipped at {width}px")
    await page.set_viewport_size({"width": 1280, "height": 880})


async def exercise(engine):
    async with engine, async_playwright() as pw:
        studio = Studio(engine)
        await studio.boot()
        gateway = Gateway(studio, origins=set())
        async with TestServer(gateway.app, host="127.0.0.1") as site:
            origin = str(site.make_url("/")).rstrip("/")
            gateway.origins.add(origin)
            browser = await pw.chromium.launch()
            try:
                admin = await browser.new_page()
                admin.set_default_timeout(90000)
                await admin.goto(origin + "/studio#" + studio.secret)
                await admin.wait_for_selector("#power:enabled")
                await studio.ops.probe()
                await admin.locator('[data-do="health"]').first.click()
                await expect(admin.locator(".healthPanel")).to_contain_text("Ready to play")
                await check_widths(admin)
                await admin.locator('[data-do="close"]').first.click()
                await check_widths(admin)
                await admin.keyboard.press("s")
                await admin.wait_for_selector("#invite")
                await check_widths(admin)
                invite = await admin.locator("#invite").input_value()
                await admin.locator('[data-do="close"]').first.click()
                room = studio.room
                first, other, _ = [room.admit(room.invite, None) for _ in range(3)]
                queued = await browser.new_page(viewport={"width": 390, "height": 844})
                await queued.goto(invite)
                await expect(queued.locator(".queue")).to_contain_text("#1")
                await studio.command(first.ticket, {"op": "dash", "power": 85})
                await studio.command(first.ticket, {"op": "report"})
                await admin.wait_for_selector('[data-do="take"]:enabled')
                await check_widths(admin)

                # Fail the adapter once. Never change or interrupt the actual worker service.
                with patch.object(engine, "restore", side_effect=ConnectionError("Test interruption")):
                    try:
                        await room.release(first)
                    except ConnectionError as exc:
                        ensure(str(exc) == "Test interruption", "Unexpected failure")
                    else:
                        raise RuntimeError("Restore failure did not propagate")
                repair = admin.get_by_role("button", name="Restore seat 1", exact=True)
                await expect(repair).to_be_enabled()
                await expect(queued.locator(".queue")).to_contain_text("#1")
                await check_widths(admin)
                await studio.command(other.ticket, {"op": "dash", "power": 55})
                await repair.click()
                await queued.wait_for_selector("#power:enabled", timeout=90000)
                await expect(queued.locator(".identity")).to_have_text("Sol")
                await check_widths(queued)
                ensure(room.seats[0].game.frame.sha == room.point.first.sha, "Promotion changed state")
                ensure(room.seats[1].game.state["outcome"] == "blocked", "Other player's game changed")
                ensure(room.reports[first.reported].point.state["outcome"] == "escaped", "Return lost")
                await queued.locator('[data-do="dash"]').click()
                await queued.wait_for_selector('[data-do="retry"]:enabled')
                await check_widths(queued)
                await queued.locator('[data-do="report-note"]').click()
                await queued.wait_for_selector("dialog[open]")
                await queued.fill("#message", "My note survived the wait.")
                await check_widths(queued)
                with patch("serve.room.MAX_REPORTS", 1):
                    studio.notify()
                    send = queued.locator('[data-do="report"]')
                    await expect(send).to_be_disabled()
                    await expect(queued.locator("#inboxMessage")).to_be_visible()
                    await admin.locator('[data-do="dismiss-confirm"]').click()
                    await check_widths(admin)
                    await admin.get_by_role("button", name="Cancel", exact=True).click()
                    await expect(send).to_be_disabled()
                    await admin.locator('[data-do="dismiss-confirm"]').click()
                    await admin.locator('[data-do="dismiss"]').click()
                    await expect(send).to_be_enabled(timeout=30000)
                    await expect(queued.locator("#message")).to_have_value("My note survived the wait.")
                    await send.click()
                    await expect(admin.locator(".return")).to_contain_text(
                        "My note survived", timeout=30000
                    )
                    ensure(first.reported not in room.reports, "Original report still present")
                await studio.command(studio.secret, {"op": "end"})
                await expect(queued.locator(".blank")).to_contain_text("Thanks for playing")
                await studio.share("Check automatic repair")
                room = studio.room
                player = room.admit(room.invite, None)
                empty = room.seats[1]
                held = room.seats[0]
                old = held.game
                await engine.remove(old.name)
                await engine.remove(empty.game.name)
                await studio.ops.probe()
                await room.repair()
                ensure(old.broken and held.game is old, "Occupied game was replaced")
                ensure(empty.op == "offline", "Missing game remained available")
                empty.retry_at = 1
                await room.repair()
                ensure(empty.available and empty.game.frame == room.point.first, "Unable to repair a copy")
                await studio.command(player.ticket, {"op": "retry"})
                ensure(held.game.frame == room.point.first, "Turn lost after recovery")
                await studio.end()
                print(
                    engine.label, "· manual and automatic repair, queue promotion and report draft verified"
                )
            finally:
                await browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hardware", action="store_true")
    args = parser.parse_args()
    asyncio.run(exercise(Virtax() if args.hardware else Preview(fast=True)))
