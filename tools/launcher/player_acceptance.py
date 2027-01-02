"""Bounded GB10 acceptance exercises. All accounts and the identity provider are synthetic."""

import argparse
import asyncio
import json
import logging
import os
import secrets
import sys
import tempfile
import time
from contextlib import AsyncExitStack, asynccontextmanager, redirect_stdout
from io import StringIO
from pathlib import Path

from aiohttp import WSMsgType
from playwright.async_api import async_playwright, expect

from clients.native import access, protocol
from clients.native.desktop import pairing
from tools.launcher import accounts_fixture as fx
from tools.launcher import accounts_test as browser
from tools.launcher import (
    admission,
    capacity_host,
    flight_cache,
    flight_save,
    flight_shared,
    flight_vm,
    identity,
    player_cleanup,
    player_profile,
    player_trial,
    players,
    vm_demo,
    vm_service,
)
from tools.launcher import vm_save_test as saves
from tools.launcher.library import RUNTIME, write
from tools.launcher.local_files import directory

FLIGHT = "slipstream"
RANGE = "range"
VIDEO = {"fps": 60, "codec": "av1", "quality": "balanced"}
BUILDERS = ("prepare-checkpoint", "prepare-shaders")


def check(condition, reason):
    # Use fixed diagnostics only. Never include a URL, token, input or profile.
    if not condition:
        raise RuntimeError(reason)


def elapsed(t):
    return round(1000 * (time.monotonic() - t))


async def headroom():
    start, total = capacity_host.cpu()
    await asyncio.sleep(0.5)
    sample, _ = await asyncio.to_thread(capacity_host.host_sample)
    end, final = capacity_host.cpu()
    sample["cpu_pct"] = 100 * (end - start) / max(1, final - total)
    capacity_host.check(sample, admit=True)


def pair(game, *extra, simulated=False, native=False):
    return player_trial.library(
        game,
        *extra,
        max_vms=2,
        virtax_slipstream_saves=game == FLIGHT,
        native_pairing=native,
        player_launcher=player_profile.NAME if simulated else "off",
        # Stress the override on a host that shares its clean shader starts.
        virtax_shared_shaders="contribute" if native else "off",
    )


def profile_record(vm):
    check(not vm.directory.exists(), "expected a released unit")
    with directory(vm.profile.storage / "profiles") as folder:
        return player_profile.validate_files(folder, vm.player)


async def private_signin(client, name, game, *, invite=None):
    if invite is None:
        invite = client.stack.invite([game], name=name.title())
    status, _ = await client.sign_in(name, invite=invite)
    check(status == 302, "provider sign-in")
    me = await (await client.refresh()).json()
    status, library = await client.library()
    check(status == 200 and set(library["standby"]) == {game} and me["name"] == name.title(), "grant")
    return client.stack.standby(me["player"], game)


async def reserve(client, vm):
    started = time.monotonic()
    status, _ = await client.api("standby", {"id": vm.game, "enabled": True, "keep": False, **VIDEO})
    check(status == 200, "admission")
    await vm_demo.wait_for(vm, "ready", 75)
    check(vm.state().get("player") == vm.player, "VM owner")
    return elapsed(started)


class Viewer:
    """A wire client with frame receipts, separate control observations and PCM counters."""

    def __init__(self, ws, sid, game):
        self.ws, self.sid = ws, sid
        self.stream = protocol.Stream(protocol.Mode(height=1080, **VIDEO), flight=game == FLIGHT)
        self.frames = self.audio = self.controls = self.serial = 0
        self.changed = asyncio.Event()
        self.task = asyncio.create_task(self.receive())

    async def receive(self):
        try:
            while True:
                message = await self.ws.receive()
                if message.type == WSMsgType.CLOSE:
                    return message.data
                check(message.type == WSMsgType.BINARY, "stream ended")
                packet = self.stream.parse(message.data, time.monotonic_ns())
                if isinstance(packet, protocol.Picture):
                    if hud := packet.flight:
                        self.serial, self.controls = hud.ack, hud.controls & 63
                    await self.ws.send_json(packet.ack())
                    self.frames += 1
                elif isinstance(packet, protocol.Sound):
                    check(not packet.opus, "expected PCM")
                    self.audio += int(any(packet.data))
                self.changed.set()
        finally:
            self.changed.set()

    async def until(self, condition, seconds=8):
        async with asyncio.timeout(seconds):
            while not condition():
                if self.task.done():
                    self.task.result()
                    raise RuntimeError("stream closed")
                self.changed.clear()
                await self.changed.wait()

    async def more(self, count=10):
        before = self.frames
        await self.until(lambda: self.frames >= before + count)

    async def lost(self, code=None):
        async with asyncio.timeout(5):
            actual = await self.task
        if code is not None:
            check(actual == code, "wrong stream close")
        return actual

    async def close(self):
        await self.ws.close()
        await asyncio.gather(self.task, return_exceptions=True)

    async def key(self, key, down, serial, mask):
        await self.ws.send_json(["key", key, down, serial])
        await self.until(lambda: self.serial == serial)
        check(self.controls == mask, "input mismatch")


