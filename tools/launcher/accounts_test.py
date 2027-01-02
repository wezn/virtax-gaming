"""Chromium journeys for invite-only player accounts, fully offline.

Two browser profiles act as two friends' devices. A local OpenID test
provider, an HTTPS player server and simulated VMs stand in for a real
identity provider, ingress and GPU. Run with:

    .venv/bin/python -m tools.launcher.accounts_test
"""

import asyncio
import json
import re
import sys
import tempfile
import time
from pathlib import Path

from playwright.async_api import async_playwright, expect

from tools.launcher.accounts import ROTATE_AFTER, ROTATION_GRACE
from tools.launcher.accounts_fixture import Browser, frame, stack
from tools.launcher.library_fixture import SOFTWARE, av1_card

RESULTS = []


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
    session = await (await bob.request.get(s.origin + "/account/session")).json()
    reply = await bob.request.get(s.origin + "/api/library", headers={"X-Virtax-CSRF": session["csrf"]})
    favorites = (await reply.json())["favorites"]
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

    # A provider can know the previous user even after a temporary
    # browser session has ended. Never open that player's library here.
    invitation = s.invite(["range"], name="Carol")
    await redeem(kiosk_page, s, invitation, "bob", remember=False)
    await expect(kiosk_page.locator("#problem")).to_contain_text("already registered")
    assert (await kiosk.request.get(s.origin + "/account/session")).status == 401
    s.provider.authentication_age = 86400
    await redeem(kiosk_page, s, invitation, "carol", remember=False)
    await expect(kiosk_page.locator("#problem")).to_contain_text("could not be verified")
    assert (await kiosk.request.get(s.origin + "/account/session")).status == 401
    s.provider.authentication_age = 0
    await redeem(kiosk_page, s, invitation, "carol", remember=False)
    await library_ready(kiosk_page, s)
    await expect(kiosk_page.locator(".account")).to_have_attribute(
        "aria-label", "Account and devices for Carol"
    )
    note("existing account and cached provider login refused, same invite accepted by its new player")
    errors = []
    for fragment in ("", "#partial%"):
        incomplete = await kiosk.new_page()
        incomplete.on("pageerror", lambda error: errors.append(type(error).__name__))
        await incomplete.goto(s.origin + "/invite" + fragment)
        await expect(incomplete.locator("#problem")).to_contain_text("whole invite link")
        await incomplete.wait_for_function("() => !!document.querySelector('#start')?.onclick")
        assert not errors and incomplete.url == s.origin + "/invite"
        await expect(incomplete.locator(".account")).to_have_count(0)
        await incomplete.close()
    await kiosk_page.reload()
    await library_ready(kiosk_page, s)
    note("incomplete links cleared without opening the current player's library")
    await kiosk.close()


async def trusted_return(pw, folder):
    """The first request of a new day can be an old bookmark."""
    async with stack() as s:
        context, page = await profile(pw, folder)
        try:
            await redeem(page, s, s.invite(name="Alice"), "alice")
            await library_ready(page, s)
        finally:
            await context.close()
        s.offset += ROTATE_AFTER + 1
        context, page = await profile(pw, folder)
        try:
            missing = await page.goto(s.origin + "/old-bookmark")
            assert missing.status == 404
        finally:
            await context.close()
        await s.stop()
        s.offset += ROTATION_GRACE + 1
        await s.start()
        context, page = await profile(pw, folder)
        try:
            await page.goto(s.origin + "/")
            await library_ready(page, s)
            s.offset += ROTATION_GRACE + 1
            await page.reload()
            await expect(page.locator(".account")).to_have_attribute(
                "aria-label", "Account and devices for Alice"
            )
            assert len(s.provider.issued) == 1
            note("trusted return after an old bookmark and service restart", provider_sign_ins=1)
        finally:
            await context.close()


