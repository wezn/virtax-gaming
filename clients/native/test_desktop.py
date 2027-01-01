"""The app in a real window on a private virtual display, driven by real SDL events.

The library, sign-in provider and accounts are the project's offline test stack.
The games are synthetic pictures. No GPU, VM, personal library or keyring is used.
"""

import asyncio
import ctypes as ct
import json
from contextlib import asynccontextmanager, suppress
from types import SimpleNamespace

import aiohttp
import pytest

from .desktop import app as desktop
from .desktop import fixture, store, ui
from .formats import Formats
from .media import MediaError, Player
from .protocol import Mode

CPU = Formats({"av1": ["cpu"], "h264-52": ["cpu"]})
ENTER, ESCAPE, BACKSPACE, TAB, SPACE = 40, 41, 42, 43, 44
RIGHT, LEFT, DOWN, UP, F11, F12 = 79, 80, 81, 82, 68, 69


class Keyring(store.Memory):
    """A working credential store for these tests."""

    name = "your system keyring"

    def __init__(self):
        self.saved, self.locked = {}, False

    def get(self, origin):
        return self.saved.get(origin)

    def set(self, origin, secret):
        if self.locked:
            raise store.Unavailable
        self.saved[origin] = secret

    def delete(self, origin):
        self.saved.pop(origin, None)


class Driver:
    """Presses keys, moves the mouse and uses a virtual controller through SDL."""

    def __init__(self, app, task, opened):
        self.app, self.task, self.opened = app, task, opened
        self.lib = app.player.lib
        number, pointer = ct.c_int, ct.c_void_p
        for name, result, *args in (
            ("PushEvent", number, pointer),
            ("GetWindowFromID", pointer, ct.c_uint32),
            ("RaiseWindow", None, pointer),
            ("SetWindowSize", None, pointer, number, number),
            ("JoystickAttachVirtual", number, number, number, number, number),
            ("JoystickDetachVirtual", number, number),
            ("JoystickOpen", pointer, number),
            ("JoystickClose", None, pointer),
            ("JoystickSetVirtualButton", number, pointer, number, ct.c_uint8),
            ("JoystickSetVirtualAxis", number, pointer, number, ct.c_int16),
            ("SetClipboardText", number, ct.c_char_p),
        ):
            function = getattr(self.lib, "SDL_" + name)
            function.restype, function.argtypes = result, args
        self.identity = next(i for i in range(1, 2000) if self.lib.SDL_GetWindowFromID(i))

    @property
    def page(self):
        return self.app.ui.view.name if self.app.ui.view else ""

    @property
    def focused(self):
        return self.app.ui.focused.result if self.app.ui.focused else None

    async def until(self, condition, seconds=8):
        try:
            async with asyncio.timeout(seconds):
                while not condition():
                    if self.task.done():
                        self.task.result()
                        raise AssertionError("The app closed")
                    await asyncio.sleep(0.01)
        except TimeoutError:
            raise AssertionError(f"Stuck on {self.page} at {self.focused}") from None

    async def on(self, *pages):
        await self.until(lambda: self.page in pages)

    def push(self, kind, *fields):
        """One SDL_Event: type, timestamp, window, then 32-bit fields."""
        words = (ct.c_uint32 * 32)(kind, 0, self.identity, *fields)
        assert self.lib.SDL_PushEvent(words) == 1

    async def key(self, *codes, modifiers=0):
        for code in codes:
            for kind, state in ((0x300, 1), (0x301, 0)):
                self.push(kind, state, code, 0, modifiers)
            await asyncio.sleep(0.03)

    async def click(self, result, button=1):
        item = next(i for i in self.app.ui.view.items if i.result == result)
        x = round((item.box[0] + item.box[2] / 2) / self.app.ui.ratio[0])
        y = round((item.box[1] + item.box[3] / 2 - self.app.ui.scroll) / self.app.ui.ratio[1])
        self.push(0x400, 0, 0, x, y, 1, 1)
        for kind, state in ((0x401, 1), (0x402, 0)):
            self.push(kind, 0, button | state << 8 | 1 << 16, x, y)
        await asyncio.sleep(0.03)

    async def choose(self, result):
        """Move there with arrow keys or Tab and press Enter, as a player would."""
        for _ in range(len(self.app.ui.view.items) + 1):
            if self.focused == result:
                return await self.key(ENTER)
            await self.key(TAB)
        raise AssertionError(f"{result} can't be reached from {self.focused} on {self.page}")

    def focus(self):
        self.lib.SDL_RaiseWindow(self.lib.SDL_GetWindowFromID(self.identity))

    @asynccontextmanager
    async def controller(self):
        index = self.lib.SDL_JoystickAttachVirtual(1, 6, 21, 0)
        pad = self.lib.SDL_JoystickOpen(index)
        state = SimpleNamespace(index=index, attached=True)

        async def press(button):
            for down in (1, 0):
                assert self.lib.SDL_JoystickSetVirtualButton(pad, button, down) == 0
                await asyncio.sleep(0.05)

        def hold(button, down):
            assert self.lib.SDL_JoystickSetVirtualButton(pad, button, down) == 0

        def unplug():
            if state.attached:
                state.attached = False
                self.lib.SDL_JoystickClose(pad)
                assert self.lib.SDL_JoystickDetachVirtual(index) == 0

        state.press, state.hold, state.unplug = press, hold, unplug
        self.lib.vx_controllers(self.app.player.handle)
        try:
            yield state
        finally:
            unplug()


