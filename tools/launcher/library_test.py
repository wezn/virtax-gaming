"""Offline Chromium regression tests for the library. See library_measure for comparison runs."""

import asyncio
import json
import re
from contextlib import asynccontextmanager

from playwright.async_api import async_playwright, expect

from tools.launcher import library_navigation_test as navigation
from tools.launcher import library_preferences_test as settings
from tools.launcher.library import read, write
from tools.launcher.library_fixture import PAD, SOFTWARE, av1_card, game, press, studio
from tools.launcher.library_measure import additions, keyboard, scenarios, visit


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
        await expect(page.locator(".card").first).to_be_focused()
        await expect(page.locator(".card .added")).to_have_count(2)
        await page.reload()
        await page.locator('nav [data-tab="library"]').tap()
        await expect(page.locator(".added")).to_have_count(0)
        for name in ("Emerald Isles", "Sky Race"):
            await expect(page.locator(".card strong").filter(has_text=name)).to_have_count(1)
        assert not host.streams and not host.desktop and not host.library.describe()["recent"]


async def shortcuts(browser, frame):
    for phone in (False, True):
        for discover in (False, True):
            result = await additions(browser, frame, None, phone=phone, discover=discover)
            assert result == {"focused": True, "initialCards": 48, "showMorePresses": 0}, result

    async with studio("additions", frame) as (host, url), visit(browser, url) as page:
        await page.locator("nav [data-tab=library]").click()
        await page.locator("#add").click()
        await page.locator("input[name=title]").fill("Custom Arcade")
        await page.locator("input[name=number]").fill("2852")
        first = page.locator(".card").first
        await page.keyboard.down("Enter")
        await expect(first).to_be_focused()
        await expect(first).to_have_accessible_name(re.compile("Custom Arcade · Just added"))
        await page.keyboard.down("Enter")  # A held submit key must never launch the game.
        await page.keyboard.up("Enter")
        await expect(page.locator("#player")).to_be_hidden()
        await page.keyboard.press("Tab")
        await page.keyboard.press("Enter")
        await expect(page.locator("[data-id=steam-2852] .favorite")).to_have_attribute(
            "aria-pressed", "true"
        )
        await expect(first).to_contain_text("Custom Arcade")
        await page.locator("nav [data-tab=home]").click()
        await page.locator("nav [data-tab=library]").click()
        await expect(first).to_contain_text("Night Chess")
        await expect(page.locator(".added")).to_have_count(0)
        assert host.library.describe()["favorites"] == ["steam-2852"]
        assert not host.streams and not host.desktop


async def late_shortcut(browser, frame):
    async with studio("discovery", frame) as (host, url), visit(browser, url) as page:
        pending, release = asyncio.Event(), asyncio.Event()
        calls = []

        async def hold(route):
            calls.append(route.request.method)
            response = await route.fetch()
            pending.set()
            await release.wait()
            await route.fulfill(response=response)

        await page.route("**/api/shelf", hold)
        await page.locator("nav [data-tab=library]").click()
        await page.locator("#add").click()
        title = page.locator("input[name=title]")
        await title.fill("First game")
        await page.locator("input[name=number]").fill("888")
        try:
            await page.keyboard.press("Enter")
            await asyncio.wait_for(pending.wait(), timeout=3)
            await page.keyboard.press("Enter")
            await page.keyboard.press("Escape")
            await page.locator("#add").click()
            await title.fill("Second draft")
        finally:
            release.set()
        await expect(page.locator("[data-id=steam-888] .card")).to_contain_text("First game")
        await expect(title).to_be_focused()
        await expect(title).to_have_value("Second draft")
        assert calls == ["POST"] and not host.streams


