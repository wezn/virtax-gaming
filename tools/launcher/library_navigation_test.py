"""Library, recovery and toolbar navigation without injecting player controls."""

import asyncio

from playwright.async_api import expect

from tools.launcher.library import write
from tools.launcher.library_fixture import press, studio
from tools.launcher.library_measure import cover_contrast, tab_to, visit


async def neutral(page):
    await page.evaluate("new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")


async def keyboard_only(browser, frame):
    async with studio("large", frame) as (host, url), visit(browser, url) as page:
        keyboard = page.keyboard
        await keyboard.press("/")
        await keyboard.type("star map")
        await keyboard.press("ArrowDown")
        await expect(page.locator(".game[data-id=star-0] .card")).to_be_focused()
        await keyboard.press("ArrowRight")
        await keyboard.press("ArrowDown")
        await expect(page.locator(".game[data-id=star-5] .card")).to_be_focused()
        await keyboard.press("End")
        await expect(page.locator(".game[data-id=star-47] .card")).to_be_focused()
        await keyboard.press("ArrowDown")
        await expect(page.locator("#more")).to_be_focused()
        await keyboard.press("Enter")
        await expect(page.locator(".game[data-id=star-48] .card")).to_be_focused()
        await keyboard.press("Enter")
        canvas = page.locator("canvas")
        await expect(canvas).to_be_focused()
        await expect(canvas).to_have_accessible_description(
            await page.locator("#toolbarKeys").text_content()
        )
        await keyboard.press("Control+Shift+l")
        await expect(page.get_by_role("button", name="Return to library")).to_be_focused()
        await tab_to(page, "#full")
        await keyboard.press("Enter")
        await expect(page.locator("#player:fullscreen")).to_be_visible()
        await expect(canvas).to_be_focused()
        await keyboard.press("Control+Shift+l")
        await expect(page.locator("#leave")).to_be_focused()
        await keyboard.press("Control+Shift+l")
        await expect(canvas).to_be_focused()
        await keyboard.press("Control+Shift+l")
        await keyboard.press("Enter")
        await expect(page.locator("#resume")).to_be_focused()
        assert not await page.evaluate("!!document.fullscreenElement")
        assert host.desktop and len(host.streams) == 1
        await keyboard.press("Enter")
        await expect(canvas).to_be_focused()
        await keyboard.press("Control+Shift+l")
        await keyboard.press("Enter")
        await expect(page.locator("#resume")).to_be_focused()
        assert len(host.streams) == 2


async def slow_return(browser, frame, case, action):
    # Hold the reply after the host acts. Focus should have a home even if
    # the next library is too large to arrive in one network round trip.
    async with studio(case, frame) as (host, url), visit(browser, url) as page:
        if case == "large":
            await page.keyboard.press("/")
            await page.keyboard.type("orbit")
        await page.keyboard.press("Enter")
        await expect(page.locator("canvas")).to_be_focused()
        ending = action == "end"
        if ending and case == "paused":
            await page.locator("#leave").click()
            await expect(page.locator("#resume")).to_be_focused()
            await page.locator("#now .end").click()
        elif ending:
            await page.locator("#player .end").click()
        path = "**/api/stop" if ending else "**/api/library"
        pending, release = asyncio.Event(), asyncio.Event()

        async def hold(route):
            response = await route.fetch()
            pending.set()
            await release.wait()
            await route.fulfill(response=response)

        await page.route(path, hold, times=1)
        async with page.expect_response(path):
            try:
                await page.locator("#confirmAction" if ending else "#leave").click()
                await asyncio.wait_for(pending.wait(), timeout=3)
                banner = page.locator("#now")
                await expect(banner).to_be_focused()
                await expect(banner).to_have_accessible_description(
                    "Ending session…" if ending else "Checking session…"
                )
                assert await page.locator("#resume").evaluate("e => !!e.closest('[inert]')")
                if action == "search":
                    await page.keyboard.press("/")
                    await page.keyboard.type("star")
            finally:
                release.set()
        await expect(page.locator("#now .sessionActions")).to_have_js_property("inert", False)
        if ending:
            await expect(banner).to_be_hidden()
            await expect(page.locator(".card:focus")).to_have_count(1)
        elif action == "search":
            await expect(page.locator("#query")).to_be_focused()
            await expect(page.locator("#query")).to_have_value("star")
        else:
            await expect(page.locator("#resume")).to_be_focused()
        assert len(host.streams) == 1