@pytest.fixture(scope="session")
def pictures():
    """Two still test cards in every format that the app may request."""
    from .fixtures import video

    frames = asyncio.run(video(Mode("av1", 1080, 60, "balanced"), 2, card=True))
    return [frame[5:] for frame in frames]


@asynccontextmanager
async def running(stack, folder, keyring=None, *, size=(1280, 720), **settings):
    values = store.Settings(**{"origin": stack.origin, "fullscreen": False, **settings})
    opened = []
    with Player(Mode("h264", 720, 60, "balanced"), audio=True) as player:
        player.lib.vx_resize(player.handle, *size)
        app = desktop.App(
            player,
            values,
            folder,
            store.Grants(keyring or Keyring()),
            formats=CPU,
            ca=stack.ca,
            browse=opened.append,
        )
        task = asyncio.create_task(app.run())
        driver = Driver(app, task, opened)
        try:
            await driver.until(lambda: driver.page)
            driver.focus()
            yield driver
        finally:
            if not task.done():
                driver.push(0x200, 14)  # Close the window, as a player does.
                with suppress(TimeoutError):
                    await asyncio.wait_for(asyncio.shield(task), 8)
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


async def sign_in(driver, stack, browser, *, stay=False):
    await driver.on("sign-in")
    if stay:
        await driver.choose("stay")
    await driver.choose("go")
    await driver.on("pair")
    await driver.choose("open")
    await driver.until(lambda: driver.opened)
    assert stack.codes[-1] not in driver.opened[-1]
    await fixture.decide(browser, stack.codes[-1])
    await driver.on("library")


def devices(stack, browser):
    return [d for d in stack.accounts.devices(browser.user) if d["name"].startswith("Virtax desktop")]


def saved(folder):
    return json.loads((folder / "settings.json").read_text())


async def test_first_visit_from_an_invite_to_a_paused_game(window, tmp_path, pictures):
    async with fixture.library(pictures) as stack, await fixture.player(stack) as user:
        keyring = Keyring()
        async with running(stack, tmp_path, keyring, origin="") as driver:
            await driver.on("setup")
            invite = stack.invite_url(stack.invite(name="Alice"))
            driver.lib.SDL_SetClipboardText(invite.encode())
            await driver.key(25, modifiers=0x40)  # Ctrl+V
            assert driver.app.ui.view.items[0].value == invite
            await driver.key(ENTER)
            await driver.on("sign-in")
            # The address is kept. The invitation is not.
            assert saved(tmp_path)["origin"] == stack.origin
            assert "#" not in (tmp_path / "settings.json").read_text()
            await sign_in(driver, stack, user, stay=True)
            assert driver.opened == [invite]
            assert keyring.saved[stack.origin] not in (tmp_path / "settings.json").read_text()
            assert [i.label for i in driver.app.ui.view.items if i.kind == "card"] == [
                "Vector Range",
                "Slipstream",
            ]
            assert "Host Desktop Game" not in str(driver.app.games())
            await driver.choose(("play", "slipstream"))
            await driver.until(lambda: stack.rooms and next(iter(stack.rooms.values()))[0].machine.streams)
            machine = next(iter(stack.rooms.values()))[0].machine
            await asyncio.sleep(0.5)
            await driver.key(SPACE)
            await driver.until(lambda: [e for e in machine.inputs if e[:3] == ["key", "Space", False]])
            await driver.key(F12)
            await driver.on("overlay")
            await driver.until(lambda: ["release"] in machine.inputs)
            await driver.choose("leave")
            await driver.on("library")
            await driver.until(lambda: driver.app.find("slipstream")[1].entry["phase"] == "paused")
        # Closing keeps the device and the game.
        assert len(devices(stack, user)) == 1
        async with running(stack, tmp_path, keyring, **saved(tmp_path)) as driver:
            await driver.on("library")
            assert driver.focused == ("play", "slipstream")
            card = next(i for i in driver.app.ui.view.items if i.kind == "card")
            assert card.detail == "Paused. Ready to resume"
            await driver.key(ENTER)
            await driver.until(lambda: machine.streams == 2)
            assert len(stack.rooms) == 1