async def setup_examples(browser, frame):
    async with studio("empty", frame) as (host, url), visit(browser, url, phone=True) as page:
        scans = []
        page.on(
            "request", lambda req: scans.append(req.method) if req.url.endswith("/api/discover") else None
        )
        # No system clipboard, user files or real installations.
        await page.evaluate("""() => {
            Object.defineProperty(navigator, 'clipboard', {value:{
                writeText: async text => { window.copied = text }
            }})
        }""")
        await page.set_viewport_size({"width": 320, "height": 568})
        await page.locator("#setupHost").tap()
        dialog = page.locator("#setup")
        copy = page.get_by_role("button", name="Copy JSON")
        samples = {}
        for key in ("local", "steam", "prism", "vm"):
            if key == "vm":
                await page.locator("#setupOther").tap()
            else:
                button = page.locator(f"[data-example={key}]")
                await button.tap()
                await expect(button).to_have_attribute("aria-pressed", "true")
            assert await dialog.evaluate("d => d.scrollWidth <= d.clientWidth")
            await copy.tap()
            await expect(page.locator("#copyStatus")).to_have_text("Example copied")
            text = await page.evaluate("window.copied")
            assert text == await page.locator(f"#{key}Example").text_content()
            samples[key] = json.loads(text)
        assert samples["local"]["apps"][0]["id"] == "sudoku"
        assert samples["vm"] == {"apps": [], "virtax_range": True, "virtax_slipstream": True}
        for key, source in (("steam", "steamapps"), ("prism", "instances")):
            assert samples[key]["apps"][0]["id"] == key
            assert set(samples[key]["discovery"]) == {source} and source not in samples[key]
        assert read(host.library.config)["apps"] == [] and not host.library.state.exists()
        await page.evaluate("() => { navigator.clipboard.writeText = async () => { throw Error() } }")
        await copy.tap()
        await expect(page.locator("#copyStatus")).to_contain_text("selected")
        assert json.loads(await page.evaluate("getSelection().toString()")) == samples["vm"]

        await page.locator("#setupOther").tap()
        await page.locator("[data-example=steam]").tap()
        # The other launcher's folder does not complete Steam setup.
        await page.locator("#setupCheck").tap()
        await expect(page.locator("#setupDetail")).to_contain_text("launcher with the ID “steam”")
        config = samples["prism"]
        config["apps"].extend(samples["steam"]["apps"])
        config["discovery"]["instances"] = str(host.library.config.parent / "instances")
        for entry in config["apps"]:
            entry["command"] = ["/bin/true"]
        write(host.library.config, config)
        await page.locator("#setupCheck").tap()
        await expect(page.locator("#setupDetail")).to_contain_text("discovery.steamapps")
        await expect(page.locator("[data-example=steam]")).to_be_focused()

        steam = host.library.config.parent / "steamapps"
        steam.mkdir()
        (steam / "appmanifest_123.acf").write_text('"name" "Morning Tide"')
        config["discovery"] = {"steamapps": str(steam)}
        write(host.library.config, config)
        await page.locator("#setupCheck").tap()
        await expect(page.locator("#find")).to_be_focused()
        assert not scans and not host.library.state.exists()
        await page.locator("#find").tap()
        await expect(page.get_by_role("checkbox", name="Morning Tide Steam")).to_be_visible()
        assert (
            scans == ["POST"] and not host.streams and not host.desktop and not host.library.state.exists()
        )


