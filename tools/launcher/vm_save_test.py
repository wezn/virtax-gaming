"""One bounded real Slipstream round trip using only a disposable player and library.

Run on an idle, prepared host. The longer matrix includes the real encoder timeout.
The baseline mode can run from a pre-save checkout to measure in-memory resume.
"""

import argparse
import asyncio
import errno
import json
import os
import secrets
import signal
import sys
import tempfile
import time
from contextlib import asynccontextmanager, contextmanager, nullcontext
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiohttp import web
from playwright.async_api import async_playwright, expect

from tools.launcher import accounts_fixture as fx
from tools.launcher import accounts_test as accounts
from tools.launcher import capacity_host, identity, players, server, vm_demo
from tools.launcher.library import write
from tools.launcher.vm_idle_test import encoder_group, encoders

GAME = "slipstream"
# Collect only Slipstream HUD numbers and times. Retain no picture, input or URL.
CLOCK = """{
  let started, first, codec
  if (window.VideoDecoder) {
    const configure = VideoDecoder.prototype.configure
    VideoDecoder.prototype.configure = function(options) {
      codec = options.codec.split('.')[0]
      return configure.call(this, options)
    }
  }
  const packets = new Map(), Base = WebSocket
  window.WebSocket = class extends Base {
    constructor(...args) {
      super(...args)
      this.addEventListener('message', ({data}) => {
        if (!(data instanceof ArrayBuffer)) return
        const v = new DataView(data)
        if (v.getUint8(0) !== 8) return
        if (packets.size > 128) packets.clear()
        packets.set(v.getUint32(1, true), {
          mask:v.getUint32(9,true), ms:v.getUint32(13,true),
          gates:v.getUint8(17), boost:!!(v.getUint8(19) & 16)
        })
      })
    }
  }
  document.addEventListener('click', event => {
    if (!event.target.closest('.card,#resume,#loadFlight,#confirmAction')) return
    started = performance.now()
    first = window.flightTiming = null
    packets.clear()
  }, true)
  const draw = CanvasRenderingContext2D.prototype.drawImage
  CanvasRenderingContext2D.prototype.drawImage = function(frame, ...args) {
    const value = draw.call(this, frame, ...args)
    if (!started || this.canvas !== document.querySelector('#screen canvas') || !(frame instanceof VideoFrame)) return value
    const hud = packets.get(frame.timestamp)
    if (!hud) {
      window.flightTiming = {missingHud:true}
      started = null
      return value
    }
    packets.delete(frame.timestamp)
    const elapsed = Math.round(10 * (performance.now() - started)) / 10
    const press = down => document.dispatchEvent(new KeyboardEvent(down ? 'keydown' : 'keyup',
      {code:'Space', key:' ', bubbles:true, cancelable:true}))
    if (!first) {
      first = {...hud, codec, height:frame.displayHeight, picture_ms:elapsed}
      press(true)
    } else if (hud.boost && !first.control_ms) {
      first.control_ms = elapsed
      press(false)
    } else if (first.control_ms && !hud.boost) {
      window.flightTiming = first
      started = null
    }
    return value
  }
}"""


async def released(vm):
    async with asyncio.timeout(30):
        while vm.directory.exists():  # noqa: ASYNC110
            await asyncio.sleep(0.05)


@contextmanager
def cancel_on_termination():
    # Unlike a demo unit, a synthetic account VM outlives the player
    # server. Unwind the test and close it before releasing the host lock.
    loop = asyncio.get_running_loop()
    previous = signal.getsignal(signal.SIGTERM)
    loop.add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    try:
        yield
    finally:
        loop.remove_signal_handler(signal.SIGTERM)
        signal.signal(signal.SIGTERM, previous)