async def test_temporary_session_leaves_nothing_behind(window, tmp_path, pictures):
    async with fixture.library(pictures) as stack, await fixture.player(stack) as user:
        keyring = Keyring()
        async with running(stack, tmp_path, keyring) as driver:
            await sign_in(driver, stack, user)
            assert not keyring.saved and len(devices(stack, user)) == 1
        assert not devices(stack, user) and not keyring.saved


async def test_arrows_follow_the_page(window, tmp_path, pictures):
    async with fixture.library(pictures) as stack, running(stack, tmp_path) as driver:
        await driver.on("sign-in")
        assert driver.focused == "go"
        for code, expected in ((UP, "stay"), (DOWN, "go"), (RIGHT, "other"), (LEFT, "go")):
            await driver.key(code)
            assert driver.focused == expected


async def test_no_credential_store_means_no_offer_to_stay(window, tmp_path, pictures):
    async with fixture.library(pictures) as stack:
        async with running(stack, tmp_path, store.Memory()) as driver:
            await driver.on("sign-in")
            stay = driver.app.ui.view.items[0]
            assert not stay.enabled and "keyring" in stay.detail


async def test_removed_device_returns_to_sign_in_and_accounts_can_switch(window, tmp_path, pictures):
    async with (
        fixture.library(pictures) as stack,
        await fixture.player(stack, "alice", ("slipstream",)) as alice,
        await fixture.player(stack, "bob", ("range",)) as bob,
    ):
        keyring = Keyring()
        async with running(stack, tmp_path, keyring) as driver:
            await sign_in(driver, stack, alice, stay=True)
            await driver.choose(("play", "slipstream"))
            await driver.until(lambda: stack.rooms and next(iter(stack.rooms.values()))[0].machine.streams)
            # Alice removes this device from her browser while it plays.
            stack.accounts.end_session(devices(stack, alice)[0]["id"])
            await driver.on("recovery", "sign-in")
            if driver.page == "recovery":
                await driver.choose("retry")
            await sign_in(driver, stack, bob, stay=True)
            assert [i.label for i in driver.app.ui.view.items if i.kind == "card"] == ["Vector Range"]
            await driver.choose("account")
            await driver.on("account")
            await driver.choose("out")
            await driver.on("dialog:Sign out of this computer?")
            assert driver.focused == "stay"
            await driver.key(ESCAPE)
            await driver.on("account")
            await driver.choose("out")
            await driver.choose("out")
            await driver.on("sign-in")
            assert not devices(stack, bob) and not keyring.saved


async def test_moving_a_game_here_needs_a_clear_yes(window, tmp_path, pictures):
    async with fixture.library(pictures) as stack, await fixture.player(stack) as user:
        from tools.launcher import accounts_fixture as fx

        async with fx.Browser(stack) as browser:
            await browser.sign_in("alice", remember=False)
            status, _, ws = await browser.launch("range")
            assert status == 200 and await fx.frame(ws)
            async with running(stack, tmp_path) as driver:
                await sign_in(driver, stack, user)
                card = next(i for i in driver.app.ui.view.items if i.label == "Vector Range")
                assert card.detail == "Playing on another screen"
                await driver.choose(("play", "range"))
                await driver.on("dialog:Move Vector Range to this screen?")
                assert driver.focused == "no"
                await driver.key(ENTER)
                await driver.on("library")
                assert await fx.frame(ws)
                await driver.choose(("play", "range"))
                await driver.on("dialog:Move Vector Range to this screen?")
                await driver.choose("move")
                assert await fx.closed(ws) == 4010