async def connect(cleanup, client, vm, **resume):
    ws = await client.stream("ready")
    cleanup.push_async_callback(ws.close)
    command = resume or {"id": vm.game, "ticket": vm.state()["ticket"], "height": 1080}
    await ws.send_json({**VIDEO, **command})
    message = await ws.receive(timeout=10)
    check(message.type == WSMsgType.TEXT, "claim failed")
    current = message.json()["session"]
    check(current["app"] == vm.game and vm.state()["session"]["sid"] == current["sid"], "unexpected VM")
    viewer = Viewer(ws, current["sid"], vm.game)
    cleanup.push_async_callback(viewer.close)
    await viewer.more()
    return viewer


async def desktop_client(cleanup, client, vm):
    """Exercise the desktop's actual pairing and gateway. Keep every secret in memory."""
    stack = client.stack

    async def approve(code):
        check(code.page == stack.origin + "/account", "wrong verification origin")
        request = {"code": code.user_code}
        details = await client.post("/account/pair", request)
        check(details.status == 200, "code review")
        review = await details.json()
        check(review["remember"] is True and review["scope"] == "play", "scope")
        if "access_until" in review:
            check(review["access_until"] > stack.clock(), "expired player")
        check((await client.post("/account/pair", {**request, "approve": True})).status == 200, "consent")

    async with asyncio.TaskGroup() as group:
        device = await pairing.pair(
            stack.origin,
            lambda code: group.create_task(approve(code)),
            ca=stack.ca,
            remember=True,
        )
    # Restart with only the refresh token. Do not open a workstation keyring.
    restarted = pairing.Device(stack.origin, device.refresh, ca=stack.ca)
    api = await cleanup.enter_async_context(access.Gateway(device=restarted, ca=stack.ca, keep=True))
    check(
        api.me["scope"] == "play"
        and api.me["player"] == vm.player
        and api.me["remembered"]
        and restarted.refresh != device.refresh
        and restarted.token != device.token,
        "restart",
    )
    return api


async def selected(api):
    games = await api.games(**VIDEO)
    check(list(games) == [FLIGHT], "wrong native catalog")
    return games[FLIGHT]


async def attach(cleanup, api, game, *, move=False):
    command = await api.prepare(game, confirm=lambda: move)
    check(("moveFrom" in command) == move, "unexpected transfer")
    ws, current = await cleanup.enter_async_context(api.attach(game, command))
    viewer = Viewer(ws, current.sid, game.key)
    cleanup.push_async_callback(viewer.close)
    await viewer.more()
    return viewer


async def reject(api, game, command, code=4004):
    try:
        async with api.attach(game, command):
            raise RuntimeError("accepted an invalid attachment")
    except access.Disconnected as exc:
        check(exc.code == code, "unexpected stream close")


async def renew(api, player):
    used, previous = api.device.token, api.device.refresh
    await api.device.renew(used)
    check(
        api.device.token != used
        and api.device.refresh != previous
        and api.me["player"] == player
        and (await selected(api)).entry["phase"] == "playing",
        "live renewal",
    )


async def signed_in(stack, cleanup, game):
    alice = await cleanup.enter_async_context(fx.Browser(stack))
    bob = await cleanup.enter_async_context(fx.Browser(stack))
    a = await private_signin(alice, "alice", game)
    b = await private_signin(bob, "bob", game)
    check(a.player != b.player and a.directory != b.directory, "shared VM")
    return alice, bob, a, b


async def two_clients(stack, cleanup, game):
    alice, bob, a, b = await signed_in(stack, cleanup, game)
    a_ms = await reserve(alice, a)
    await headroom()
    b_ms = await reserve(bob, b)
    check(a.state()["ticket"] != b.state()["ticket"], "shared ticket")
    return alice, bob, a, b, [a_ms, b_ms]


async def hit(shooter, peer):
    sounds, silence = shooter.audio, peer.audio
    for command in (
        ["key", "KeyR", True],
        ["key", "KeyR", False],
        ["button", 0, True],
        ["button", 0, False],
    ):
        await shooter.ws.send_json(command)
    await shooter.until(lambda: shooter.audio >= sounds + 2)
    await asyncio.gather(shooter.more(30), peer.more(30))
    check(peer.audio == silence, "sound on other screen")
    return shooter.audio - sounds


