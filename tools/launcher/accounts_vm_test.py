"""Compare the owner's library with an invited player's on real Slipstream VMs.

Runs on a prepared GPU host (see VM-GAMES.md) with disposable catalogs, a local
OIDC test provider and test accounts. Rounds alternate the order of the two
paths. Each player round also checks the VM's identity contract, a second
player's capacity refusal and revocation during play.
"""

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

from playwright.async_api import async_playwright, expect

from tools.launcher import accounts_fixture as fx
from tools.launcher import accounts_test as at
from tools.launcher import capacity_host, player_trial, vm_demo, vm_test
from tools.launcher.vm_save_test import released

GAME = "slipstream"


def log(**kw):
    print(json.dumps(kw), flush=True)


async def play(page, vm):
    errors = []
    page.on("pageerror", lambda e: errors.append(type(e).__name__))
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
    units = {}
    try:
        async with vm_test.library([GAME]) as (browser, url, units):
            page = await browser.new_page(viewport={"width": 1366, "height": 790})
            await page.goto(url)
            await page.locator("#vmTab").click()
            return {"path": "owner bookmark", **(await play(page, units[GAME]))}
    finally:
        for vm in units.values():
            await released(vm)


async def player_round(pw):
    async with player_trial.library(GAME) as stack:
        context = None
        try:
            context = await pw.chromium.launch_persistent_context(
                str(stack.folder / "alice"),
                ignore_https_errors=True,
                viewport={"width": 1366, "height": 790},
            )
            page = context.pages[0] if context.pages else await context.new_page()
            await at.redeem(page, stack, stack.invite([GAME], name="Alice"), "alice")
            await at.library_ready(page, stack)
            uid = stack.accounts.users()[0]["id"]
            await page.locator("#vmTab").click()
            vm = stack.standby(uid, GAME)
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
            await released(vm)
            if (
                state.get("player") != uid
                or bstatus != 409
                or "in use" not in (bdata or {}).get("error", "")
                or blib["standby"][GAME]["phase"] != "off"
            ):
                raise RuntimeError("Identity or admission check failed")
            return {
                "path": "invited player (proxied)",
                **out,
                "state_player_matches": state.get("player") == uid,
                "bob_standby": [bstatus, (bdata or {}).get("error")],
                "bob_sees": blib["standby"][GAME]["phase"],
                "revoked_to_signin_ms": closed_ms,
                "unit_released_s": round(time.monotonic() - t1, 1),
                "unit_gone": not vm.directory.exists(),
            }
        finally:
            if context:
                await context.close()


async def trial(which):
    async with asyncio.timeout(240):
        if which == "owner":
            return await owner_round()
        async with async_playwright() as pw:
            return await player_round(pw)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, choices=range(1, 5), default=2)
    parser.add_argument("--path", choices=("owner", "player", "both"), default="both")
    parser.add_argument("--lock", type=Path, help="an existing flock file shared with other GPU trials")
    parser.add_argument("--wait", type=int, default=0, help="maximum lock wait per trial in seconds")
    args = parser.parse_args(argv)
    if not 0 <= args.wait <= 300:
        parser.error("Use a lock wait of 0 to 300 seconds.")
    os.umask(0o077)
    for i in range(args.rounds):
        order = ("owner", "player") if i % 2 == 0 else ("player", "owner")
        for which in order if args.path == "both" else [args.path]:
            try:
                with player_trial.hardware(args.lock, wait=args.wait) as load:
                    result = asyncio.run(trial(which))
                log(round=i, load=load, **result)
                if result["page_errors"]:
                    return 1
            except capacity_host.Refused as exc:
                log(skipped=str(exc))
                return 1
            except Exception as exc:
                # Browser exceptions can contain the complete private URL.
                log(round=i, path=which, error=type(exc).__name__)
                return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