@asynccontextmanager
async def library(baseline, *, h264=False):
    vm_demo.check_idle()
    # Baseline mode can run against older fixtures that sweep real player units.
    with (
        cancel_on_termination(),
        tempfile.TemporaryDirectory() as tmp,
        patch.object(players, "release_orphans", AsyncMock()),
    ):
        stack = fx.Stack(Path(tmp) / "s", max_vms=1)
        write(
            stack.config, {"apps": [], "virtax_slipstream": True, "virtax_slipstream_saves": not baseline}
        )
        stack.settings = replace(stack.settings, yield_to_owner=True)
        stack.capacity = players.Capacity(stack.settings)
        machines = {}

        def standby(player, game):
            assert game == GAME
            if player not in machines:
                machine = players.PlayerStandby(player, game, stack.capacity, config=stack.config)
                if machine.directory.exists():
                    raise RuntimeError("The test identity is already in use")
                machines[player] = machine
            return machines[player]

        stack.standby = standby
        await stack.start_provider()
        await stack.start()
        try:
            async with async_playwright() as pw:
                browser = await pw.chromium.launch()
                try:

                    async def device(*, invite=None):
                        page = await browser.new_page(ignore_https_errors=True)
                        await page.add_init_script(CLOCK)
                        if h264:
                            # Simulate only AV1 being unavailable. The browser
                            # must still decode every real H.264 picture.
                            await page.add_init_script("""
                              const supports = VideoDecoder.isConfigSupported.bind(VideoDecoder)
                              VideoDecoder.isConfigSupported = options => options.codec.startsWith('av01')
                                ? Promise.resolve({supported:false}) : supports(options)
                            """)
                        if invite:
                            await accounts.redeem(page, stack, invite, "alice")
                        else:
                            await page.goto(stack.origin + "/signin")
                            await page.locator("#start").click()
                            await accounts.provider_sign_in(page, "alice")
                        await accounts.library_ready(page, stack)
                        return page

                    page = await device(invite=stack.invite([GAME]))
                    player = stack.accounts.users()[0]["id"]
                    assert identity.check(player) and set(machines) == {player}
                    yield stack, page, machines[player], device
                finally:
                    await browser.close()
        finally:
            try:
                await stack.close()
            finally:
                for vm in machines.values():
                    if vm.directory.exists():
                        await vm_demo.release(vm)
                        await released(vm)


async def refresh(page):
    await page.reload()
    await expect(page.locator(".account")).to_be_visible()
    await expect(page.locator("#notice")).to_be_hidden()


async def timing(page, expected=None):
    async with asyncio.timeout(30):
        while not (result := await page.evaluate("window.flightTiming")):
            await page.wait_for_timeout(20)
    assert not result.get("missingHud"), "Could not verify the painted flight"
    assert result["control_ms"] > result["picture_ms"] and not result["boost"]
    assert result["codec"] in ("av01", "avc1") and result["height"] == 1080
    if expected:
        from tools.launcher.flight_save import FLIGHT

        x, y, z, _, _, _, _, gates, hits, mask, elapsed, _ = FLIGHT.unpack(expected)
        assert (result["mask"], result["ms"], result["gates"]) == (mask, int(1000 * elapsed), gates)
        await expect(page.locator("#fly")).to_be_hidden()
        # The host verified the complete guest receipt before sending any video.
        result.update(x=x, y=y, z=z, hits=hits)
    return result


async def export(vm):
    state = vm.state()
    assert state["phase"] == "paused" and state["park"]
    return await vm.request(
        "export", {"sid": state["session"]["sid"], "park": state["park"], "build": state["saveBuild"]}
    )


async def pause(page, vm):
    await page.locator("#leave").click()
    await vm_demo.wait_for(vm, "paused")
    await expect(page.locator("#sessionState")).to_have_text("Paused in your VM")


async def resume(page, vm, expected):
    await page.locator("#resume").click()
    result = await timing(page, expected)
    assert vm.state()["phase"] == "playing"
    return result