async def audio():
    async with pair(RANGE) as stack, AsyncExitStack() as cleanup:
        alice, bob, a, b, times = await two_clients(stack, cleanup, RANGE)
        first = await connect(cleanup, alice, a)
        second = await connect(cleanup, bob, b)
        await asyncio.gather(first.more(45), second.more(45))
        check(first.audio == second.audio == 0, "unexpected sound before input")
        counts = [await hit(first, second), await hit(second, first)]
        check((await alice.post("/account/signout", {})).status == 200, "signout")
        await first.lost(4401)
        await second.more(30)
        check(b.state()["session"]["sid"] == second.sid, "peer interrupted")
        return {"ready_ms": times, "audible_packets": counts, "other_audible": [0, 0], "logout_peer": True}


async def save_paused(client, vm, sid):
    """Save through the player route and compare it with the paused guest's exact export."""
    await vm_demo.wait_for(vm, "paused")
    expected = await saves.export(vm)
    command = {"sid": sid, "park": vm.state()["park"], "revision": ""}
    status, result = await client.api("save", command)
    check(status == 200, "in-place save")
    progress = result["standby"][FLIGHT]["progress"]
    check(progress["status"] == "saved" and vm.saves.load(progress["revision"]) == expected, "saved flight")
    return progress["revision"], expected


class TrialOperator:
    """Run the operator commands against this disposable store and unit registry only."""

    def __init__(self, stack):
        self.stack = stack
        self.settings = stack.folder / "trial-settings.json"
        write(
            self.settings,
            {
                "enabled": True,
                "origin": stack.origin,
                "provider": {"issuer": stack.issuer, "client_id": fx.CLIENT},
            },
        )

    def command(self, *args):
        stack = self.stack
        output = StringIO()
        # The CLI can return private player and device IDs. Keep them off the report.
        try:
            with redirect_stdout(output):
                players.admin(
                    list(args),
                    accounts=stack.accounts,
                    config=stack.config,
                    settings_path=self.settings,
                    units=stack.units,
                    stop=stack.stop_unit,
                    reservations=stack.capacity.count,
                )
        except SystemExit as exc:
            raise RuntimeError("operator command failed") from exc
        return output.getvalue()

    async def join(self, cleanup, name):
        client = await cleanup.enter_async_context(fx.Browser(self.stack))
        path = self.stack.folder / f"{name}.invite"
        self.command(
            "invite",
            "--label",
            name.title(),
            "--game",
            FLIGHT,
            "--hours",
            "1",
            "--access-hours",
            "2",
            "--max-vms",
            "1",
            "--output",
            str(path),
        )
        check(path.stat().st_mode & 0o777 == 0o600, "invitation permissions")
        address, code = path.read_text().strip().split("#")
        path.unlink()
        check(address == self.stack.origin + "/invite" and code, "invite output")
        vm = await private_signin(client, name, FLIGHT, invite=code)
        return client, vm

    async def replace_grant(self, client, vm):
        """The existing browser must pick up both changes without a new sign-in."""
        for game in (RANGE, FLIGHT):
            await asyncio.to_thread(self.command, "grant", vm.player, "--game", game)
            status, state = await client.library()
            check(status == 200 and set(state["standby"]) == {game}, "stale grant")
            if game == RANGE:
                request = {"id": FLIGHT, "enabled": True, **VIDEO}
                status, _ = await client.api("standby", request)
                check(status == 400 and not vm.directory.exists(), "withdrawn game started")

    async def lost_start(self, cleanup, alice, a):
        """Hold the admission lock until the app is queued, then remove that app."""
        app = await desktop_client(cleanup, alice, a)
        game = await selected(app)
        rows = json.loads(self.command("devices", a.player))
        (lost,) = [row["id"] for row in rows if row["name"].startswith("Virtax desktop")]
        self.command("quota", a.player, "--max-vms", "0")
        start = {"id": FLIGHT, "enabled": True, "keep": False, **VIDEO}
        check((await alice.api("standby", start))[0] == 409, "zero quota admitted")
        self.command("quota", a.player, "--inherit")
        gate = self.stack.capacity.lock = fx.WaitingLock()

        async def try_app():
            try:
                await app.prepare(game)
            except access.SignedOut:
                check(app.device.lost, "removed device renewed")
            else:
                raise RuntimeError("removed device started a VM")

        async with asyncio.TaskGroup() as tasks:
            async with gate:
                tasks.create_task(try_app())
                await asyncio.wait_for(gate.waiting.wait(), 5)
                self.command("remove-device", a.player, lost)
        check(not a.directory.exists() and (await alice.library())[0] == 200, "unexpected reservation")