async def setup(browser, frame):
    async with studio("empty", frame) as (host, url), visit(browser, url, phone=True) as page:
        await page.set_viewport_size({"width": 320, "height": 568})
        await expect(page.get_by_role("heading", name="Add your first game")).to_be_visible()
        await page.locator("#setupHost").tap()
        dialog = page.get_by_role("dialog", name="Set up host games")
        await expect(dialog).to_be_visible()
        assert await dialog.evaluate("d => d.scrollWidth <= d.clientWidth")
        await page.locator("#setupOther").tap()
        await expect(page.locator("#vmSteps")).to_be_visible()
        await page.locator("#setup .close").tap()
        write(host.library.config, {"apps": [game("chess", "Night Chess")]})
        await page.locator("#refresh").tap()
        await expect(page.locator("#welcome")).to_be_hidden()
        await expect(page.locator(".card small")).to_have_text("Host desktop")
        assert not host.streams

    async with studio("missing", frame) as (host, url), visit(browser, url) as page:
        broken = page.locator(".game[data-id=broken] .card")
        await expect(broken).to_have_accessible_name(re.compile("Check setup.*Harbor.*Host"))
        await broken.click()
        await expect(page.locator("#setupDetail")).to_contain_text("executable")
        settings = read(host.library.config)
        settings["apps"][0]["command"] = ["/bin/true"]
        write(host.library.config, settings)
        await page.locator("#setupCheck").click()
        await expect(broken).to_have_accessible_name(re.compile("Play Harbor"))
        assert not host.streams
        await page.locator("#vmTab").click()
        await page.locator(".game[data-id=range] .card").click()
        await expect(page.locator("#setupDetail")).to_contain_text("dismiss")
        assert not host.desktop
        await page.keyboard.press("Escape")
        await page.locator(".game[data-id=range] .standby").click()
        await expect(page.locator(".game[data-id=range] .vm-play")).to_have_text("Start VM")

    async with studio("paused", frame) as (host, url):
        host.setup = {"range": "windows", "desktop": "pulse"}
        async with visit(browser, url) as page:
            await page.locator(".game[data-id=chess] .card").click()
            await expect(page.locator("#setupDetail")).to_contain_text("PulseAudio")
            await page.keyboard.press("Escape")
            await page.locator("#resume").click()
            await expect(page.locator("canvas")).to_be_focused()
            assert host.streams[0][0] == "range"

    async with studio("dual", frame) as (host, url), visit(browser, url) as page:
        await expect(page.locator("#via")).to_contain_text("Host desktop")
        await page.locator("#vmTab").click()
        card = page.locator(".game[data-id=range] .card")
        await expect(card).to_have_accessible_name(re.compile("Start VM.*Starts on demand"))
        await page.evaluate("delete window.VideoDecoder")
        await card.click()
        await expect(page.locator("#setupDetail")).to_contain_text("HTTPS or localhost")
        assert not host.streams and not host.desktop and host.machines["range"].phase == "off"


async def reservations(browser, frame):
    # A dual entry must not fall back to the host after the last readiness check.
    async with studio("dual", frame) as (host, url):
        vm = host.machines["range"]
        vm.set_phase("ready")
        async with visit(browser, url) as page:
            await expect(page.locator("#via")).to_contain_text("Ready until")
            vm.set_phase("off")
            await page.locator("#play").click()
            await expect(page.get_by_role("alert")).to_contain_text("reservation ended")
            retry = page.locator("#recoverAction")
            await expect(retry).to_be_focused()
            assert not host.desktop and not host.streams
            await page.keyboard.press("Enter")
            await expect(page.locator("#loadInLibrary")).to_be_focused()
            assert vm.phase == "loading" and not host.desktop and not host.streams
            await page.keyboard.press("Enter")
            card = page.locator(".game[data-id=range] .card")
            await expect(card).to_be_focused()
            await expect(card).to_contain_text("Loading your game")
            vm.set_phase("ready")
            await page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
            await expect(card).to_contain_text("Ready until")
            assert not host.streams
            await card.click()
            await expect(page.locator("canvas")).to_be_focused()
            assert vm.phase == "playing" and not host.desktop and len(host.streams) == 1