async def interrupted_access(pw, folder):
    """Keep the original session boundary when a reply goes missing."""
    async with stack(b"test", native_pairing=True) as s, Browser(s) as bob, Browser(s) as sibling:
        await bob.sign_in("bob", invite=s.invite(["range"], name="Bob"))
        _, state, peer = await bob.launch("range")
        context, page = await profile(pw, folder)
        errors = []
        context.on("weberror", lambda error: errors.append(type(error.error).__name__))
        try:
            assert await frame(peer)
            await redeem(page, s, s.invite(["range"], name="Alice"), "alice")
            await library_ready(page, s)
            await page.route("**/account/session", lambda route: route.abort(), times=1)
            await page.goto(s.origin + "/signin?account=1")
            await expect(page.locator("#problem")).to_contain_text("check your sign-in")
            await page.get_by_role("button", name="Try again").click()
            await expect(page.locator("#name")).to_have_text("Alice")
            assert len(s.provider.issued) == 2
            note("trusted browser retried a lost session check without visiting the provider")

            await sibling.sign_in("alice")

            async def lose_both(route):
                await page.route("**/account/session", lambda check: check.abort(), times=1)
                await route.abort()

            # Neither the write nor its confirmation reached the service.
            # Rechecking must not sign the active browser out by itself.
            await page.route("**/account/signout", lose_both, times=1)
            await page.locator("#signout").click()
            await expect(page.locator("#checkSignout")).to_be_visible()
            await expect(page.locator("#name")).to_be_hidden()
            await expect(page.locator("#devices")).to_be_hidden()
            await page.locator("#checkAgain").click()
            await expect(page.locator("#status")).to_contain_text("Could not confirm sign-out")
            await expect(page.locator("#name")).to_have_text("Alice")
            assert (await context.request.get(s.origin + "/account/session")).status == 200

            async def lose_confirmation(route):
                assert (await route.fetch()).ok
                if everywhere:
                    await page.route("**/account/session", lambda check: check.abort(), times=1)
                await route.abort()

            for everywhere in (False, True):
                if everywhere:
                    await page.goto(s.origin + "/signin?account=1")
                    await page.locator("#start").click()
                    await provider_sign_in(page, "alice")
                    await expect(page.locator("#name")).to_have_text("Alice")
                other = await context.new_page()
                await other.goto(s.origin + "/account")
                await expect(other.locator("#devices li")).to_have_count(2)
                await page.bring_to_front()
                path = "signout-everywhere" if everywhere else "signout"
                await page.route("**/account/" + path, lose_confirmation, times=1)
                await page.locator("#everywhere" if everywhere else "#signout").click()
                if everywhere:
                    await expect(page.locator("#checkSignout")).to_be_visible()
                    await expect(page.locator("#account")).to_be_hidden()
                    await page.locator("#checkAgain").click()
                message = "other devices" if everywhere else "signed out"
                await expect(page.locator("#problem")).to_contain_text(message)
                await expect(other.locator("#problem")).to_contain_text("signed out")
                for old in (page, other):
                    await expect(old.locator("#devices, #name")).to_have_count(0)
                await other.close()
                assert (await context.request.get(s.origin + "/account/session")).status == 401
                assert (await sibling.library())[0] == (401 if everywhere else 200)
                assert await frame(peer)
                assert (await bob.library())[1]["session"]["sid"] == state["session"]["sid"]
            assert not errors
            note("lost sign-out confirmations cleared old tabs and left Bob playing")
        finally:
            await context.close()
            await peer.close()