async def session_focus(browser, frame):
    """Switching screens must not leave focus on the page or on a different game's End."""
    async with studio("paused", frame) as (host, url), visit(browser, url) as page:
        first, second = host.machines["range"], host.machines["slipstream"]
        resume = page.locator("#resume")
        paused = page.locator("#otherPaused button")
        home = page.locator("nav [data-tab=home]")

        async def poll():
            await page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")

        await expect(resume).to_be_focused()
        await first.end(first.session["sid"])
        await poll()
        await expect(home).to_be_focused()
        await expect(page.locator("#toast")).to_contain_text("session ended")
        await tab_to(page, "#play")
        first.pause()
        await poll()
        await expect(resume).to_be_focused()
        await page.keyboard.press("Tab")
        await expect(page.locator("#now .end")).to_be_focused()
        async with visit(browser, url) as remote:
            await remote.keyboard.press("Enter")
            await expect(remote.locator("canvas")).to_be_focused()
            await poll()
            await expect(resume).to_have_text("Move here")
            await expect(resume).to_be_focused()
            await remote.locator("#leave").click()
            await expect(remote.locator("#resume")).to_be_focused()
        # The game under this button moves between the main banner and
        # the list of other sessions as another VM is paused and closed.
        second.pause()
        await poll()
        await expect(paused).to_have_text(first.spec.name)
        await expect(paused).to_be_focused()
        await second.end(second.session["sid"])
        await poll()
        await expect(paused).to_be_hidden()
        await expect(resume).to_be_focused()
        await page.keyboard.press("/")
        await page.keyboard.type("chess")
        await first.end(first.session["sid"])
        await poll()
        await expect(page.locator("#now")).to_be_hidden()
        await expect(page.locator("#query")).to_be_focused()
        await expect(page.locator("#query")).to_have_value("chess")
        await page.keyboard.press("Escape")
        await expect(home).to_be_focused()
        first.pause()
        await poll()
        await expect(resume).to_be_visible()
        await tab_to(page, "#now .end")
        # Escape must not leave the cursor on the new game's End button.
        await page.keyboard.press("/")
        await page.keyboard.type("chess")
        second.pause()
        await poll()
        await expect(paused).to_be_visible()
        await page.keyboard.press("Escape")
        await expect(paused).to_be_focused()
        await second.end(second.session["sid"])
        await poll()
        await expect(resume).to_be_focused()
        await page.keyboard.press("Tab")
        await page.keyboard.press("Enter")
        cancel = page.locator("#confirm .close")
        await expect(cancel).to_be_focused()
        await first.end(first.session["sid"])
        await poll()
        await expect(page.locator("#now")).to_be_hidden()
        await expect(cancel).to_be_focused()
        await page.keyboard.press("Escape")
        await expect(home).to_be_focused()
        assert len(host.streams) == 1

    async with studio("paused", frame) as (host, url), visit(browser, url, vm=True) as page:
        # A status change can rebuild every card underneath a modal.
        card = page.locator(".game[data-id=range]")
        for selector in (".game-settings", ".standby"):
            button = card.locator(selector)
            await button.click()
            await expect(page.locator("dialog[open]")).to_be_visible()
            other = host.machines["slipstream"]
            if other.session:
                await other.end(other.session["sid"])
            else:
                other.pause()
            await page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
            await expect(page.locator("#otherPaused button")).to_have_count(int(bool(other.session)))
            await page.keyboard.press("Escape")
            await expect(button).to_be_focused()
        assert not host.streams