async def operator():
    async with pair(FLIGHT, RANGE, simulated=True, native=True) as stack, AsyncExitStack() as cleanup:
        host = TrialOperator(stack)
        alice, a = await host.join(cleanup, "alice")
        bob, b = await host.join(cleanup, "bob")
        check(a.player != b.player and a.directory != b.directory, "shared VM")
        await reserve(bob, b)
        peer = await connect(cleanup, bob, b)
        await peer.key("KeyD", True, 1, 2)
        await host.replace_grant(alice, a)
        await host.lost_start(cleanup, alice, a)
        await peer.more()
        await headroom()
        await reserve(alice, a)
        own = await connect(cleanup, alice, a)
        await own.key("KeyA", True, 2, 1)
        check(peer.controls == 2 and own.controls == 1, "input overlap")
        host.command("expire", a.player, "--hours", "1")
        before, at = peer.frames, time.monotonic()
        stack.offset += 3601  # Advance only the disposable account service clock.
        await own.lost(4401)
        closed_ms = elapsed(at)
        check((await alice.library())[0] == 401, "expired account")
        await saves.released(a)
        released_ms = elapsed(at)
        check(profile_record(a).launches == 1, "expired profile lost")
        await asyncio.to_thread(host.command, "revoke", a.player)
        # Retrying after a lost operator response must leave the peer live.
        await asyncio.to_thread(host.command, "revoke", a.player)
        preview = json.loads(host.command("purge", a.player))
        check(not preview["removed"] and preview["player"] == a.player and preview["files"] == 3, "preview")
        removed = json.loads(host.command("purge", a.player, "--confirm", a.player))
        check(removed["removed"] and not a.profile.storage.exists(), "confirmed removal")
        users = json.loads(host.command("list"))
        check([x["id"] for x in users["players"]] == [b.player], "wrong account survived")
        check([x["user"] for x in users["invites"]] == [b.player], "wrong invitation survived")
        await peer.key("KeyD", False, 3, 0)
        await peer.more(30)
        check(b.state()["session"]["sid"] == peer.sid and (await bob.library())[0] == 200, "peer lost")
        return {
            "grant_replaced": True,
            "quota_refused": True,
            "queued_app_removed": True,
            "test_clock_advanced_seconds": 3601,
            "expiry_disconnect_ms": closed_ms,
            "expiry_release_ms": released_ms,
            "revoke_retried": True,
            "purged_one": True,
            "peer_frames_after_deadline": peer.frames - before,
        }