async def resume_and_move(browser, frame):
    async with studio("paused", frame) as (host, url), visit(browser, url) as first:
        vm = host.machines["range"]
        original = vm.session
        await expect(first.get_by_role("button", name="Resume Vector Range")).to_have_count(1)
        await expect(first.locator("#sessionHint")).to_contain_text("progress")
        await first.keyboard.press("Enter")
        await expect(first.locator("canvas")).to_be_focused()
        async with visit(browser, url, phone=True) as second:
            await second.set_viewport_size({"width": 320, "height": 568})
            await second.locator("#resume").tap()
            await expect(second.locator("#confirm .close")).to_be_focused()
            await expect(second.locator("#confirmDetail")).to_contain_text("other screen")
            await second.locator("#confirm .close").tap()
            assert vm.session is original and len(host.streams) == 1 and vm.phase == "playing"
            await second.locator("#resume").tap()
            # A different attachment to the same session invalidates the confirmation.
            await first.locator("#leave").click()
            await expect(first.locator("#now small")).to_have_text("Paused in your VM")
            await first.locator("#resume").click()
            await expect(first.locator("canvas")).to_be_focused()
            await second.locator("#confirmAction").tap()
            await expect(second.locator("#recovery")).to_contain_text("screen changed")
            assert vm.session is original and len(host.streams) == 2 and vm.phase == "playing"
            await second.locator("#recoverAction").tap()
            await second.locator("#resume").tap()
            await second.locator("#confirmAction").tap()
            await expect(second.locator("canvas")).to_be_focused()
            await expect(first.locator("#player")).to_be_hidden()
            await expect(first.locator("#toast")).to_contain_text("moved to your other screen")
            assert vm.session is original and vm.phase == "playing" and len(host.streams) == 3
            await second.locator("#leave").tap()
            await expect(second.locator("#now small")).to_have_text("Paused in your VM")
            await second.locator("#now .end").tap()
            await expect(second.locator("#confirmDetail")).to_contain_text("deletes the VM")
            await second.locator("#confirm .close").tap()
            assert vm.session is original
            await second.locator("#now .end").tap()
            await second.locator("#keepNext input").uncheck()
            await second.locator("#confirmAction").tap()
            await expect(second.locator("#now")).to_be_hidden()
            assert vm.phase == "off" and not vm.session


async def host_switch(browser, frame):
    async with studio("other", frame) as (host, url), visit(browser, url) as first:
        await first.locator(".game[data-id=chess] .card").click()
        await expect(first.locator("canvas")).to_be_focused()
        desktop = host.desktop
        async with visit(browser, url) as second:
            await expect(second.locator("#now small")).to_have_text("Playing on another screen")
            await expect(second.locator("#now .end")).to_be_hidden()
            await expect(second.locator("#resume")).to_have_text("Refresh")
            await second.locator(".platform").click()
            await expect(second.locator("#recovery")).to_contain_text("another screen")
            assert host.desktop is desktop and len(host.streams) == 1
            await first.locator("#leave").click()
            await expect(first.locator("#resume")).to_have_text("Resume")
            await second.locator("#recoverAction").click()
            await expect(second.locator("#resume")).to_have_text("Resume")
            await second.locator(".platform").click()
            await expect(second.locator("#confirmDetail")).to_contain_text("Unsaved progress")
            await expect(second.locator("#confirm .close")).to_be_focused()
            await second.keyboard.press("Escape")
            assert host.desktop is desktop
            await second.locator(".platform").click()
            await first.locator("#resume").click()
            await expect(first.locator("canvas")).to_be_focused()
            await second.locator("#confirmAction").click()
            await expect(second.locator("#recovery")).to_be_visible()
            assert host.desktop is desktop and len(host.streams) == 2
            await first.locator("#leave").click()
            await expect(first.locator("#resume")).to_have_text("Resume")
            await second.reload()
            # Even a complete resume/pause cycle while a Switch prompt is
            # open invalidates its permission to end the old desktop.
            await second.locator(".platform").click()
            await first.locator("#resume").click()
            await expect(first.locator("canvas")).to_be_focused()
            await first.locator("#leave").click()
            await expect(first.locator("#resume")).to_be_focused()
            await second.locator("#confirmAction").click()
            await expect(second.locator("#recovery")).to_be_visible()
            assert host.desktop is desktop and len(host.streams) == 3
            await second.reload()
            await second.locator(".platform").click()
            await second.locator("#confirmAction").click()
            await expect(second.locator("canvas")).to_be_focused()
            assert len(host.streams) == 4 and host.desktop["app"] == "steam"