async def shelf_focus(browser, frame):
    async with studio("large", frame) as (host, url), visit(browser, url) as page:
        keyboard = page.keyboard
        await tab_to(page, "nav [data-tab=library]")
        async with page.expect_response("**/api/library"):
            await keyboard.press("Enter")
        await expect(page.locator(".game")).to_have_count(48)
        await tab_to(page, ".game[data-id=orbit] .card")
        await keyboard.press("End")
        await keyboard.press("ArrowDown")
        await keyboard.press("Enter")
        await keyboard.press("ArrowRight")
        for part in ("card", "favorite"):
            source = page.locator(".game[data-id=star-45] ." + part)
            await expect(source).to_be_focused()
            await keyboard.press("/")
            await keyboard.type("no match")
            await expect(page.locator("#empty")).to_be_visible()
            await keyboard.press("Escape")
            await expect(page.locator(".game")).to_have_count(96)
            await expect(source).to_be_focused()
            await expect(source).to_be_in_viewport()
            await keyboard.press("Tab")
        assert not host.streams

    async with studio("discovery", frame) as (host, url):
        write(
            host.library.state,
            {"shortcuts": {"9991": "Test A", "9992": "Test B"}, "favorites": [], "recent": []},
        )
        async with visit(browser, url) as page:
            await page.keyboard.press("/")
            await page.keyboard.type("test")
            await page.keyboard.press("ArrowDown")
            for name in ("Test A", "Test B"):
                await expect(page.locator(".card").first).to_be_focused()
                await page.keyboard.press("Tab")
                await page.keyboard.press("Tab")
                await expect(page.locator(".remove").first).to_have_accessible_name(
                    "Remove shortcut for " + name
                )
                await page.keyboard.press("Enter")
                await expect(page.locator("#confirm .close")).to_be_focused()
                await page.keyboard.press("Tab")
                await page.keyboard.press("Enter")
            await expect(page.locator("#query")).to_be_focused()
            await expect(page.locator("#empty")).to_be_visible()
            await page.keyboard.type("chess")
            await expect(page.locator(".card strong")).to_have_text("Night Chess")
            assert not host.streams and not host.desktop


async def touch_only(browser, frame):
    async with studio("other", frame) as (host, url), visit(browser, url, phone=True) as page:
        await page.set_viewport_size({"width": 320, "height": 568})
        await page.locator("#vmTab").tap()
        await page.locator(".game[data-id=range] .card").tap()
        await expect(page.locator("canvas")).to_be_focused()
        assert await page.locator(".bar").evaluate("el => el.scrollWidth <= el.clientWidth")
        await page.locator("#full").tap()
        await expect(page.locator("#player:fullscreen")).to_be_visible()
        await page.locator("#showBar").tap()
        await expect(page.locator("#leave")).to_be_visible()
        await page.locator("#tune").tap()
        await expect(page.locator("#quality")).to_be_visible()
        await page.locator("#quality .close").tap()
        await expect(page.locator("canvas")).to_be_focused()
        await page.locator("#leave").tap()
        await expect(page.locator("#now small")).to_have_text("Paused in your VM")
        await expect(page.locator("#resume")).to_be_focused()
        assert not await page.evaluate("!!document.fullscreenElement")
        original = host.machines["range"].session
        await page.locator("#resume").tap()
        await expect(page.locator("canvas")).to_be_focused()
        await page.set_viewport_size({"width": 844, "height": 390})
        await page.locator("#full").tap()
        await page.locator("#showBar").tap()
        await page.locator("#full").tap()
        await expect(page.locator("#player:fullscreen")).to_have_count(0)
        await page.locator("#leave").tap()
        await expect(page.locator("#now")).to_be_visible()
        assert host.machines["range"].session is original and len(host.streams) == 2