async def devices():
    async with pair(FLIGHT, simulated=True, native=True) as stack, AsyncExitStack() as cleanup:
        alice, bob, a, b, times = await two_clients(stack, cleanup, FLIGHT)
        app, other = await asyncio.gather(
            desktop_client(cleanup, alice, a), desktop_client(cleanup, bob, b)
        )
        for api, foreign in ((app, b), (other, a)):
            command = {"id": FLIGHT, "ticket": foreign.state()["ticket"], "height": 1080}
            await reject(api, await selected(api), command)
        check(a.state()["phase"] == b.state()["phase"] == "ready", "cross-player claim")
        await app.favorite(FLIGHT, True)
        check((await other.library())["favorites"] == [], "cross-player favorite")
        # Bob has a real save on disk before Alice loses her device. Keep
        # his resumed stream running throughout her withdrawal and purge.
        start = await connect(cleanup, bob, b)
        await start.key("KeyD", True, 1, 2)
        await start.more()
        await start.close()
        bob_revision, bob_save = await save_paused(bob, b, start.sid)
        original = await connect(cleanup, alice, a)
        peer = await attach(cleanup, other, await selected(other))
        check(peer.sid == start.sid, "failed to resume peer")
        check(original.sid != peer.sid, "session overlap")
        await asyncio.gather(original.key("KeyA", True, 11, 1), peer.key("KeyD", True, 22, 2))
        await asyncio.gather(original.more(), peer.more())
        check(original.controls == 1 and peer.controls == 2, "crossed controls")
        own, theirs = await asyncio.gather(selected(app), selected(other))
        # Neither client may use the other player's live session and viewer lease.
        await reject(app, own, {"sid": peer.sid, "moveFrom": theirs.entry["viewer"]})
        await reject(other, theirs, {"sid": original.sid, "moveFrom": own.entry["viewer"]})
        await reject(app, own, {"sid": original.sid, "moveFrom": "0" * 16})
        await reject(app, own, {"sid": original.sid}, code=4009)
        await asyncio.gather(original.more(), peer.more())
        desktop = await attach(cleanup, app, own, move=True)
        await original.lost(4010)
        check(desktop.sid == original.sid and desktop.controls == 0 and peer.controls == 2, "move")
        await desktop.key("Space", True, 33, 16)
        await peer.more()
        check(peer.controls == 2 and peer.serial == 22, "peer input changed")
        await renew(app, a.player)
        await desktop.more()
        rows = (await (await alice.get("/account/devices")).json())["devices"]
        (target,) = [row for row in rows if row["name"].startswith("Virtax desktop")]
        t = time.monotonic()
        result = await alice.post("/account/devices/remove", {"id": target["id"]})
        check(result.status == 200, "remove device")
        await desktop.lost(4401)
        lost_ms = elapsed(t)
        try:
            # The real gateway tries one refresh after the 401.
            await app.library()
        except access.SignedOut:
            check(app.device.lost, "refresh still valid")
        else:
            raise RuntimeError("device survived")
        alice_revision, alice_save = await save_paused(alice, a, original.sid)
        check(alice_revision != bob_revision and alice_save[-16:] != bob_save[-16:], "save overlap")
        _, library = await alice.library()
        last = library["standby"][FLIGHT]["session"]["lastViewer"]
        back = await connect(cleanup, alice, a, sid=original.sid, lastViewer=last)
        await peer.more()
        # Simulate loss of this VM service by stopping only the registered trial unit.
        await stack.stop_unit(a.unit)
        await back.lost()
        await peer.key("KeyD", False, 44, 0)
        await peer.more()
        before = peer.frames
        stack.accounts.revoke_user(a.player)
        async with asyncio.timeout(12):
            while a.player in stack.app[players.TENANTS]:  # noqa: ASYNC110
                await asyncio.sleep(0.05)
        preview = player_cleanup.purge(stack.accounts, a.player, reservations=stack.units)
        check(
            not preview["removed"] and preview["files"] == 4 and a.saves.load(alice_revision) == alice_save,
            "purge preview",
        )
        removed = player_cleanup.purge(stack.accounts, a.player, reservations=stack.units, confirm=a.player)
        check(
            removed["removed"]
            and not a.profile.storage.exists()
            and removed["files"] == preview["files"]
            and [user["id"] for user in stack.accounts.users()] == [b.player]
            and [invite["user"] for invite in stack.accounts.invites()] == [b.player],
            "purge",
        )
        check((await alice.library())[0] == 401, "revoked login")
        await renew(other, b.player)
        await peer.key("Space", True, 55, 16)
        await peer.more(30)
        check(peer.sid == b.state()["session"]["sid"] and b.state()["phase"] == "playing", "peer lost")
        await peer.close()
        await vm_demo.wait_for(b, "paused")
        await b.end(peer.sid, release=True)
        await saves.released(b)
        check(
            profile_record(b).launches == 1
            and stack.accounts.user(b.player)
            and b.saves.load(bob_revision) == bob_save,
            "peer account, profile or saved flight lost",
        )
        return {
            "ready_ms": times,
            "cross_tickets_refused": 2,
            "separate_controls": True,
            "cross_moves_refused": 2,
            "stale_and_unconfirmed_refused": True,
            "own_move": True,
            "restarted_and_renewed": 2,
            "removal_ms": lost_ms,
            "guest_service_stopped": True,
            "purged_one": True,
            "peer_save_unchanged": True,
            "peer_frames_during_cleanup": peer.frames - before,
        }


@asynccontextmanager
async def local_service(stack, vm):
    """Own this one guest handle without opening a control API or discovering a live worker."""
    check(
        vm is stack.standby(vm.player, FLIGHT)
        and vm.profile
        and vm.saves
        and vm.directory == RUNTIME / identity.unit(vm.player, FLIGHT)
        and not vm.directory.exists(),
        "expected an unstarted trial flight",
    )
    original = vm.directory, vm.socket
    # Use the same host reservation as vm_service.run. Keep the test service's
    # socket and state inside this fixture, outside systemd's runtime tree.
    with (
        tempfile.TemporaryDirectory(dir=stack.vms) as folder,
        admission.reserve(RUNTIME, admission.configured(), keep=False) as admitted,
    ):
        check(admitted, "no spare VM slot")
        machine = flight_vm.FlightMachine(keep=False, profile=vm.profile, save_build=vm.saves.build)
        directory = Path(folder) / vm.unit
        directory.mkdir(mode=0o700)
        room = vm_service.VMService(
            directory,
            secrets.token_hex(8),
            machine,
            game=FLIGHT,
            player=vm.player,
            keep=False,
            settings=VIDEO.copy(),
        )
        task = None
        try:
            async with vm.capacity.admit(vm.player, FLIGHT):
                vm.directory, vm.socket = directory, directory / "game.sock"
                task = asyncio.create_task(room.serve(admitted))
                await vm_demo.wait_for(vm, "ready", 60)
            yield machine
        finally:
            try:
                if task is not None:
                    room.stop()
                    await task
            finally:
                vm.directory, vm.socket = original