async def serve_test_library():
    """Open only the fixture's database and existing VM. Never start or sweep units."""
    folder, port, issuer, owner, directory = json.loads(sys.stdin.buffer.readline())
    root, origin = Path(folder), f"https://localhost:{port}"
    tls = root / "tls"
    settings = fx.Settings(origin, issuer, fx.CLIENT, fx.SECRET, str(tls / "ca.pem"))
    provider = fx.Provider(
        issuer, fx.CLIENT, settings.redirect_uri, client_secret=fx.SECRET, ca_file=settings.ca_file
    )
    if not (root / "accounts.sqlite3").is_file() or not (root / "library.json").is_file():
        raise ValueError("Expected an existing test library")
    accounts_db = fx.Accounts(root / "accounts.sqlite3", players=root / "players")
    if [row["id"] for row in accounts_db.users()] != [identity.check(owner)]:
        raise ValueError("Expected one test player")

    def standby(player, game):
        if player != owner or game != GAME:
            raise ValueError("Unexpected test VM")
        vm = players.PlayerStandby(player, game, capacity=None, config=root / "library.json")
        vm.directory = Path(directory)
        vm.socket = vm.directory / "game.sock"
        vm.enable = vm.request = AsyncMock(side_effect=ValueError("Only reconnect is available"))
        return vm

    app = players.application(
        settings,
        accounts_db,
        provider,
        standby=standby,
        config=root / "library.json",
        units=lambda: [],
        stop=AsyncMock(),
    )
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        context = fx.server_context(tls / "server.pem", tls / "server.key")
        await web.TCPSite(runner, "127.0.0.1", port, ssl_context=context, reuse_address=True).start()
        print("ready", flush=True)
        await asyncio.to_thread(sys.stdin.buffer.read, 1)
    finally:
        await runner.cleanup()


@asynccontextmanager
async def disposable_server(stack, vm):
    """The provider, browser, VM service and hardware lock stay with the parent."""
    child = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "tools.launcher.vm_save_test",
        "--test-server",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        args = [str(stack.folder), stack.port, stack.issuer, vm.player, str(vm.directory)]
        child.stdin.write(json.dumps(args).encode() + b"\n")
        await child.stdin.drain()
        if await asyncio.wait_for(child.stdout.readline(), 8) != b"ready\n":
            raise RuntimeError("The disposable player server did not start")
        yield
    finally:
        if child.returncode is None:
            child.kill()
        await child.wait()
    assert child.returncode == -signal.SIGKILL


async def matrix(stack, page, vm, device, report, initial):
    sid = vm.state()["session"]["sid"]
    await stack.stop()
    async with disposable_server(stack, vm):
        await refresh(page)
        assert await export(vm) == initial
        report["library_restart"] = await resume(page, vm, initial)
    # Abrupt loss during play. No browser disconnect command or orderly HTTP shutdown.
    await vm_demo.wait_for(vm, "paused")
    recovered = await export(vm)
    assert vm.state()["session"]["sid"] == sid and recovered[-16:] == initial[-16:]
    await stack.start()
    await refresh(page)
    assert await export(vm) == recovered
    report["process_loss"] = await resume(page, vm, recovered)
    # Lose the viewer abruptly during play, without choosing Library first.
    await refresh(page)
    await vm_demo.wait_for(vm, "paused")
    refreshed = await export(vm)
    assert refreshed[-16:] == initial[-16:]
    report["live_refresh"] = await resume(page, vm, refreshed)
    other = await device()
    await expect(other.locator("#resume")).to_have_text("Move here")
    await other.locator("#resume").click()
    # Observe the frozen state between the two viewers (local IPC only).
    observed = []
    bridge = server.bridge

    async def moving(*args, **kwargs):
        observed.append(await export(vm))
        await bridge(*args, **kwargs)

    with patch.object(server, "bridge", moving):
        await other.locator("#confirmAction").click()
        await asyncio.wait_for(vm_demo.wait_for(vm, "playing"), 8)
        async with asyncio.timeout(10):
            while not observed:  # noqa: ASYNC110
                await asyncio.sleep(0.02)
        assert len(observed) == 1 and observed[0][-16:] == initial[-16:]
        report["move"] = await timing(other, observed[0])
    await expect(page.locator("#player")).to_be_hidden()
    group = await encoder_group(vm)
    active = encoders(group)
    await other.locator("#leave").click()
    await vm_demo.wait_for(vm, "paused")
    started = time.monotonic()
    pending = await export(vm)
    async with asyncio.timeout(80):
        while not (spare := encoders(group)) or active & spare:
            assert vm.state()["phase"] == "paused"
            await asyncio.sleep(0.1)
        while encoders(group):
            assert vm.state()["phase"] == "paused"
            await asyncio.sleep(0.2)
    report["encoder_s"] = round(time.monotonic() - started, 2)
    assert report["encoder_s"] >= 59 and await export(vm) == pending
    report["cold_encoder"] = await resume(other, vm, pending)
    assert vm.state()["session"]["sid"] == sid
    await pause(other, vm)
    await other.close()
    await refresh(page)


