"""Compare the owner's library with an invited player's on real Slipstream VMs.

Runs on a prepared GPU host (see VM-GAMES.md) with disposable catalogs, a local
OIDC test provider and test accounts. Rounds alternate the order of the two
paths. Each player round also checks the VM's identity contract, a second
player's capacity refusal and revocation during play.
"""

import argparse
import asyncio
import fcntl
import json
import os
import sys
import tempfile
import time
from pathlib import Path

from playwright.async_api import async_playwright, expect

from tools.launcher import accounts_fixture as fx
from tools.launcher import accounts_test as at
from tools.launcher import server, vm_demo, vm_test
from tools.launcher.library import RUNTIME, write
from tools.launcher.players import Capacity, PlayerStandby, Settings

GAME = "slipstream"


def log(**kw):
    print(json.dumps(kw), flush=True)


async def play(page, vm):
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    card = page.locator(f'.game[data-id="{GAME}"]')
    await expect(card).to_be_visible(timeout=15000)
    t0 = time.monotonic()
    await card.locator(".standby").click()
    await vm_demo.wait_for(vm, "ready", 200)
    ready = round(time.monotonic() - t0, 2)
    t1 = time.monotonic()
    await card.locator(".card").click()
    await expect(page.locator("#stats")).to_contain_text("AV1", timeout=30000)
    start = round((time.monotonic() - t1) * 1000)
    await vm_test.flight(page)
    await expect(page.locator("#frameTime")).to_contain_text("ms")
    await asyncio.sleep(5)
    out = {
        "ready_s": ready,
        "click_to_stats_ms": start,
        "first_frame": await page.locator("#firstFrame").inner_text(),
        "flight_delay": await page.locator("#flightDelay").inner_text(),
        "rtt": await page.locator("#rtt").inner_text(),
        "frame_time": await page.locator("#frameTime").inner_text(),
        "stats": await page.locator("#stats").inner_text(),
        "page_errors": errors,
    }
    return out


async def owner_round():
    async with vm_test.library([GAME]) as (browser, url, units):
        page = await browser.new_page(viewport={"width": 1366, "height": 790})
        await page.goto(url)
        await page.locator("#vmTab").click()
        return {"path": "owner bookmark (main behaviour)", **(await play(page, units[GAME]))}


async def player_round(pw):
    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder)
        stack = fx.Stack(folder / "s", max_vms=1)
        write(stack.config, {"computer": "Trial host", "apps": [], "virtax_slipstream": True})
        stack.settings = Settings(stack.origin, stack.issuer, fx.CLIENT, fx.SECRET, str(stack.ca), 1, True)
        capacity = Capacity(stack.settings)  # real unit count and owner check
        stack.capacity = capacity
        stack.standby = lambda player, game: PlayerStandby(player, game, capacity, config=stack.config)
        await stack.start_provider()
        await stack.start()
        context = None
        try:
            context = await pw.chromium.launch_persistent_context(
                str(folder / "alice"), ignore_https_errors=True, viewport={"width": 1366, "height": 790}
            )
            page = context.pages[0] if context.pages else await context.new_page()
            await at.redeem(page, stack, stack.invite([GAME], name="Alice"), "alice")
            await at.library_ready(page, stack)
            uid = stack.accounts.users()[0]["id"]
            await page.locator("#vmTab").click()
            vm = PlayerStandby(uid, GAME, capacity, config=stack.config)
            out = await play(page, vm)
            state = json.loads((vm.directory / "state.json").read_text())
            async with fx.Browser(stack) as bob:
                await bob.sign_in("bob", invite=stack.invite([GAME], name="Bob"))
                bstatus, bdata = await bob.api("standby", {"id": GAME, "enabled": True})
                _, blib = await bob.library()
            t1 = time.monotonic()
            stack.accounts.revoke_user(uid)
            await page.wait_for_url(lambda u: "/signin" in u, timeout=15000)
            closed_ms = round((time.monotonic() - t1) * 1000)
            while (vm.directory / "state.json").exists() and time.monotonic() - t1 < 200:  # noqa: ASYNC110
                await asyncio.sleep(0.2)
            return {
                "path": "invited player (proxied)",
                **out,
                "state_player_matches": state.get("player") == uid,
                "bob_standby": [bstatus, (bdata or {}).get("error")],
                "bob_sees": blib["standby"][GAME]["phase"],
                "revoked_to_signin_ms": closed_ms,
                "unit_released_s": round(time.monotonic() - t1, 1),
                "unit_gone": not (vm.directory / "state.json").exists(),
            }
        finally:
            if context:
                await context.close()
            await stack.close()
            # Stop only this round's player unit, never another session's.
            for unit in stack.accounts.users():
                name = f"virtax-player-{unit['id']}-{GAME}"
                if (RUNTIME / name).exists():
                    await server.run(
                        "systemctl", "--user", "stop", f"virtax-player-{unit['id']}-{GAME}.service"
                    )


async def trials(rounds):
    failures = 0
    async with async_playwright() as pw:
        for i in range(rounds):
            order = ("owner", "player") if i % 2 == 0 else ("player", "owner")
            for which in order:
                vm_demo.check_idle()
                load = os.getloadavg()[0]
                if load > os.cpu_count() * 0.6:
                    log(skipped="host busy", load=load)
                    return 1
                try:
                    result = await (owner_round() if which == "owner" else player_round(pw))
                    log(round=i, load=round(load, 2), **result)
                except Exception as exc:
                    failures += 1
                    log(round=i, path=which, error=repr(exc)[:500])
    return failures


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=2)
    parser.add_argument("--lock", help="an existing flock file shared with other GPU trials")
    args = parser.parse_args()
    if not args.lock:
        return asyncio.run(trials(args.rounds))
    with open(args.lock, "a") as lock:
        # Share the host with other GPU trials. Hold the lock through cleanup.
        waited = time.time()
        fcntl.flock(lock, fcntl.LOCK_EX)
        log(lock_wait_s=round(time.time() - waited))
        try:
            return asyncio.run(trials(args.rounds))
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


if __name__ == "__main__":
    sys.exit(main())