async def lose_guest(machine, vm):
    engine = machine.engine
    check(machine.profile is vm.profile and machine.profile.player == vm.player, "wrong guest profile")
    check(machine.vm and engine.machines == {machine.vm} and not engine.points, "wrong trial worker")
    net = await engine.validate_ownership()
    check(net and net["internet"] is False and vm.state()["phase"] == "playing", "guest changed")
    await engine.api(f"machines/{machine.vm}/force-stop", {})


async def failure():
    async with pair(FLIGHT, simulated=True) as stack, AsyncExitStack() as cleanup:
        alice, bob, a, b = await signed_in(stack, cleanup, FLIGHT)
        await reserve(bob, b)
        peer = await connect(cleanup, bob, b)
        await peer.key("KeyD", True, 10, 2)
        await headroom()
        async with local_service(stack, a) as machine:
            own = await connect(cleanup, alice, a)
            await own.key("KeyA", True, 11, 1)
            initial = machine.profile.current
            before = peer.frames
            await lose_guest(machine, a)
            await own.lost()
            await peer.key("KeyD", False, 12, 0)
            await peer.more(30)
        check(profile_record(a) == initial and initial.launches == 1, "damaged profile")
        await headroom()
        ready = await reserve(alice, a)
        replacement = await connect(cleanup, alice, a)
        check(replacement.sid != own.sid, "dead session reused")
        await replacement.key("Space", True, 13, 16)
        await peer.key("KeyA", True, 14, 1)
        await peer.more()
        check(b.state()["session"]["sid"] == peer.sid and peer.controls == 1, "peer interrupted")
        await replacement.close()
        await vm_demo.wait_for(a, "paused")
        await a.end(replacement.sid, release=True)
        await saves.released(a)
        recovered = profile_record(a)
        check(recovered.launches == 2 and recovered.marker == initial.marker, "lost account")
        return {
            "guest_stopped_during_play": True,
            "peer_frames_through_recovery": peer.frames - before,
            "peer_input_before_and_after": True,
            "profile_recovered": True,
            "replacement_ready_ms": ready,
        }


async def trusted(pw, stack, label, cleanup):
    folder = stack.folder / label
    ctx, page = await browser.profile(pw, folder)
    try:
        await browser.redeem(page, stack, stack.invite([FLIGHT], name=label.title()), label)
        await browser.library_ready(page, stack)
    finally:
        await ctx.close()
    ctx, page = await browser.profile(pw, folder)
    cleanup.push_async_callback(ctx.close)
    await page.add_init_script(saves.CLOCK)
    await page.goto(stack.origin)
    await browser.library_ready(page, stack)
    who = await page.evaluate("async () => (await (await fetch('/account/session')).json()).player")
    vm = stack.standby(who, FLIGHT)
    check(vm.player == who and stack.accounts.user(who).label == label.title(), "trusted browser")
    await page.locator("#vmTab").click()
    return page, vm


async def preload(page, vm):
    start = time.monotonic()
    await page.locator(".game[data-id=slipstream] .standby").click()
    await vm_demo.wait_for(vm, "ready", 60)
    check(vm.state()["player"] == vm.player and vm.saves, "wrong VM or no save support")
    return elapsed(start)


async def play(page):
    await page.locator(".game[data-id=slipstream] .card").click()
    timing = await saves.timing(page)
    check(timing["ms"] == 0 and timing["codec"] == "av01", "opening")
    await expect(page.locator("#hits")).to_have_text("1", timeout=8000)
    return [timing["picture_ms"], timing["control_ms"]]


async def save(page, vm):
    await saves.pause(page, vm)
    expected = await saves.export(vm)
    await page.locator("#releaseFlight").click()
    await page.locator("#confirmAction").click()
    await saves.released(vm)
    await expect(page.locator("#flightSlot")).to_contain_text("Saved flight")
    revision = vm.saves.describe()["revision"]
    check(vm.saves.load(revision) == expected, "save readback")
    return expected, revision


async def restored_flight(page, vm, expected):
    await page.locator("#loadFlight").click()
    restored = await saves.timing(page, expected)
    await saves.pause(page, vm)
    check((await saves.export(vm))[-16:] == expected[-16:], "wrong flight after restore")
    await vm.end(vm.state()["session"]["sid"], release=True)
    await saves.released(vm)
    return restored["picture_ms"]