async def review_games(browser, frame):
    async with studio("discovery", frame) as (host, url), visit(browser, url) as page:
        for number in range(7, 86):
            path = host.library.config.parent / "steamapps" / f"appmanifest_{number}.acf"
            path.write_text(f'"name" "Game {number}"')
        keyboard = page.keyboard
        await tab_to(page, "nav [data-tab=library]")
        await keyboard.press("Enter")
        await tab_to(page, "#find")
        await keyboard.press("Enter")
        await expect(page.locator("#found input")).to_have_count(86)
        first = page.get_by_role("checkbox", name="Moon Harbor Steam")
        add = page.locator("#discovery .accent")
        await keyboard.press("Tab")
        await expect(page.locator("#discovery input[type=search]")).to_be_focused()
        await keyboard.press("ArrowDown")
        await expect(first).to_be_focused()
        await keyboard.press("Space")
        await keyboard.press("ArrowRight")
        await expect(add).to_be_focused()
        await keyboard.press("ArrowUp")
        await expect(first).to_be_focused()
        await keyboard.press("ArrowUp")
        await keyboard.type("Mistral")
        await keyboard.press("ArrowDown")
        await expect(first).to_be_focused()
        # A checked title stays visible until it is unchecked, even when
        # it does not match the filter. Focus should follow the remaining row.
        await keyboard.press("Space")
        await expect(page.get_by_role("checkbox", name="Café Mistral Steam")).to_be_focused()
        await keyboard.press("ArrowLeft")
        await expect(page.locator("#scan")).to_be_focused()
        await keyboard.press("Enter")
        await expect(first).to_be_focused()
        for index in range(10):
            if index:
                await keyboard.press("ArrowDown")
            await keyboard.press("Space")
        await expect(page.locator("#found :checked")).to_have_count(10)
        await expect(page.locator("#found input:disabled")).to_have_count(76)
        await keyboard.press("ArrowDown")
        await expect(add).to_be_focused()
        await keyboard.press("Escape")
        await expect(page.locator("#find")).to_be_focused()
        assert not host.streams and not host.desktop and not host.library.state.exists()

    for width, height, directions in [(1920, 1080, (15, 12, 15)), (320, 568, (12,))]:
        async with studio("discovery", frame) as (host, url), visit(browser, url, pad=True) as page:
            await page.set_viewport_size({"width": width, "height": height})
            await neutral(page)
            await press(page, 5)
            for button in directions:
                await press(page, button)
            await expect(page.locator("#find")).to_be_focused()
            await press(page, 0)
            await expect(page.locator("#found input")).to_have_count(7)
            for button in (13, 0, 15):
                await press(page, button)
            add = page.locator("#discovery .accent")
            await expect(add).to_be_focused()
            await expect(add).to_be_in_viewport()
            assert not host.library.state.exists()
            await press(page, 0)
            await expect(page.locator(".game[data-id=steam-1] .card.pad-focus")).to_be_focused()
            assert not host.streams and not host.desktop and not host.library.describe()["recent"]


async def controller_setup(browser, frame):
    async with studio("empty", frame) as (host, url), visit(browser, url, pad=True) as page:
        for width, height in ((1920, 1080), (320, 568)):
            await page.set_viewport_size({"width": width, "height": height})
            if not await page.locator("#setupHost").evaluate("e => e === document.activeElement"):
                await press(page, 0)
            await expect(page.locator("#setupHost")).to_be_focused()
            await press(page, 0)
            await expect(page.locator("#setup .close")).to_be_focused()
            for key in (13, 14, 0):
                await press(page, key)
            await expect(page.locator("#steamExample")).to_be_visible()
            for target in ("copyExample", "setupOther", "setupCheck"):
                await press(page, 13)
                await expect(page.locator("#" + target)).to_be_focused()
                await expect(page.locator("#" + target)).to_be_in_viewport()
            await press(page, 1)
            await expect(page.locator("#setupHost")).to_be_focused()
        assert not host.streams and not host.library.state.exists()


