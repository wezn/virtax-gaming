"""Two Linux desktop apps returning after restart. Run this module for the offline case.

Only player_acceptance can supply a stack with real guests. The browsers,
homes, X displays, keyrings and identity provider are disposable in both cases.
"""

import argparse
import asyncio
import json
import logging
import os
import sys
import tempfile
import time
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from playwright.async_api import async_playwright, expect

from clients.native import fixtures, protocol
from clients.native.desktop import fixture, store
from clients.native.desktop.__main__ import environment, only
from clients.native.test_desktop import F12, running
from tools.launcher import accounts_test as browser
from tools.launcher import device_grants, keyring_fixture, vm_demo
from tools.launcher.vm_save_test import cancel_on_termination

GAME = "slipstream"


class Pictures:
    """Count completed draws, retaining only the latest control bits."""

    def __init__(self, player):
        self.frames = 0
        self.controls = None
        decode, present = player.decode, player.present

        def observe(picture):
            result = decode(picture)
            self.controls = picture.flight.controls & 63
            return result

        def draw(timing=None):
            present(timing)
            if timing is not None:
                self.frames += 1

        player.decode, player.present = observe, draw

    async def more(self, driver, count, controls=None):
        target = self.frames + count
        await driver.until(
            lambda: self.frames >= target and (controls is None or self.controls == controls)
        )


def report(event, frames=0):
    # This pipe carries phase names and counts only. No addresses, codes or tokens.
    print(event, frames, flush=True)


async def playback(driver, vault, name, real):
    api = driver.app.api
    pictures = Pictures(driver.app.player)
    key, target = (4, 1) if name == "alice" else (7, 2)  # SDL A and D
    while line := await asyncio.to_thread(sys.stdin.readline):
        command = line.strip()
        if command == "play":
            await driver.choose(("play", GAME))
            await driver.until(lambda: pictures.frames >= 10, 75)
            assert driver.app.player.backend == "cpu"
        elif command in ("down", "up", "steady"):
            if command != "steady":
                down = command == "down"
                driver.push(0x300 if down else 0x301, int(down), key, 0, 0)
            # The actual game echoes controls in its video headers. For test
            # cards the parent checks each simulated guest's input instead.
            expected = 0 if command == "up" else target
            await pictures.more(driver, 10, expected if real else None)
        elif command == "count":
            assert not driver.task.done()
        elif command == "renew":
            prior = api.device.refresh
            await api.device.renew(api.device.token)
            assert prior != api.device.refresh == vault.get(api.origin)
            await pictures.more(driver, 5)
        elif command == "revoked":
            await driver.on("sign-in")
            assert not driver.app.state and driver.app.api is None and api.http.closed
            assert vault.get(api.origin) is None
        elif command == "logout":
            await driver.key(F12)
            await driver.on("overlay")
            await driver.choose("leave")
            await driver.on("library")
            await driver.choose("account")
            await driver.on("account")
            await driver.choose("out")
            await driver.on("dialog:Sign out of this computer?")
            await driver.choose("out")
            await driver.on("sign-in")
            assert vault.get(api.origin) is None
        else:
            raise ValueError("Unknown desktop step")
        report(command, pictures.frames)
        if command in ("revoked", "logout"):
            return