async def check_before_end(browser, frame):
    async with studio("paused", frame) as (host, url), visit(browser, url) as page:
        await page.keyboard.press("Enter")
        await expect(page.locator("canvas")).to_be_focused()
        original = host.machines["range"].session
        end = page.locator("#player .end")
        confirm = page.locator("#confirmAction")
        waiting, release = asyncio.Event(), asyncio.Event()

        async def delayed(route):
            if waiting.is_set():
                await route.continue_()
                return
            waiting.set()
            await release.wait()
            await route.abort()

        await page.route("**/api/status", delayed)
        try:
            await end.click()
            await asyncio.wait_for(waiting.wait(), timeout=3)
            await expect(page.locator("#confirm .close")).to_be_focused()
            await expect(confirm).to_be_disabled()
            await page.keyboard.press("Escape")
            await end.click()
            await expect(confirm).to_be_enabled()
        finally:
            release.set()
            await page.unroute_all(behavior="wait")
        # A late reply to a canceled prompt cannot close the new one.
        await expect(confirm).to_be_visible()
        await page.keyboard.press("Escape")
        await page.route("**/api/status", lambda route: route.abort())
        await end.click()
        await expect(page.locator("#tip")).to_contain_text("Check your connection before ending it")
        await expect(page.locator("#confirm")).to_be_hidden()
        assert host.machines["range"].session is original and len(host.streams) == 1


async def delayed_stop(browser, frame, *, vm, pause_again):
    """A late End must not discard play on another screen, even after a second pause."""
    async with studio("other", frame) as (host, url), visit(browser, url) as first:
        await first.locator("#play" if vm else ".game[data-id=chess] .card").click()
        await expect(first.locator("canvas")).to_be_focused()
        original = host.machines["range"].session if vm else host.desktop
        sent, deliver = asyncio.Event(), asyncio.Event()

        async def hold(route):
            sent.set()
            await deliver.wait()
            await route.continue_()

        await first.route("**/api/stop", hold)
        try:
            await first.locator("#player .end").click()
            await first.locator("#confirmAction").click()
            await asyncio.wait_for(sent.wait(), timeout=3)
            async with visit(browser, url) as second:
                await expect(second.locator("#resume")).to_have_text("Resume")
                await second.locator("#resume").click()
                await expect(second.locator("canvas")).to_be_focused()
                if pause_again:
                    await second.locator("#leave").click()
                    await expect(second.locator("#resume")).to_be_focused()
                async with first.expect_response("**/api/stop") as stop:
                    deliver.set()
                assert (await stop.value).status == 409
                await expect(first.locator("#recovery")).to_contain_text("was resumed")
                await expect(first.locator("#recoverAction")).to_be_focused()
                assert len(host.streams) == 2
                assert (host.machines["range"].session if vm else host.desktop) is original
                if pause_again:
                    await second.keyboard.press("Enter")
                    await expect(second.locator("canvas")).to_be_focused()
                await expect(second.locator("#player")).to_be_visible()
        finally:
            deliver.set()
            await first.unroute_all(behavior="wait")


async def background_host(browser, frame):
    async with studio("other", frame) as (host, url), visit(browser, url) as page:
        accepted, finish = asyncio.Event(), asyncio.Event()

        async def delayed(route):
            response = await route.fetch()
            accepted.set()
            await finish.wait()
            await route.fulfill(response=response)

        await page.route("**/api/start", delayed)
        try:
            await page.locator(".game[data-id=chess] .card").click()
            await asyncio.wait_for(accepted.wait(), timeout=5)
            await expect(page.locator("#leave")).to_be_focused()
            await page.keyboard.press("Enter")
            await expect(page.locator("#pendingLaunch")).to_contain_text("Night Chess")
            await expect(page.locator("#player")).to_be_hidden()
        finally:
            finish.set()
        await expect(page.locator("#pendingLaunch")).to_be_hidden()
        await expect(page.locator("#resume")).to_be_focused()
        assert host.desktop and not host.streams
        await page.keyboard.press("Enter")
        await expect(page.locator("canvas")).to_be_focused()
        assert len(host.streams) == 1


