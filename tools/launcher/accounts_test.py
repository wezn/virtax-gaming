"""Chromium journeys for invite-only player accounts, fully offline.

Two browser profiles act as two friends' devices. A local OpenID test
provider, an HTTPS player server and simulated VMs stand in for a real
identity provider, ingress and GPU. Run with:

    .venv/bin/python -m tools.launcher.accounts_test
"""

import asyncio
import json
import os
import re
import secrets
import sys
import tempfile
import time
from pathlib import Path

from aiohttp import web
from playwright.async_api import async_playwright, expect

from tools.launcher import desktop_signin
from tools.launcher.accounts_fixture import Browser, pkce, stack
from tools.launcher.library_fixture import SOFTWARE, av1_card

RESULTS = []
# Optional folder for screenshots of the sign-in pages.
SHOTS = Path(os.environ["VIRTAX_SHOTS"]) if os.environ.get("VIRTAX_SHOTS") else None


def note(step, **facts):
    RESULTS.append({"step": step, **facts})
    print(json.dumps(RESULTS[-1]), flush=True)


async def profile(pw, folder):
    context = await pw.chromium.launch_persistent_context(
        str(folder), args=SOFTWARE, ignore_https_errors=True, viewport={"width": 1280, "height": 800}
    )
    page = context.pages[0] if context.pages else await context.new_page()
    return context, page


async def provider_sign_in(page, account):
    await page.locator(f"#as-{account}").click()


async def redeem(page, s, code, account, *, remember=True):
    await page.goto(s.invite_url(code))
    await expect(page.locator("#invited")).to_be_visible()
    # The invite never stays in the address bar or history.
    assert page.url == s.origin + "/invite", page.url
    if remember:
        await page.locator("#remember").check()
    await page.locator("#start").click()
    await page.wait_for_url(lambda url: url.startswith(s.issuer + "/authorize"))
    await provider_sign_in(page, account)


async def library_ready(page, s):
    await page.wait_for_url(s.origin + "/")
    await expect(page.locator(".account")).to_be_visible()
    await expect(page.locator("#notice")).to_be_hidden()


async def launch_and_end(page, game="range"):
    started = time.perf_counter()
    await page.locator("#vmTab").click()
    card = page.locator(f".game[data-id={game}] .card")
    await card.click()
    canvas = page.locator("canvas")
    try:
        await expect(canvas).to_be_focused(timeout=6000)
    except AssertionError:
        # Start VM may stop at Ready on slower machines. Play from the card.
        await card.click()
        await expect(canvas).to_be_focused(timeout=6000)
    # Wait until the player has drawn the decoded test card.
    await page.wait_for_function(
        "() => { const c = document.querySelector('canvas'); return c && c.width > 0 }", timeout=6000
    )
    playing = time.perf_counter() - started
    await page.locator("#leave").click()
    await expect(page.locator("#now small")).to_have_text("Paused in your VM")
    await page.locator("#now .end").click()
    keep = page.locator("#keepNext input")
    if await keep.count() and await keep.is_checked():
        await keep.uncheck()
    await page.locator("#confirmAction").click()
    await expect(page.locator("#now")).to_be_hidden()
    return round(playing * 1000)