async def controller_only(browser, frame):
    async with studio("other", frame) as (host, url), visit(browser, url, vm=True, pad=True) as page:
        await page.set_viewport_size({"width": 1920, "height": 1080})
        await expect(page.locator("#padHint")).to_be_visible()
        await neutral(page)
        first = page.locator(".game[data-id=range] .card")
        second = page.locator(".game[data-id=slipstream] .card")
        await press(page, 15)
        await expect(first).to_be_focused()
        await press(page, 15)
        await expect(second).to_be_focused()
        await press(page, 14)
        await expect(first).to_be_focused()
        await press(page, 2)
        await expect(page.locator(".game[data-id=range] .favorite")).to_have_attribute(
            "aria-pressed", "true"
        )
        await press(page, 5)
        await expect(page.locator("nav [data-tab=favorites]")).to_have_attribute("aria-current", "page")
        await expect(first).to_be_focused()
        await press(page, 4)
        await expect(first).to_be_focused()
        await press(page, 3)
        await expect(page.locator("#settingsScope")).to_contain_text("Vector Range")
        await press(page, 1)
        await expect(page.locator("#quality")).to_be_hidden()
        await expect(first).to_be_focused()
        await page.evaluate("pad.buttons[0].pressed = true")
        await expect(page.locator("canvas")).to_be_focused()
        await neutral(page)
        await page.evaluate("pad.buttons[0].pressed = false")
        await neutral(page)
        assert host.primary_presses == 0
        await press(page, 4)
        await expect(page.locator("#gameChoices button")).to_be_focused()
        await press(page, 1)
        await expect(page.locator("canvas")).to_be_focused()
        await press(page, 4)
        await press(page, 0)
        await expect(page.locator("#fly")).to_be_visible()
        await press(page, 8)
        await expect(page.locator("#now small")).to_have_text("Paused in your VM")
        await expect(page.locator("#resume")).to_be_focused()
        assert all(vm.phase == "paused" for vm in host.machines.values())
        await press(page, 0)
        await expect(page.locator("#fly")).to_be_visible()
        await press(page, 8)
        await expect(page.locator("#resume")).to_be_focused()
        assert [key for key, _ in host.streams] == ["range", "slipstream", "slipstream"]


async def controller_safety(browser, frame):
    async with studio("large", frame) as (host, url), visit(browser, url, pad=True) as page:
        await neutral(page)
        await press(page, 5)
        await expect(page.locator("nav [data-tab=library]")).to_have_attribute("aria-current", "page")
        await expect(page.locator(".game[data-id=orbit] .card")).to_be_focused()
        await press(page, 13)
        await expect(page.locator(".game[data-id=star-0] .card")).to_be_focused()
        await press(page, 0)
        await expect(page.locator("#padRequired")).to_be_visible()
        await press(page, 1)
        await expect(page.locator("#padRequired")).to_be_hidden()
        assert not host.desktop and not host.streams

    async with studio("paused", frame) as (host, url), visit(browser, url, pad=True) as page:
        # Even if another input source opens End, the pad can only cancel.
        await page.locator("#now .end").click()
        await neutral(page)
        await press(page, 15)
        await expect(page.locator("#confirm .close")).to_be_focused()
        await press(page, 0)
        await expect(page.locator("#confirm")).to_be_hidden()
        assert host.machines["range"].phase == "paused"
        # Follow the same game even when another paused VM takes the top spot.
        await press(page, 1)
        await expect(page.locator("#resume.pad-focus")).to_be_focused()
        host.machines["slipstream"].pause()
        await page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        await expect(page.locator("#otherPaused .pad-focus")).to_be_focused()
        await press(page, 0)
        await expect(page.locator("canvas")).to_be_focused()
        assert [key for key, _ in host.streams] == ["range"]

    async with studio("slow", frame) as (host, url), visit(browser, url, vm=True, pad=True) as page:
        await page.set_viewport_size({"width": 390, "height": 844})
        await neutral(page)
        await press(page, 13)
        await press(page, 13)
        await expect(page.locator(".game[data-id=slipstream] .card")).to_be_focused()
        await press(page, 12)
        await press(page, 0)
        await expect(page.locator("#loadInLibrary")).to_be_visible()
        await press(page, 8)
        await expect(page.locator("#player")).to_be_hidden()
        assert host.machines["range"].phase == "loading" and not host.streams

    async with studio("other", frame) as (host, url), visit(browser, url, vm=True) as playing:
        await playing.locator(".game[data-id=range] .card").click()
        await expect(playing.locator("canvas")).to_be_focused()
        async with visit(browser, url, pad=True) as page:
            await neutral(page)
            await press(page, 13)
            await expect(page.locator("#resume")).to_be_focused()
            await page.evaluate("pad.buttons[0].pressed = true")
            await expect(page.locator("#confirm .close")).to_be_focused()
            await neutral(page)
            await page.evaluate("pad.buttons[0].pressed = false")
            await neutral(page)
            await press(page, 1)
            assert len(host.streams) == 1
            await press(page, 0)
            await expect(page.locator("#confirm .close")).to_be_focused()
            await press(page, 15)
            await expect(page.locator("#confirmAction")).to_be_focused()
            await press(page, 0)
            await expect(page.locator("canvas")).to_be_focused()
            assert len(host.streams) == 2