async def switch(browser, frame):
    async with studio("paused", frame) as (host, url), visit(browser, url) as page:
        first = host.machines["range"]
        second = host.machines["slipstream"]
        original = first.session
        await page.keyboard.press("Enter")
        await expect(page.locator("canvas")).to_be_focused()
        await page.locator("#switchGame").click()
        await expect(page.locator("#pauseHint")).to_contain_text("will pause")
        choice = page.locator("#gameChoices button")
        await expect(choice).to_contain_text("Ready to play")
        await choice.click()
        await expect(page.locator("#fly")).to_be_visible()
        assert first.session is original and first.phase == "paused" and second.phase == "playing"
        await page.locator("#switchGame").click()
        await expect(choice).to_contain_text("Resume")
        await choice.click()
        await expect(page.locator("canvas")).to_be_focused()
        assert first.session is original and first.phase == "playing" and second.phase == "paused"
        await page.locator("#leave").click()
        await expect(page.locator("#otherPaused button")).to_have_accessible_name("Resume Slipstream")
        await page.locator("#otherPaused button").click()
        await expect(page.locator("#fly")).to_be_visible()
        assert first.session is original and first.phase == "paused" and second.phase == "playing"


async def connection(browser, frame):
    async with studio("large", frame) as (_, url), visit(browser, url, phone=True) as page:
        await page.locator("#settings").tap()
        await expect(page.locator("#quality")).to_be_visible()
        await page.route("**/api/status", lambda route: route.fulfill(status=401))
        await page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        await expect(page.locator("#notice")).to_contain_text("Access expired")
        await expect(page.locator("#quality")).to_be_hidden()
        await expect(page.locator("#notice button")).to_be_focused()
        await page.keyboard.press("/")
        await expect(page.locator("#notice button")).to_be_focused()
        await expect(page.locator(".card").first).to_be_hidden()
        await page.route("**/api/library", lambda route: route.abort())
        await page.locator("#notice button").click()
        await expect(page.locator("#notice")).to_contain_text("Check your connection")
        await page.unroute_all()
        await page.locator("#notice button").click()
        await expect(page.locator("nav [aria-current]")).to_be_focused()
        await expect(page.locator(".card").first).to_be_visible()


async def reopen(browser, frame):
    async with studio("paused", frame) as (host, url):
        page = await browser.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(error.name))
        await page.add_init_script(PAD)
        await page.goto(url.partition("#")[0])
        retry = page.locator("#notice button")
        await expect(retry).to_be_focused()
        await expect(retry).to_have_accessible_description(re.compile("Access expired"))
        await press(page, 5)  # No tabs are available on the error screen.
        await press(page, 3)
        await expect(retry).to_be_focused()
        await expect(page.locator("dialog[open]")).to_have_count(0)
        await page.goto(url)  # This only changes the fragment in the same tab.
        await expect(page.locator("#resume")).to_be_focused()
        await expect(page.locator("#notice")).to_be_hidden()
        assert not host.streams and host.machines["range"].phase == "paused"
        assert not errors
        await page.close()


@asynccontextmanager
async def stall(page, pattern, *, accepted=False):
    """Lose the response either before or after the server has acted."""
    pending, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def hold(route):
        calls.append(route.request.method)
        if accepted:
            assert (await route.fetch()).ok
        pending.set()
        await release.wait()
        await route.abort()

    async def expire():
        await asyncio.wait_for(pending.wait(), timeout=3)
        await page.clock.fast_forward(32000)

    await page.route(pattern, hold)
    try:
        yield expire
    finally:
        release.set()
        await page.unroute_all(behavior="wait")
    assert len(calls) == 1, calls


async def stalled_library(browser, frame):
    async with studio("large", frame) as (host, url):
        page = await browser.new_page()
        await page.clock.install()
        async with stall(page, "**/api/library") as expire:
            await page.goto(url)
            await expire()
            retry = page.locator("#notice button")
            await expect(retry).to_be_focused()
            await expect(retry).to_have_accessible_description(re.compile("took too long"))
        await page.route("**/api/library", lambda route: route.fulfill(body="private error page"), times=1)
        await page.keyboard.press("Enter")
        await expect(retry).to_have_accessible_description(re.compile("Unexpected reply"))
        await expect(page.locator("#notice")).not_to_contain_text("private error page")
        await page.keyboard.press("Enter")
        await expect(page.locator("nav [aria-current]")).to_be_focused()
        await expect(page.locator(".card").first).to_be_visible()
        assert not host.streams and not host.desktop
        await page.close()