async def save_and_release(page, vm, expected):
    release = page.locator("#releaseFlight")
    confirm = page.locator("#confirmAction")
    assert vm.state()["keep"] and vm.saves.describe()["status"] == "empty"
    await release.click()
    await expect(page.locator("#confirmTitle")).to_contain_text("Slipstream")
    await expect(page.locator("#confirm p")).to_contain_text("Keep ready will turn off.")
    await page.keyboard.press("Escape")
    await expect(page.locator("#confirm")).to_be_hidden()
    await expect(release).to_be_focused()
    assert await export(vm) == expected
    # Only the synthetic account's filesystem error is simulated. Test
    # the real VM still owns the same paused flight after the refusal.
    with patch.object(type(vm.saves), "save", side_effect=OSError(errno.ENOSPC, "test")):
        await release.click()
        await confirm.click()
        await expect(page.locator("#recovery")).to_be_visible()
    assert await export(vm) == expected and vm.saves.describe()["status"] == "empty"
    await page.locator("#dismissRecovery").click()
    await release.click()
    start = time.monotonic()
    await confirm.click()
    await released(vm)
    return round((time.monotonic() - start) * 1000, 1)


def damage_newer_test_copy(stack, slot, revision, expected):
    """Add a synthetic generation. Preserve the verified guest record untouched."""
    from tools.launcher.flight_save import RECORD

    folder = slot.storage / "saves"
    if (
        slot.storage != stack.accounts.players / slot.player
        or not folder.resolve().is_relative_to(stack.folder.resolve())
        or slot.load(revision) != expected
    ):
        raise ValueError("Expected the disposable player's verified save")
    (original,) = folder.iterdir()
    newer = slot.save(expected[:-16] + secrets.token_bytes(16), revision)
    # Only the newly created test generation is eligible for damage.
    (target,) = set(folder.iterdir()) - {original}
    with slot._folder(write=True) as directory:
        fd = os.open(target.name, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "r+b") as file:
            _, token, _, digest = RECORD.unpack(file.read(RECORD.size + 1))
            if token.hex() != newer or os.fstat(fd).st_nlink != 1:
                raise ValueError("Unexpected test generation")
            file.seek(RECORD.size - 1)
            file.write(bytes([digest[-1] ^ 1]))
            file.flush()
            os.fsync(fd)
    assert slot.describe()["status"] == "backup" and slot.load(revision) == expected
    return newer