async def test_controller_alone_reaches_everything(window, tmp_path, pictures):
    async with fixture.library(pictures) as stack, await fixture.player(stack) as user:
        async with running(stack, tmp_path) as driver, driver.controller() as pad:
            await driver.until(lambda: driver.app.ui.pad is not None)
            await driver.on("sign-in")
            await pad.press(0)
            await driver.on("pair")
            await fixture.decide(user, stack.codes[-1])
            await driver.on("library")
            await pad.press(14)  # Right
            assert driver.focused == ("play", "slipstream")
            await pad.press(2)  # X opens the game's page.
            await driver.on("game")
            await pad.press(1)  # B goes back.
            await driver.on("library")
            await driver.until(lambda: driver.focused == ("play", "slipstream"))
            # A held direction repeats. A button doesn't.
            await pad.press(11)
            assert driver.focused in ("account", "settings")
            await pad.press(12)
            await driver.choose(("play", "slipstream"))
            await driver.until(lambda: stack.rooms and next(iter(stack.rooms.values()))[0].machine.streams)
            machine = next(iter(stack.rooms.values()))[0].machine
            await asyncio.sleep(0.3)
            pad.hold(0, 1)
            await driver.until(lambda: ["key", "Space", True] in [e[:3] for e in machine.inputs])
            # Unplugging releases what it held.
            pad.unplug()
            await driver.until(lambda: ["key", "Space", False] in [e[:3] for e in machine.inputs])


async def test_controller_types_an_address(window, tmp_path, pictures):
    async with fixture.library(pictures) as stack:
        async with running(stack, tmp_path, origin="") as driver, driver.controller() as pad:
            await driver.on("setup")
            await driver.until(lambda: any(i.label == "q" for i in driver.app.ui.view.items))
            await pad.press(12)
            assert driver.app.ui.focused.kind == "key"
            first = driver.app.ui.focused.label
            await pad.press(0)
            await pad.press(14)
            second = driver.app.ui.focused.label
            await pad.press(0)
            await driver.until(lambda: driver.app.ui.view.items[0].value == first + second)
            assert first != second


async def test_fast_typing_keeps_every_letter(window, tmp_path, pictures):
    async with fixture.library(pictures) as stack:
        async with running(stack, tmp_path, origin="") as driver:
            await driver.on("setup")
            # All of these arrive before the page is drawn again.
            for letter in "https://games":
                driver.app.ui.type(letter)
            driver.app.ui.key(42, 0)  # Backspace
            await driver.until(lambda: driver.app.ui.view.items[0].value == "https://game")


async def test_settings_apply_persist_and_reach_the_library(window, tmp_path, pictures):
    async with fixture.library(pictures) as stack, await fixture.player(stack) as user:
        async with running(stack, tmp_path) as driver:
            await sign_in(driver, stack, user)
            await driver.choose("settings")
            await driver.on("settings")
            assert driver.focused == ("setting", "fps")
            await driver.key(LEFT)  # From automatic to the fastest.
            assert saved(tmp_path)["fps"] == 120
            await driver.key(DOWN, DOWN, LEFT)
            assert saved(tmp_path)["codec"] == "h264"
            for _ in range(5):
                await driver.key(DOWN)
            assert driver.focused == ("setting", "volume")
            await driver.key(LEFT)
            assert saved(tmp_path)["volume"] == 90
            await driver.key(ESCAPE)
            await driver.on("library")
            mode = driver.app.find("range")[1].mode
            assert (mode.codec, mode.fps, mode.height) == ("h264-52", 120, 1080)