async def delayed_signout(pw, folder):
    """A late success body must never send an old tab into a new player's library."""
    async with stack() as s:
        context, page = await profile(pw, folder)
        try:
            await page.add_init_script("delete window.BroadcastChannel")
            await redeem(page, s, s.invite(["range"], name="Alice"), "alice")
            await library_ready(page, s)
            await page.goto(s.origin + "/account")
            await expect(page.locator("#devices li")).to_have_count(1)
            waiting = asyncio.get_running_loop().create_future()
            writes = []
            page.on("request", lambda r: writes.append(r.method) if r.method == "POST" else None)

            async def delayed(route):
                response = await route.fetch()
                assert response.ok
                waiting.set_result((route, await response.body()))

            await page.route("**/account/signout", delayed, times=1)
            await page.locator("#signout").click()
            route, body = await asyncio.wait_for(waiting, 5)
            await expect(page.locator("#account")).to_be_hidden(timeout=1000)
            await expect(page.locator("#checkAgain")).to_be_hidden()
            await page.evaluate("document.querySelector('#everywhere').click()")
            # The browser processed the cookie header. Delay just the body.
            bob = await context.new_page()
            await redeem(bob, s, s.invite(["slipstream"], name="Bob"), "bob")
            await library_ready(bob, s)
            await route.fulfill(status=200, content_type="application/json", body=body)
            await expect(page.locator("#problem")).to_contain_text("signed out")
            await expect(page.locator(".account, #devices")).to_have_count(0)
            await bob.reload()
            await library_ready(bob, s)
            await expect(bob.locator(".account")).to_have_attribute(
                "aria-label", "Account and devices for Bob"
            )
            assert len(writes) == 1
            note("delayed sign-out stayed out of the next account")
        finally:
            await context.close()


async def shared_profile(pw, folder):
    """Deliberately switch users without closing the old library and devices tabs."""
    async with stack(av1_card(), native_pairing=True) as s:
        context, library = await profile(pw, folder)
        errors = []
        context.on("weberror", lambda error: errors.append(type(error.error).__name__))
        try:
            await redeem(library, s, s.invite(["range"], name="Alice"), "alice", remember=False)
            await library_ready(library, s)
            account = await context.new_page()
            await account.goto(s.origin + "/account")
            await expect(account.locator("#name")).to_have_text("Alice")
            await expect(account.locator("#devices li")).to_have_count(1)
            await account.locator("#pairCode").fill("TEST-CODE")
            # One tab without notifications must also recheck on return.
            quiet = await context.new_page()
            await quiet.add_init_script("delete window.BroadcastChannel")
            await quiet.goto(s.origin + "/account")
            await expect(quiet.locator("#devices li")).to_have_count(1)
            # The HTML arrived under Alice's cookie. Even a script that
            # starts after the switch must not bind this page to Bob.
            loading = await context.new_page()
            waiting = asyncio.get_running_loop().create_future()

            async def hold_script(route):
                waiting.set_result(route)

            await loading.route("**/account.js", hold_script, times=1)
            await loading.goto(s.origin + "/account", wait_until="commit")
            script = await asyncio.wait_for(waiting, 5)
            await library.bring_to_front()
            await library.locator("#vmTab").click()
            await library.locator(".game[data-id=range] .card").click()
            await expect(library.locator("canvas")).to_be_focused(timeout=8000)

            bob = await context.new_page()
            invite = s.invite(["slipstream"], name="Bob")
            # A failed switch must leave Alice playing and Bob's link usable.
            with s.accounts.connect() as db:
                db.execute(
                    "CREATE TRIGGER fail_setup BEFORE INSERT ON sessions BEGIN "
                    "SELECT RAISE(ABORT, 'storage unavailable'); END"
                )
            await redeem(bob, s, invite, "bob", remember=False)
            await expect(bob.locator("#problem")).to_contain_text("reopen the original invite")
            assert bob.url == s.origin + "/signin"
            assert s.accounts.check_invite(invite)
            await expect(account.locator("#name")).to_have_text("Alice")
            await expect(library.locator("canvas")).to_be_visible()
            with s.accounts.connect() as db:
                db.execute("DROP TRIGGER fail_setup")
            await redeem(bob, s, invite, "bob", remember=False)
            await library_ready(bob, s)
            note("interrupted account switch preserved the prior session and invitation")
            await expect(bob.locator(".account")).to_have_attribute(
                "aria-label", "Account and devices for Bob"
            )
            await expect(account.locator("#problem")).to_contain_text("signed out")
            await expect(library.locator("#problem")).to_contain_text("signed out")
            await script.continue_()
            await expect(loading.locator("#problem")).to_contain_text("signed out", timeout=3000)
            await quiet.evaluate("window.dispatchEvent(new Event('focus'))")
            await expect(quiet.locator("#problem")).to_contain_text("signed out")
            for old in (library, account, quiet, loading):
                await expect(old.locator("#devices, #pairCode, .account, canvas")).to_have_count(0)
            await bob.reload()
            await library_ready(bob, s)
            await bob.locator("#vmTab").click()
            await expect(bob.locator(".game[data-id=range]")).to_have_count(0)
            await expect(bob.locator(".game[data-id=slipstream]")).to_be_visible()
            note("old tabs cleared on account change", provider_sign_ins=len(s.provider.issued))

            devices = await context.new_page()
            await devices.goto(s.origin + "/account")
            await expect(devices.locator("#name")).to_have_text("Bob")
            await expect(devices.locator("#devices li")).to_have_count(1)
            await devices.route("**/account/signout", lambda route: route.abort(), times=1)
            await devices.locator("#signout").click()
            await expect(devices.locator("#status")).to_contain_text("Could not confirm sign-out")
            await expect(bob.locator(".account")).to_be_visible()
            await devices.locator("#devices button").click()
            await devices.wait_for_url(s.origin + "/signin")
            await expect(bob.locator("#problem")).to_contain_text("signed out")
            assert (await context.request.get(s.origin + "/account/session")).status == 401
            assert not errors
            note("interrupted sign-out reported and retried", old_tabs_cleared=True)
        finally:
            await context.close()