async def window():
    """Child only. Use the real app loop with software decoding and SDL input."""
    origin, ca, player, name, action, home, real = json.loads(sys.stdin.readline())
    assert origin.startswith("https://localhost:") and os.environ["DBUS_SESSION_BUS_ADDRESS"]
    assert home == os.environ["HOME"] == os.environ["XDG_RUNTIME_DIR"]
    assert os.environ["XDG_DATA_HOME"] == home + "/data"
    assert os.environ["DISPLAY"].startswith(":") and os.environ["LIBGL_ALWAYS_SOFTWARE"] == "1"
    environment()
    root = store.folder()
    with only(root):
        if action == "pair":
            store.Settings(origin=origin, fps=60, codec="av1", decoder="cpu", fullscreen=False).save(root)
        settings = store.Settings.load(root)
        assert settings.origin == origin
        vault = store.SecretService()
        prior = vault.get(origin)
        assert bool(prior) == (action == "return")
        server = SimpleNamespace(origin=origin, ca=ca)
        async with running(server, root, vault, **asdict(settings)) as driver:
            if action == "removed":
                await driver.on("sign-in")
                assert not driver.app.api and vault.get(origin) is None
                report("forgotten")
                return
            if action == "pair":
                await driver.on("sign-in")
                await driver.choose("stay")
                await driver.choose("go")
                await driver.on("pair")
                await driver.choose("open")
                await driver.until(lambda: driver.opened)
                assert driver.opened == [origin + "/account"]
                # Check the actual text supplied to the pairing page's painter.
                # The expected code arrives over private stdin, never stdout.
                canvas = Mock(width=1280)
                driver.app.ui.view.paint(canvas)
                shown = [call.args[2] for call in canvas.text.call_args_list]
                report("confirm")
                expected = (await asyncio.to_thread(sys.stdin.readline)).strip()
                assert [text for text in shown if device_grants.CODE.fullmatch(text)] == [expected]
                report("matched")
            await driver.until(lambda: driver.page == "library", 30)
            api = driver.app.api
            assert api.me["player"] == player and api.me["scope"] == "play" and api.me["remembered"]
            assert [game.key for _, game, _ in driver.app.games()] == [GAME]
            assert prior != api.device.refresh == vault.get(origin)
            report("library")
            if action == "return":
                await playback(driver, vault, name, real)


class Desktop:
    """One player's browser, private home and current desktop process."""

    def __init__(self, stack, folder, name, real):
        self.stack, self.name, self.real = stack, name, real
        self.home = folder / name
        self.profile = folder / (name + "-browser")

    async def expect(self, event):
        async with asyncio.timeout(90 if event == "play" else 35):
            reply = (await self.process.stdout.readline()).split()
        if len(reply) != 2 or reply[0] != event.encode() or not reply[1].isdigit():
            raise RuntimeError("Unexpected desktop state")
        return int(reply[1])

    async def step(self, command):
        self.process.stdin.write(command.encode() + b"\n")
        await self.process.stdin.drain()
        return await self.expect(command)

    @asynccontextmanager
    async def open(self, action):
        args = [
            self.stack.origin,
            str(self.stack.ca),
            self.player,
            self.name,
            action,
            str(self.home),
            self.real,
        ]
        async with keyring_fixture.client(self.home, __file__, window=True) as process:
            self.process = process
            process.stdin.write(json.dumps(args).encode() + b"\n")
            await process.stdin.drain()
            yield

    async def enroll(self, pw, cleanup):
        ctx, self.page = await browser.profile(pw, self.profile)
        cleanup.push_async_callback(ctx.close)
        code = self.stack.invite([GAME], name=self.name.title())
        await browser.redeem(self.page, self.stack, code, self.name)
        await browser.library_ready(self.page, self.stack)
        self.player = await self.page.evaluate(
            "async () => (await (await fetch('/account/session')).json()).player"
        )
        assert self.stack.accounts.user(self.player).label == self.name.title()
        async with self.open("pair"):
            await self.expect("confirm")
            # The test provider and the test server live in this process.
            # Enter the sole outstanding code here instead of reading pixels.
            assert len(self.stack.codes) == 1
            code = self.stack.codes.pop()
            self.process.stdin.write(code.encode() + b"\n")
            await self.process.stdin.drain()
            await self.expect("matched")
            await self.page.goto(self.stack.origin + "/account")
            await expect(self.page.locator("#name")).to_have_text(self.name.title())
            await self.page.locator("#pairCode").fill(code)
            await self.page.locator("#review").click()
            await expect(self.page.locator("#compareCode")).to_have_text(code)
            await expect(self.page.locator("#access")).to_contain_text(self.name.title())
            await self.page.locator("#approve").click()
            await expect(self.page.locator("#status")).to_contain_text("Approved")
            await self.expect("library")
        assert len(self.stack.accounts.devices(self.player)) == 2

    async def reopen(self, cleanup):
        await self.page.reload()
        await expect(self.page.locator("#name")).to_have_text(self.name.title())
        await expect(self.page.locator("#devices li")).to_have_count(2)
        await cleanup.enter_async_context(self.open("return"))
        await self.expect("library")
        self.vm = self.stack.standby(self.player, GAME)

    async def remove(self):
        row = self.page.locator("#devices li").filter(has_text="Virtax desktop")
        start = time.monotonic()
        await row.get_by_role("button").click()
        await self.step("revoked")
        duration = round(1000 * (time.monotonic() - start))
        await expect(row).to_have_count(0)
        async with asyncio.timeout(15):
            assert await self.process.wait() == 0
        async with self.open("removed"):
            await self.expect("forgotten")
        return duration