async def repair_art(browser, frame, case):
    async with studio("bright", frame) as (host, url), visit(browser, url) as page:
        image = page.locator("#backdrop img")
        fallback = page.locator("#backdrop .scene svg")
        await image.evaluate("img => img.decode()")
        original = await image.get_attribute("src")
        folder = host.library.config.parent / "art"
        target = folder / "missing.svg"
        fixed = (folder / "white.svg").read_bytes()
        if case == "stalled":
            await page.clock.install()
            async with stall(page, "**/art/missing.svg") as expire:
                await page.locator("#next").click()
                await page.clock.fast_forward(450)
                await expect(fallback).to_be_visible()
                async with page.expect_event(
                    "requestfailed", predicate=lambda r: r.url.endswith("missing.svg")
                ):
                    await expire()
        elif case == "late":
            release = asyncio.Event()

            async def wait_for_art(route):
                await release.wait()
                await route.fulfill(content_type="image/svg+xml", body=fixed)

            await page.route("**/art/missing.svg", wait_for_art)
            try:
                await page.locator("#next").click()
                await expect(fallback).to_be_visible()
            finally:
                release.set()
            await expect(image).to_have_attribute("src", re.compile("blob:.*"))
            await image.evaluate("img => img.decode()")
            return
        else:
            if case == "corrupt":
                target.write_text("not an image")
            await page.locator("#next").click()
        await expect(fallback).to_be_visible()
        target.write_bytes(fixed)
        await page.locator("nav [data-tab=library]").click()
        await page.locator("#setupHelp").click()
        await page.locator("#setupCheck").click()
        await expect(page.locator("#toast")).to_have_text("Library updated")
        await page.locator("nav [data-tab=home]").click()
        await expect(image).to_have_attribute("src", re.compile("blob:.*"))
        await image.evaluate("img => img.decode()")
        await page.locator("#prev").click()
        await expect(image).to_have_attribute("src", original)
        assert not host.streams and not host.desktop


async def lost_replies(browser, frame):
    async with studio("other", frame) as (host, url), visit(browser, url) as page:
        await page.clock.install()
        card = page.locator(".game[data-id=chess] .card")
        async with stall(page, "**/api/start", accepted=True) as expire:
            # Leaving during decoder setup would cancel before the request.
            async with page.expect_request("**/api/start"):
                await card.click()
            await expect(page.locator("#leave")).to_be_focused()
            await page.keyboard.press("Enter")
            await expect(page.locator("#pendingLaunch")).to_be_visible()
            await expire()
            await expect(page.locator("#resume")).to_be_focused()
            await expect(page.locator("#pendingLaunch")).to_be_hidden()
            assert host.desktop and not host.streams
        await page.keyboard.press("Enter")
        await expect(page.locator("canvas")).to_be_focused()
        assert len(host.streams) == 1
        async with stall(page, "**/api/stop", accepted=True) as expire:
            await page.locator("#player .end").click()
            await page.locator("#confirmAction").click()
            await expire()
            await expect(card).to_be_focused()
            await expect(page.locator("#now")).to_be_hidden()
            await expect(page.locator("#recovery")).to_be_hidden()
            assert not host.desktop
        async with stall(page, "**/api/start") as expire:
            await page.keyboard.press("Enter")
            await expire()
            await expect(page.locator("#recoverAction")).to_be_focused()
            await expect(page.locator("#recovery")).to_contain_text("may still finish")
            await page.keyboard.press("Enter")
            await expect(page.locator("#recovery")).to_be_hidden()
            assert not host.desktop and len(host.streams) == 1

    async with studio("slow", frame) as (host, url), visit(browser, url, vm=True) as page:
        await page.clock.install()
        async with stall(page, "**/api/status?watch=*") as expire:
            await page.locator(".game[data-id=range] .card").click()
            await expire()
            await expect(page.locator("#recoverAction")).to_be_focused()
            await expect(page.locator("#recovery")).to_contain_text("took too long")
            assert host.machines["range"].phase == "loading" and not host.streams

    async with studio("discovery", frame) as (host, url), visit(browser, url) as page:
        await page.clock.install()
        await page.locator("nav [data-tab=library]").click()
        async with stall(page, "**/api/discover") as expire:
            await page.locator("#find").click()
            await expire()
            await expect(page.locator("#scan")).to_be_focused()
            await expect(page.locator("#foundStatus")).to_contain_text("took too long")
        await page.keyboard.press("Enter")
        await expect(page.locator("#found input")).to_have_count(7)
        assert not host.library.state.exists() and not host.streams
        await page.keyboard.press("Escape")
        favorite = page.locator(".game[data-id=chess] .favorite")
        async with stall(page, "**/api/shelf", accepted=True) as expire:
            await favorite.click()
            await expire()
            await expect(favorite).to_have_attribute("aria-pressed", "true")
            await expect(favorite).to_be_focused()
            assert host.library.describe()["favorites"] == ["chess"] and not host.streams