async def changed_games(pw, folder):
    """Follow operator changes on an open page without a new sign-in."""
    async with stack(av1_card()) as s:
        context, page = await profile(pw, folder)
        errors = []
        page.on(
            "request", lambda r: errors.append("host layouts") if r.url.endswith("/api/keyboards") else None
        )
        context.on("weberror", lambda error: errors.append(type(error.error).__name__))
        try:
            await redeem(page, s, s.invite(["slipstream"], name="Alice"), "alice")
            await library_ready(page, s)
            player = s.accounts.users()[0]["id"]
            await page.locator("nav [data-tab=library]").click()
            cards = page.locator("#games .game")
            await expect(cards).to_have_attribute("data-id", "slipstream")
            await expect(page.locator("#setupHelp")).to_be_hidden()
            # A host's saved AV1 mode cannot change an invited player's
            # fixed VM rates. Saving VM defaults must also leave it intact.
            await page.evaluate("""() => {
                localStorage.setItem('virtax-height', '1440')
                localStorage.setItem('virtax-fastDesktop', '1440/120/ultra')
            }""")
            await page.locator("#settings").click()
            await expect(page.locator("#layoutSetting")).to_be_hidden()
            await expect(page.locator("#quality [name=height]")).to_be_disabled()
            await expect(page.locator('#quality [name=fps] option[value="120"]')).to_have_count(0)
            await expect(page.locator("#applyHint")).not_to_contain_text("desktop")
            await page.locator("#quality .accent").click()
            assert await page.evaluate("localStorage.getItem('virtax-fastDesktop')") == "1440/120/ultra"
            await page.evaluate("""() => {
                localStorage.removeItem('virtax-height')
                localStorage.removeItem('virtax-fastDesktop')
            }""")
            await page.locator("#vmTab").click()

            # The favorite commits, but its old library reply arrives only
            # after the host has withdrawn that game.
            waiting = asyncio.get_running_loop().create_future()

            async def hold_favorite(route):
                waiting.set_result((route, await route.fetch()))

            await page.route("**/api/shelf", hold_favorite, times=1)
            favorite = await page.locator("#games .favorite").element_handle()
            await favorite.click()
            route, response = await asyncio.wait_for(waiting, 5)
            assert response.ok
            await page.locator("#games .game-settings").click()
            await expect(page.locator("#quality")).to_be_visible()

            async def change(games):
                assert s.accounts.grant(player, games)
                # Bring the tab back to trigger the normal status check.
                await page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")

            await change(["range"])
            await expect(cards).to_have_attribute("data-id", "range", timeout=8000)
            await expect(page.locator("#quality")).to_be_hidden()
            await route.fulfill(response=response)
            await page.wait_for_function("button => !button.disabled", arg=favorite, timeout=5000)
            assert await cards.get_attribute("data-id") == "range"
            await expect(page.locator("#games .favorite")).to_have_attribute("aria-pressed", "false")
            await change(["range", "slipstream"])
            await expect(cards).to_have_count(2, timeout=8000)
            saved = page.locator("#games [data-id=slipstream] .favorite")
            await expect(saved).to_have_attribute("aria-pressed", "true")

            # An old grant can outlive a game in the host catalog.
            await change(["retired"])
            await expect(page.locator("#welcome")).to_be_visible(timeout=8000)
            await expect(cards).to_have_count(0)
            await expect(page.locator("#setupHost")).to_be_hidden()
            await expect(page.locator("#setupVM")).to_be_hidden()
            await expect(page.locator("#welcome")).to_contain_text("host")
            await page.locator("#refresh").click()
            await expect(page.locator("#toast")).to_contain_text("shared")
            await change(["range"])
            await expect(page.locator("#welcome")).to_be_hidden(timeout=8000)
            await page.locator("nav [data-tab=library]").click()
            await expect(cards).to_have_attribute("data-id", "range")
            await page.locator("#games .card").click()
            await expect(page.locator("canvas")).to_be_focused(timeout=8000)
            # Rebuilding the library closes the viewer. A retained game
            # must still resume in the original VM, without a new sign-in.
            vm = s.standby(player, "range")
            original = vm.state()["session"]["sid"]
            await change(["range", "slipstream"])
            await expect(page.locator("#player")).to_be_hidden(timeout=8000)
            await expect(cards).to_have_count(2, timeout=8000)
            await expect(page.locator("#now small")).to_have_text("Paused in your VM")
            await page.locator("#resume").click()
            await expect(page.locator("canvas")).to_be_focused(timeout=8000)
            assert vm.state()["session"]["sid"] == original
            await change(["slipstream"])
            await expect(page.locator("#player")).to_be_hidden(timeout=8000)
            await expect(cards).to_have_attribute("data-id", "slipstream")
            await expect(page.locator("#now")).to_be_hidden()
            note("grant changes refreshed the open library through a late favorite and live withdrawal")

            # A missing host prerequisite should explain how to retry.
            async def missing_build(route):
                reply = await route.fetch()
                await route.fulfill(
                    response=reply, json={**await reply.json(), "setup": {"slipstream": "flight"}}
                )

            await page.route("**/api/library", missing_build, times=1)
            await page.reload()
            await library_ready(page, s)
            card = page.locator("#games .card")
            await expect(card).to_have_accessible_name(re.compile("View details.*Slipstream"))
            await card.click()
            await expect(page.locator("#setupDetail")).to_contain_text("host")
            for element in ("hostSteps", "vmSteps", "setupSample", "setupOther"):
                await expect(page.locator("#" + element)).to_be_hidden()
            await page.locator("#setupCheck").click()
            await expect(card).to_have_accessible_name(re.compile("Start VM.*Slipstream"))
            assert not errors and len(s.provider.issued) == 1
            note("players can retry a missing game without owner setup or keyboard requests")
        finally:
            await context.close()


async def main():
    with tempfile.TemporaryDirectory() as folder:
        async with stack(av1_card()) as s, async_playwright() as pw:
            await journeys(pw, s, Path(folder))
            await shared_profile(pw, Path(folder) / "shared")
            await trusted_return(pw, Path(folder) / "returning")
            await interrupted_access(pw, Path(folder) / "interrupted")
            await delayed_signout(pw, Path(folder) / "late")
            await changed_games(pw, Path(folder) / "games")
    print(json.dumps({"passed": len(RESULTS)}))


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