async def competing_restores(stack, page, vm, device, revision, expected):
    stale = damage_newer_test_copy(stack, vm.saves, revision, expected)
    ticket = vm.state()["ticket"]
    try:
        await vm.claim(ticket, 60, load=stale)
    except ValueError:
        pass
    else:
        raise AssertionError("The damaged revision claimed a VM")
    assert vm.state()["phase"] == "ready" and vm.state()["ticket"] == ticket
    pages = page, await device()
    await asyncio.gather(*(refresh(p) for p in pages))
    for p in pages:
        await expect(p.locator("#flightSlot")).to_contain_text("One copy is damaged")
        await expect(p.locator("#loadFlight")).to_be_visible()
    # Read the guest receipt between claim and first attachment. Exactly one
    # websocket may reach this point, even when both clients have the ticket.
    receipts = []
    bridge = server.bridge

    async def connecting(*args, **kwargs):
        receipts.append(await export(vm))
        await bridge(*args, **kwargs)

    with patch.object(server, "bridge", connecting):
        await asyncio.gather(*(p.locator("#loadFlight").click() for p in pages))
        async with asyncio.timeout(15):
            while True:
                painted = await asyncio.gather(*(p.evaluate("!!window.flightTiming") for p in pages))
                if any(painted):
                    break
                await page.wait_for_timeout(20)
        assert sum(painted) == 1
        winner, other = pages[painted.index(True)], pages[painted.index(False)]
        await expect(other.locator("#player")).to_be_hidden()
        await expect(other.locator("#resume")).to_have_text("Move here")
        assert receipts == [expected] and vm.state()["phase"] == "playing"
        assert not await other.evaluate("!!window.flightTiming")
        return winner