async def saved_grant(stack, alice, a, bob, b, revision, expected):
    """Withdraw and restore one saved game while the other browser keeps flying."""
    host = TrialOperator(stack)
    original = b.state()["session"]["sid"]
    cards = alice.locator("#games .game")
    boost = bob.locator("#speed.boost")
    await expect(alice.locator("#loadFlight")).to_be_visible()
    await expect(boost).to_have_count(0)
    for game in (RANGE, FLIGHT):
        await asyncio.to_thread(host.command, "grant", a.player, "--game", game)
        await alice.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        await expect(cards).to_have_attribute("data-id", game, timeout=8000)
        if game == RANGE:
            await expect(alice.locator("#flightProgress")).to_be_hidden()
            try:
                a.saves.load(revision)
            except PermissionError:
                pass
            else:
                raise RuntimeError("withdrawn flight still readable")
            await bob.keyboard.down("Space")
            await expect(boost).to_have_count(1)
        else:
            await expect(alice.locator("#loadFlight")).to_be_visible()
            await expect(cards.locator(".favorite")).to_have_attribute("aria-pressed", "true")
            check(a.saves.load(revision) == expected, "changed flight after regrant")
            await bob.keyboard.up("Space")
            await expect(boost).to_have_count(0)
        peer = b.state()
        check(peer["phase"] == "playing" and peer["session"]["sid"] == original, "peer interrupted")


async def browsers(simulated):
    extra = (RANGE,) if simulated else ()
    async with (
        pair(FLIGHT, *extra, simulated=simulated) as stack,
        async_playwright() as pw,
        AsyncExitStack() as cleanup,
    ):
        alice, a = await trusted(pw, stack, "alice", cleanup)
        bob, b = await trusted(pw, stack, "bob", cleanup)
        check(
            a.player != b.player and a.directory != b.directory and len(stack.provider.issued) == 2,
            "identity",
        )
        await alice.locator(".game[data-id=slipstream] .favorite").click()
        await expect(alice.locator(".game[data-id=slipstream] .favorite")).to_have_attribute(
            "aria-pressed", "true"
        )
        await expect(bob.locator(".game[data-id=slipstream] .favorite")).to_have_attribute(
            "aria-pressed", "false"
        )
        times = [await preload(alice, a)]
        await headroom()
        times.append(await preload(bob, b))
        opening = await asyncio.gather(play(alice), play(bob))
        check(a.state()["phase"] == b.state()["phase"] == "playing", "concurrent play")
        check(a.state()["session"]["sid"] != b.state()["session"]["sid"], "shared game")
        starts = [vm.state()["session"]["machine"]["start"] for vm in (a, b)]
        if simulated:
            check(all(start.startswith("Fresh boot") for start in starts), "shared graphics start")
        await asyncio.gather(alice.keyboard.down("ArrowLeft"), bob.keyboard.down("ArrowRight"))
        await asyncio.sleep(0.55)
        await asyncio.gather(alice.keyboard.up("ArrowLeft"), bob.keyboard.up("ArrowRight"))
        if simulated:
            left, rev_a = await save(alice, a)
            await saved_grant(stack, alice, a, bob, b, rev_a, left)
            right, rev_b = await save(bob, b)
        else:
            (left, rev_a), (right, rev_b) = await asyncio.gather(save(alice, a), save(bob, b))
        check(flight_save.FLIGHT.unpack(left)[0] < 0 < flight_save.FLIGHT.unpack(right)[0], "steering")
        check(rev_a != rev_b and left[-16:] != right[-16:], "shared save")
        for vm, foreign in ((a, rev_b), (b, rev_a)):
            try:
                vm.saves.load(foreign)
            except ValueError:
                pass
            else:
                raise RuntimeError("cross-save revision accepted")
        if simulated:
            p, q = profile_record(a), profile_record(b)
            check(p.launches == q.launches == 1 and p.marker != q.marker, "shared launcher")
            check(all(r.marker not in data for r in (p, q) for data in (left, right)), "profile in save")
        # Both browsers retain their own cookie across a new service and
        # database connection. No extra trip to the test identity provider.
        await stack.stop()
        await stack.start()
        for page, favorite in ((alice, "true"), (bob, "false")):
            await saves.refresh(page)
            await page.locator("#vmTab").click()
            await expect(page.locator("#flightSlot")).to_contain_text("Saved flight")
            await expect(page.locator(".game[data-id=slipstream] .favorite")).to_have_attribute(
                "aria-pressed", favorite
            )
        check(len(stack.provider.issued) == 2, "lost trusted session")
        await headroom()
        first = await restored_flight(alice, a, left)
        if simulated:
            current = profile_record(a)
            check(
                current.launches == 2 and current.marker == p.marker and profile_record(b) == q,
                "wrong profile after restart",
            )
        await headroom()
        await preload(bob, b)
        ticket = b.state()["ticket"]
        try:
            await b.claim(ticket, 60, load=rev_a)
        except ValueError:
            check(b.state()["ticket"] == ticket and b.state()["phase"] == "ready", "consumed ticket")
        else:
            raise RuntimeError("accepted a foreign save during claim")
        second = await restored_flight(bob, b, right)
        if simulated:
            other = profile_record(b)
            check(
                other.launches == 2 and other.marker == q.marker and profile_record(a) == current,
                "profile changed on other player's restore",
            )
        return {
            "ready_ms": times,
            "checkpoint_starts": sum(start.startswith("Clean graphics checkpoint") for start in starts),
            "trusted_returns": 2,
            "simultaneous": True,
            "opening_and_control_ms": opening,
            "private_favorite": True,
            "opposite_inputs": True,
            "separate_saves": True,
            "server_restart": True,
            "cold_restore_ms": first,
            "preloaded_restore_ms": second,
            "foreign_save_refused": True,
            "profiles_checked": simulated,
            "saved_grant_checked": simulated,
        }