def input_only(desktop, key, *, released=False):
    """Test pictures lack a HUD. Check what reached the simulated guest instead."""
    room, _ = desktop.stack.rooms[desktop.player, GAME]
    keys = [event[1:3] for event in room.machine.inputs if event[0] == "key"]
    assert [key, True] in keys and all(k == key for k, down in keys if down)
    if released:
        assert keys[-1] == [key, False]


async def journey(stack, *, headroom=None):
    real = headroom is not None
    with tempfile.TemporaryDirectory(prefix="vx-desktops-") as folder:
        async with async_playwright() as pw, AsyncExitStack() as cleanup:
            alice, bob = [Desktop(stack, Path(folder), name, real) for name in ("alice", "bob")]
            for app in (alice, bob):
                await app.enroll(pw, cleanup)
            assert alice.player != bob.player
            await stack.stop()
            await stack.start()
            for app in (alice, bob):
                await app.reopen(cleanup)
            assert len(stack.provider.issued) == 2 and not stack.codes
            # The browser and desktop setup takes time. Check again before
            # admitting the first guest and sample the host between starts.
            if real:
                vm_demo.check_idle()
                await headroom()
                vm_demo.check_idle()
            await alice.step("play")
            if real:
                await headroom()
            await bob.step("play")
            sid = bob.vm.state()["session"]["sid"]
            assert alice.vm.state()["session"]["sid"] != sid
            for app in (alice, bob):
                state = app.vm.state()
                assert state["phase"] == "playing" and state["player"] == app.player
                if real:
                    assert state["session"]["machine"]["start"].startswith("Fresh boot")
            for command in ("down", "steady", "renew"):
                await asyncio.gather(alice.step(command), bob.step(command))
            if not real:
                input_only(alice, "KeyA")
                input_only(bob, "KeyD")
            before = await bob.step("steady")
            duration = await alice.remove()
            after = await bob.step("count")
            assert after > before and alice.vm.state()["phase"] == "paused"
            await bob.step("steady")
            await bob.step("up")
            await bob.step("renew")
            if not real:
                input_only(bob, "KeyD", released=True)
            state = bob.vm.state()
            assert state["session"]["sid"] == sid and state["phase"] == "playing"
            await bob.step("logout")
            assert not stack.codes and len(stack.provider.issued) == 2
            assert all(len(stack.accounts.devices(app.player)) == 1 for app in (alice, bob))
            return {
                "real_vms": real,
                "provider_signins": 2,
                "os_keyrings": 2,
                "trusted_returns": 2,
                "removed_to_signin_ms": duration,
                "peer_draws_during_removal_and_restart": after - before,
                "same_peer_session": True,
                "opposite_inputs": True,
                "forgotten_on_restart": True,
                "peer_logout": True,
            }


async def offline():
    async with asyncio.timeout(210):
        mode = protocol.Mode("av1", 1080, 60, "balanced")
        frames = await fixtures.video(mode, 2, card=True)
        with cancel_on_termination():
            async with fixture.library(
                [p[5:] for p in frames], interval=5, max_vms_per_player=1, max_vms=2
            ) as stack:
                return await journey(stack)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--window", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not __debug__ or sys.platform != "linux":
        parser.error("Use Linux with assertions enabled.")
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    try:
        if args.window:
            asyncio.run(window())
        else:
            result = asyncio.run(offline())
            print(json.dumps({"clean": True, **result}))
    except (Exception, asyncio.CancelledError) as exc:
        # Playwright and network errors can contain private addresses or codes.
        if not args.window:
            print(json.dumps({"error": type(exc).__name__}))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