async def run(*, baseline=False, extended=False, preload=False, h264=False, release=False, race=False):
    preload = preload or race
    report = {"baseline": baseline}
    async with library(baseline, h264=h264) as (stack, page, vm, device):
        await page.locator("#vmTab").click()
        card = page.locator(".game[data-id=slipstream] .card")
        if release:
            await page.locator(".game[data-id=slipstream] .standby").click()
            await vm_demo.wait_for(vm, "ready", seconds=35)
        await card.click()
        report["new"] = await timing(page)
        session = vm.state()["session"]
        report["fps"] = session["fps"]
        report["private_boot"] = (session.get("machine") or {}).get("privateBoot", False)
        assert report["new"]["gates"] == report["new"]["ms"] == 0
        await expect(page.locator("#hits")).to_have_text("1")
        await page.keyboard.down("ArrowRight")
        await page.wait_for_timeout(100)
        await page.keyboard.up("ArrowRight")
        await pause(page, vm)
        first = None if baseline else await export(vm)
        sid = vm.state()["session"]["sid"]
        await refresh(page)
        report["refresh"] = await resume(page, vm, first)
        assert report["refresh"]["mask"] == 1 and vm.state()["session"]["sid"] == sid
        await pause(page, vm)
        if extended:
            await matrix(stack, page, vm, device, report, await export(vm))
        group = (await encoder_group(vm)).parent
        usage = capacity_host.group_usage(group)
        report["paused_mib"] = {
            k: v for k, v in usage.items() if k in ("anon_mib", "tmpfs_mib", "charged_mib")
        }
        if not baseline:
            from tools.launcher.flight_save import FLIGHT

            expected = await export(vm)
            assert expected[-16:] == first[-16:]
            x, y, z, _, _, _, _, gates, hits, mask, _, _ = FLIGHT.unpack(expected)
            assert hits >= 1 and gates >= 1 and x != 0 and z >= 55
            report["saved"] = {"x": x, "y": y, "z": z, "gates": gates, "hits": hits, "mask": mask}
            if release:
                report["release_ms"] = await save_and_release(page, vm, expected)
            else:
                await page.locator("#saveFlight").click()
            await expect(page.locator("#flightSlot")).to_contain_text("Saved flight")
            if not release:
                await expect(page.locator("#saveFlight")).to_be_focused()
            revision = vm.saves.describe()["revision"]
            assert vm.saves.load(revision) == expected
            report["stored_bytes"] = sum(f.stat().st_size for f in (vm.saves.storage / "saves").iterdir())
        if not release:
            # Stop only our synthetic unit, after confirming its owner and ticket.
            state = vm.state()
            if (
                state.get("player") != vm.player
                or state["phase"] != "paused"
                or state["session"]["sid"] != sid
            ):
                raise RuntimeError("The test session changed")
            status = await server.run("systemctl", "--user", "stop", vm.unit + ".service")
            assert not status
            await released(vm)
        assert not group.exists()
        await refresh(page)
        if baseline or preload:
            await page.locator("#vmTab").click()
        if preload:
            standby = page.locator(".game[data-id=slipstream] .standby")
            started = time.monotonic()
            await standby.click()
            await vm_demo.wait_for(vm, "ready", seconds=35)
            report["preload_ms"] = round((time.monotonic() - started) * 1000, 1)
            await expect(standby).to_have_attribute("aria-pressed", "true")
        if baseline:
            await card.click()
            report["replacement"] = await timing(page)
            assert report["replacement"]["gates"] == report["replacement"]["ms"] == 0
        else:
            if race:
                page = await competing_restores(stack, page, vm, device, revision, expected)
            else:
                await page.locator("#loadFlight").click()
            report["restore"] = await timing(page, expected)
            session = vm.state()["session"]
            report["restore_private_boot"] = (session.get("machine") or {}).get("privateBoot", False)
            assert session["sid"] != sid
            await pause(page, vm)
            current = await export(vm)
            assert current[-16:] == expected[-16:] and FLIGHT.unpack(current)[2] > z
            assert vm.saves.load(revision) == expected
            report["marker_match"] = True
            if race:
                await page.locator("#saveFlight").click()
                await page.locator("#confirmAction").click()
                await expect(page.locator("#flightSlot")).to_contain_text("Saved flight")
                info = vm.saves.describe()
                assert info["status"] == "saved" and info["revision"] != revision
                assert vm.saves.load(info["revision"]) == current
                report.update(single_winner=True, backup_repaired=True)
            if extended:
                await page.locator("#now .end").click()
                if preload:
                    # Require the service to exit even after a Keep ready claim.
                    await page.locator("#keepNext input").uncheck()
                await page.locator("#confirmAction").click()
                await released(vm)
                await expect(page.locator("#loadFlight")).to_be_visible()
                await page.locator("#vmTab").click()
                await card.click()
                opening = await timing(page)
                assert opening["ms"] == opening["mask"] == opening["gates"] == 0
                await expect(page.locator("#hits")).to_have_text("1")
                await pause(page, vm)
                assert (await export(vm))[-16:] != expected[-16:]
                assert vm.saves.load(revision) == expected
                report["independent_after_end"] = True
        if h264:
            assert (
                report["new"]["codec"]
                == report["replacement" if baseline else "restore"]["codec"]
                == "avc1"
            )
    print(json.dumps(report), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", type=Path, help="existing coordination file on a shared GPU host")
    parser.add_argument("--preload", action="store_true", help="prepare the replacement before clicking")
    parser.add_argument("--h264", action="store_true", help="simulate a browser without AV1 support")
    parser.add_argument("--test-server", action="store_true", help=argparse.SUPPRESS)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--baseline", action="store_true")
    mode.add_argument("--matrix", action="store_true")
    mode.add_argument("--release", action="store_true", help="test Save and release with Keep ready on")
    mode.add_argument("--race", action="store_true", help="race two browsers for a verified backup")
    args = parser.parse_args()
    os.umask(0o077)
    if args.test_server:
        asyncio.run(serve_test_library())
        raise SystemExit
    with capacity_host.exclusive(args.lock) if args.lock else nullcontext():
        vm_demo.check_idle()
        active, total = capacity_host.cpu()
        time.sleep(1)
        host, _ = capacity_host.host_sample()
        busy, ticks = capacity_host.cpu()
        host["cpu_pct"] = 100 * (busy - active) / max(1, ticks - total)
        capacity_host.check(host, idle=True)
        trial = run(
            baseline=args.baseline,
            extended=args.matrix,
            preload=args.preload,
            h264=args.h264,
            release=args.release,
            race=args.race,
        )
        asyncio.run(asyncio.wait_for(trial, 180))
        vm_demo.check_idle()