async def test_mouse_resize_and_lost_device_keep_the_page(window, tmp_path, pictures):
    async with fixture.library(pictures) as stack, await fixture.player(stack) as user:
        async with running(stack, tmp_path) as driver:
            await sign_in(driver, stack, user)
            driver.lib.SDL_SetWindowSize(driver.lib.SDL_GetWindowFromID(driver.identity), 900, 600)
            await driver.until(lambda: driver.app.player.size[:2] == (900, 600))
            await driver.until(lambda: driver.app.ui.size == (900, 600))
            await driver.click(("play", "range"), button=3)
            await driver.on("game")
            rebuilt = driver.app.player.rebuilds
            driver.push(0x2001)  # SDL_RENDER_DEVICE_RESET
            await driver.until(lambda: driver.app.player.rebuilds > rebuilt)
            await driver.click("favorite")
            await driver.until(lambda: driver.app.find("range")[2])
            await driver.click("back")
            await driver.on("library")


async def test_unreachable_library_offers_a_way_on(window, tmp_path, pictures):
    async with fixture.library(pictures) as stack, await fixture.player(stack) as user:
        keyring = Keyring()
        async with running(stack, tmp_path, keyring) as driver:
            await sign_in(driver, stack, user, stay=True)
        remembered = dict(keyring.saved)
        await stack.stop()
        async with running(stack, tmp_path, keyring) as driver:
            await driver.on("recovery")
            # Nothing was sent, so the device stays paired.
            assert keyring.saved == remembered
            await driver.choose("browser")
            assert driver.opened == [stack.origin]
            await stack.start()
            await driver.choose("retry")
            await driver.on("library")


async def test_an_older_library_sends_the_player_to_the_browser(window, tmp_path, pictures):
    async with fixture.library(pictures, pairing=False) as stack:
        async with running(stack, tmp_path) as driver:
            await driver.on("sign-in")
            await driver.choose("go")
            await driver.on("recovery")
            await driver.choose("forget")
            await driver.on("setup")
            assert saved(tmp_path)["origin"] == ""


async def test_reconnects_after_a_drop_and_asks_after_a_restart(window, tmp_path, pictures):
    from tools.launcher.players import TENANTS

    async with fixture.library(pictures) as stack, await fixture.player(stack) as user:
        async with running(stack, tmp_path) as driver:
            await sign_in(driver, stack, user)
            await driver.choose(("play", "range"))
            await driver.until(lambda: stack.rooms and next(iter(stack.rooms.values()))[0].machine.streams)
            machine = next(iter(stack.rooms.values()))[0].machine
            await asyncio.sleep(0.3)
            for tenant in stack.app[TENANTS].values():
                for ws in tenant.streams:
                    ws._req.transport.abort()
            await driver.until(lambda: machine.streams == 2)
            await asyncio.sleep(0.3)
            await stack.stop()
            await driver.on("reconnect")
            await stack.start()
            # A restarted library can't prove that nobody else has played.
            await driver.on("dialog:That didn't work")
            await driver.key(ENTER)
            await driver.on("library")
            assert driver.focused == ("play", "range")
            await driver.key(ENTER)
            await driver.until(lambda: machine.streams == 3)
            await asyncio.sleep(0.3)
            await driver.key(F12)
            await driver.on("overlay")
            # The menu's changes reach the sound and the settings.
            await driver.key(DOWN, RIGHT)
            await driver.until(lambda: driver.app.settings.muted)
            assert saved(tmp_path)["muted"] is True and driver.app.player.audio_ms == 0
            await driver.key(ESCAPE)
            # Input goes to the game again.
            await driver.key(21)
            await driver.until(lambda: ["key", "KeyR", False] in machine.inputs)


@pytest.mark.parametrize(
    "problem",
    [
        MediaError("x"),
        TimeoutError(),
        OSError("10.0.0.1 secret"),
        aiohttp.ClientConnectorCertificateError(SimpleNamespace(host="secret"), ValueError("secret")),
    ],
)
def test_messages_never_repeat_private_details(problem):
    title, text = desktop.explain(problem)
    assert title and text and "secret" not in title + text and "10.0" not in text


@pytest.mark.parametrize("size", [(640, 360), (1280, 720), (2560, 1440), (900, 1400)])
def test_every_choice_stays_on_the_page(window, size):
    """No page may put a choice outside the window at any size."""
    with Player(Mode("h264", 720, 60, "balanced")) as player:
        player.lib.vx_resize(player.handle, *size)
        page = ui.UI(player)
        w, h = page.measure()
        assert w >= 1279 and h >= 719