async def desktop_app(pw, s, folder):
    """Connect a stand-in app through a signed-out browser and a real loopback callback."""
    answers = asyncio.Queue()

    async def callback(request):
        await answers.put(dict(request.query))
        return web.Response(text="You can close this page.")

    listener = web.Application()
    listener.router.add_get("/callback", callback)
    runner = web.AppRunner(listener, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = runner.addresses[0][1]
    desk, page = await profile(pw, folder / "alice-desk")

    async def ask(**extra):
        verifier, challenge = pkce()
        state = secrets.token_urlsafe(32)
        request = {"challenge": challenge, "state": state, "port": port, "system": "linux", **extra}
        await page.goto(s.origin + desktop_signin.page(request))
        await page.wait_for_url(s.origin + "/desktop")
        return verifier, state

    async def answer(state):
        result = await asyncio.wait_for(answers.get(), 8)
        assert result.pop("state") == state
        return result

    try:
        async with Browser(s) as app, Browser(s) as again:
            verifier, state = await ask()
            await page.locator("#start").click()
            await provider_sign_in(page, "alice")
            await expect(page.locator("#title")).to_have_text("Connect the desktop app as Alice?")
            assert page.url == s.origin + "/desktop", page.url
            assert not await page.locator("#stay").is_checked()
            stored = await page.evaluate("localStorage.length + sessionStorage.length")
            assert stored == 0, stored
            if SHOTS:
                await page.screenshot(path=SHOTS / "desktop-connect.png")
            await page.locator("#stay").check()
            await page.locator("#connect").click()
            status, grant = await app.exchange((await answer(state))["code"], verifier)
            assert status == 200 and grant["remembered"]

            # Later, staying signed in asks for a fresh sign-in and keeps the request.
            s.offset = 11 * 60
            verifier, state = await ask()
            await page.locator("#stay").check()
            await page.locator("#connect").click()
            await expect(page.locator("#status")).to_contain_text("Sign in again")
            await page.get_by_role("button", name=re.compile("Confirm it")).click()
            await provider_sign_in(page, "alice")
            await page.locator("#stay").check()
            await page.locator("#connect").click()
            assert (await again.exchange((await answer(state))["code"], verifier))[0] == 200

            _, state = await ask()
            await page.locator("#cancel").click()
            assert await answer(state) == {"error": "denied"}

            await page.goto(s.origin + "/account")
            rows = page.locator("#devices li").filter(has_text="Desktop app on Linux")
            await expect(rows).to_have_count(2)
            await rows.first.get_by_role("button").click()
            await expect(rows).to_have_count(1)
            assert (await app.get("/api/library")).status == 401
            assert (await again.get("/api/library")).status == 200
            s.offset = 0

        # A new player accepts an invite and connects the app in one trip.
        await desk.close()
        desk, page = await profile(pw, folder / "dave-desk")
        code = s.invite(("range",), name="Dave")
        async with Browser(s) as app:
            verifier, state = await ask(invite=code)
            await expect(page.locator("#invited")).to_be_visible()
            await page.locator("#start").click()
            await provider_sign_in(page, "dave")
            await expect(page.locator("#title")).to_have_text("Connect the desktop app as Dave?")
            await page.locator("#connect").click()
            status, grant = await app.exchange((await answer(state))["code"], verifier)
            assert status == 200 and grant["name"] == "Dave" and not grant["remembered"]
            # The spent invite is refused, and ordinary sign-in still works.
            await desk.clear_cookies()
            await ask(invite=code)
            await page.locator("#start").click()
            await expect(page.locator("#status")).to_contain_text("already used")
            await page.locator("#start").click()
            await provider_sign_in(page, "dave")
            await expect(page.locator("#title")).to_have_text("Connect the desktop app as Dave?")
    finally:
        await desk.close()
        await runner.cleanup()
    note("desktop app connected, confirmed, cancelled, removed and invited through the browser")


async def journeys(pw, s, folder):
    alice_dir, bob_dir, kiosk_dir = folder / "alice", folder / "bob", folder / "kiosk"
    code = s.invite(("range", "slipstream"), name="Alice")
    bob_code = s.invite(("range",), name="Bob")

    # One sign-in, then three launches across two full browser restarts.
    context, page = await profile(pw, alice_dir)
    await redeem(page, s, code, "alice")
    await library_ready(page, s)
    names = await page.locator(".game .card").all_inner_texts()
    assert not any("Host Desktop Game" in n for n in names), names
    timings = []
    for launch in range(3):
        if launch:
            await context.close()
            context, page = await profile(pw, alice_dir)
            await page.goto(s.origin + "/")
            await library_ready(page, s)
        timings.append(await launch_and_end(page))
    assert len(s.provider.issued) == 1, s.provider.issued
    note(
        "one sign-in, three launches across browser restarts",
        provider_sign_ins=1,
        launches=3,
        play_ms=timings,
    )

    # Favorites stay private to the player.
    await page.locator("nav [data-tab=library]").click()
    await page.locator(
        ".game[data-id=slipstream] .favorite, .game[data-id=slipstream] [aria-label*=avorite]"
    ).first.click()

    # The spent invite can't admit a second person. It never reaches the provider.
    bob, bob_page = await profile(pw, bob_dir)
    await bob_page.goto(s.invite_url(code))
    await bob_page.locator("#start").click()
    await expect(bob_page.locator("#problem")).to_contain_text("already used")
    assert bob_page.url == s.origin + "/invite" and len(s.provider.issued) == 1
    note("invite reuse refused in a second profile")

    # Bob's own invite gives only his granted game and no shared state.
    await redeem(bob_page, s, bob_code, "bob", remember=False)
    await library_ready(bob_page, s)
    await bob_page.locator("nav [data-tab=library]").click()
    ids = await bob_page.locator(".game[data-id]").evaluate_all("cards => cards.map(c => c.dataset.id)")
    assert set(ids) == {"range"}, ids
    favorites = (await (await bob.request.get(s.origin + "/api/library")).json())["favorites"]
    assert favorites == [], favorites
    note("cross-player isolation in the library", bob_games=sorted(set(ids)), bob_favorites=favorites)

    # A temporary sign-in ends with the browser.
    await bob.close()
    bob, bob_page = await profile(pw, bob_dir)
    await bob_page.goto(s.origin + "/")
    await bob_page.wait_for_url(s.origin + "/signin")
    note("temporary session ended after browser restart")
    await bob.close()

    # A lost device is removed from the account page after a fresh sign-in.
    tv, tv_page = await profile(pw, folder / "alice-tv")
    await tv_page.goto(s.origin + "/signin")
    await tv_page.locator("#remember").check()
    await tv_page.locator("#start").click()
    await provider_sign_in(tv_page, "alice")
    await library_ready(tv_page, s)
    await page.goto(s.origin + "/account")
    rows = page.locator("#devices li")
    await expect(rows).to_have_count(2)
    s.offset = 11 * 60
    other = rows.filter(has_not_text="this device")
    await other.get_by_role("button").click()
    await expect(page.locator("#status")).to_contain_text("Sign in again")
    await page.get_by_role("button", name=re.compile("Confirm it")).click()
    await provider_sign_in(page, "alice")
    await page.wait_for_url(s.origin + "/account")
    await expect(page.locator("#status")).to_contain_text("Confirmed")
    await rows.filter(has_not_text="this device").get_by_role("button").click()
    await expect(rows).to_have_count(1)
    await tv_page.reload()
    await tv_page.wait_for_url(lambda url: url.startswith(s.origin + "/signin"))
    s.offset = 0
    note("lost device removed after reauthentication", provider_sign_ins=len(s.provider.issued))
    await tv.close()

    await desktop_app(pw, s, folder)

    # Revocation during play closes the stream and sends the player to sign in.
    await page.goto(s.origin + "/")
    await library_ready(page, s)
    await page.locator("#vmTab").click()
    await page.locator(".game[data-id=range] .card").click()
    await expect(page.locator("canvas")).to_be_focused(timeout=8000)
    player = json.loads(await (await context.request.get(s.origin + "/account/session")).text())["player"]
    revoked_at = time.perf_counter()
    s.accounts.revoke_user(player)
    await page.wait_for_url(lambda url: url.startswith(s.origin + "/signin"), timeout=8000)
    closed_ms = round((time.perf_counter() - revoked_at) * 1000)
    await expect(page.locator("#problem")).to_contain_text("signed out")
    async with asyncio.timeout(10):
        while list(s.vms.glob("*/state.json")):  # noqa: ASYNC110
            await asyncio.sleep(0.05)
    note("revocation during play", stream_closed_ms=closed_ms, vms_left=0)
    await context.close()

    # Without an invite, an unknown account gets a clear refusal.
    kiosk, kiosk_page = await profile(pw, kiosk_dir)
    await kiosk_page.goto(s.origin + "/signin")
    await kiosk_page.locator("#start").click()
    await provider_sign_in(kiosk_page, "carol")
    await expect(kiosk_page.locator("#problem")).to_contain_text("been invited")
    note("uninvited account refused")
    await kiosk.close()


async def main():
    with tempfile.TemporaryDirectory() as folder:
        async with stack(av1_card()) as s, async_playwright() as pw:
            await journeys(pw, s, Path(folder))
    print(json.dumps({"passed": len(RESULTS)}))


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