async def eight_bit_card(browser, frame):
    """Also decode the original card on browsers that prefer 10-bit output."""
    async with studio("paused", frame) as (host, url), visit(browser, url) as page:
        await page.evaluate("""() => {
            const supports = VideoDecoder.isConfigSupported.bind(VideoDecoder)
            VideoDecoder.isConfigSupported = options => options.codec.endsWith('.10')
                ? Promise.resolve({supported:false}) : supports(options)
        }""")
        await page.locator("#resume").click()
        await expect(page.locator("canvas")).to_be_focused()
        await expect(page.locator("#connecting")).to_be_hidden()
        assert host.streams[-1][1]["codec"] == "av1"


async def run():
    frame = av1_card()
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(args=SOFTWARE)
        await eight_bit_card(browser, frame)
        for case, keys in [("large", 7), ("paused", 1)]:
            sample = await keyboard(browser, frame, case)
            assert sample["keys"] == keys and not sample["missedEnter"]
            assert not sample["lostWhileReturning"] and not sample["lostOnReturn"]
        observations = await scenarios(browser, frame, None)
        assert not any(value for key, value in observations.items() if key.startswith("lost")), observations
        assert observations["mountedCards"] <= 48
        assert observations["empty"] == "Add your first game"
        assert observations["missingErrors"] == []
        assert observations["padResumeFromHome"]
        await search(browser, frame)
        await responsive(browser, frame)
        await discovery(browser, frame)
        await shortcuts(browser, frame)
        await late_shortcut(browser, frame)
        await setup_examples(browser, frame)
        await setup(browser, frame)
        await reservations(browser, frame)
        await resume_and_move(browser, frame)
        await host_switch(browser, frame)
        await check_before_end(browser, frame)
        for vm in (False, True):
            for pause_again in (False, True):
                await delayed_stop(browser, frame, vm=vm, pause_again=pause_again)
        await background_host(browser, frame)
        await switch(browser, frame)
        await connection(browser, frame)
        await reopen(browser, frame)
        await stalled_library(browser, frame)
        for case in ("missing", "corrupt", "stalled", "late"):
            await repair_art(browser, frame, case)
        await lost_replies(browser, frame)
        await settings.migration(browser, frame)
        await settings.unavailable(browser, frame)
        await settings.slow_keyboards(browser, frame)
        await navigation.keyboard_only(browser, frame)
        for case, action in (
            ("large", "search"),
            ("paused", "resume"),
            ("large", "end"),
            ("paused", "end"),
        ):
            await navigation.slow_return(browser, frame, case, action)
        await navigation.session_focus(browser, frame)
        await navigation.shelf_focus(browser, frame)
        await navigation.touch_only(browser, frame)
        await navigation.review_games(browser, frame)
        await navigation.controller_setup(browser, frame)
        await navigation.controller_only(browser, frame)
        await navigation.controller_safety(browser, frame)
        await navigation.covers(browser, frame)
        await navigation.accessibility(browser, frame)
        await browser.close()
    print("Offline library journeys passed in Chromium with a simulated desktop and VMs")


if __name__ == "__main__":
    asyncio.run(run())