async def covers(browser, frame):
    ratios = await cover_contrast(browser, frame)
    for device, elements in ratios.items():
        for selector, ratio in elements.items():
            assert ratio >= (3 if selector.endswith("svg") else 4.5), (device, selector, ratio)

    async with studio("bright", frame) as (host, url), visit(browser, url) as page:
        await page.evaluate("document.fonts.ready")
        for width in (320, 390, 680, 681, 768, 1024, 1440, 1920):
            await page.set_viewport_size({"width": width, "height": 800})
            assert await page.evaluate("""() => {
              const box = s => document.querySelector(s).getBoundingClientRect()
              const title = document.querySelector('h1')
              const play = box('#play'), save = box('#save'), slider = box('.slider')
              const height = title.clientHeight
              title.style.webkitLineClamp = 'unset'
              const complete = title.clientHeight === height
              title.style.removeProperty('-webkit-line-clamp')
              return complete && box('#collection').top > box('#hero').bottom &&
                (play.bottom <= slider.top || save.right <= slider.left)
            }"""), width
        await page.locator("#next").click()
        await expect(page.locator("#backdrop .scene svg")).to_be_visible()
        await expect(page.locator("#play")).to_have_accessible_name("Play Night Train")
        assert not host.streams and not host.desktop


async def accessibility(browser, frame):
    async with studio("other", frame) as (_, url), visit(browser, url, phone=True) as page:
        await page.emulate_media(reduced_motion="reduce")
        cdp = await page.context.new_cdp_session(page)
        await cdp.send("Emulation.setPageScaleFactor", {"pageScaleFactor": 2})
        assert await page.evaluate("visualViewport.scale") >= 1.99
        await cdp.send("Emulation.setPageScaleFactor", {"pageScaleFactor": 1})
        await cdp.detach()
        # Exercise reflow at the CSS sizes of a 1280x800 display at 200% and 400%.
        for width, height in [(1280, 800), (640, 400), (320, 200), (320, 568), (390, 844), (1920, 1080)]:
            await page.set_viewport_size({"width": width, "height": height})
            await expect(page.get_by_role("heading", level=1)).to_have_count(1)
            assert await page.evaluate("""() => {
                const fits = el => el.scrollWidth <= el.clientWidth + 1
                return document.documentElement.scrollWidth <= innerWidth &&
                    [...document.querySelectorAll('.game .caption small, #hero .row, nav')].every(fits)
              }"""), width
        assert await page.locator("#dots button").evaluate_all(
            "buttons => buttons.every(button => button.offsetWidth >= 24 && button.offsetHeight >= 24)"
        )
        await page.locator("#vmTab").tap()
        await expect(page.get_by_role("heading", level=1)).to_have_accessible_name("Virtax Gaming")
        assert await page.evaluate("""() => {
          const ids = [...document.querySelectorAll('[id]')].map(el => el.id)
          const refs = ['aria-controls','aria-labelledby','aria-describedby']
          return ids.length === new Set(ids).size && refs.every(attr =>
            [...document.querySelectorAll('[' + attr + ']')].every(el =>
              el.getAttribute(attr).split(' ').every(id => ids.includes(id))))
        }""")
        await page.emulate_media(forced_colors="active")
        await page.keyboard.press("/")
        await expect(page.locator("#query")).to_be_focused()
        assert await page.locator(".search").evaluate(
            "node => parseFloat(getComputedStyle(node).outlineWidth) >= 2"
        )