def builder_stamps():
    """Compare metadata only. No saved image, shader or guest content enters the report."""
    result = {}
    for root in (flight_cache.ROOT, flight_shared.STORE.root):
        if root.is_symlink():
            raise RuntimeError("unexpected builder directory")
        if root.exists():
            for path in [root, *root.rglob("*")]:
                row = path.lstat()
                result[path] = row.st_dev, row.st_ino, row.st_size, row.st_mtime_ns, row.st_ctime_ns
    return result


async def prepare(case):
    """Build clean inputs once, only in a disposable checkout with no prior generation."""
    game = Path.cwd() / ".build" / "slipstream"
    check(game.resolve() == game, "redirected game build")
    started = time.monotonic()
    with saves.cancel_on_termination():
        if case == "prepare-checkpoint":
            check(flight_cache.ROOT == game / "clean-start", "wrong checkpoint location")
            flight_cache.ROOT.mkdir(mode=0o700)
            await flight_cache.build()
            check(flight_cache.current(), "invalid prepared checkpoint")
        else:
            store = flight_shared.STORE
            check(store.root == game / "community", "wrong shader location")
            store.root.mkdir(mode=0o700)
            store.submit(1)
            ready = await store.build()
            check(
                ready and ready["effects"] == ["aurora"] and store.status()["waiting"] == [],
                "missing clean shader generation",
            )
    return {"builder_ms": elapsed(started)}


async def desktops():
    from unittest.mock import patch

    from tools.launcher import device_grants, player_desktops

    # Observe only the test server's short user codes, as in the offline fixture.
    codes = []
    generate = device_grants.Authorization.generate_user_code

    def issued(endpoint):
        codes.append(generate(endpoint))
        return codes[-1]

    async with pair(FLIGHT, simulated=True, native=True) as stack:
        stack.codes = codes
        with patch.object(device_grants.Authorization, "generate_user_code", issued):
            return await player_desktops.journey(stack, headroom=headroom)


async def exercise(case):
    async with asyncio.timeout(210):
        if case in BUILDERS:
            return await prepare(case)
        if case == "audio":
            return await audio()
        if case == "failure":
            return await failure()
        if case == "operator":
            return await operator()
        if case == "devices":
            return await devices()
        if case == "desktops":
            return await desktops()
        return await browsers(case == "profiles")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "case",
        choices=("ordinary", "profiles", "devices", "desktops", "operator", "audio", "failure", *BUILDERS),
    )
    parser.add_argument(
        "--lock", type=Path, required=True, help="existing shared hardware coordination file"
    )
    parser.add_argument("--wait", type=int, default=0, help="maximum lock wait in seconds")
    args = parser.parse_args(argv)
    if not 0 <= args.wait <= 300:
        parser.error("Use a lock wait from 0 to 300 seconds.")
    if not __debug__:
        parser.error("This exercise needs assertions enabled.")
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    try:
        with player_trial.hardware(args.lock, wait=args.wait) as load:
            protected = args.case in ("profiles", "devices", "desktops", "operator", "failure")
            if protected:
                before = builder_stamps()
            result = asyncio.run(exercise(args.case))
            if protected:
                check(builder_stamps() == before, "builder state changed")
                result["unchanged_builder_entries"] = len(before)
    except capacity_host.Refused as exc:
        print(json.dumps({"skipped": str(exc)}))
        return 2
    except Exception as exc:
        # Browser errors can contain the full private location.
        import traceback

        print(
            json.dumps(
                {
                    "case": args.case,
                    "error": type(exc).__name__,
                    "where": [[x.name, x.lineno] for x in traceback.extract_tb(exc.__traceback__)[-8:]],
                }
            )
        )
        return 1
    print(json.dumps({"case": args.case, "load": load, "clean": True, **result}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
