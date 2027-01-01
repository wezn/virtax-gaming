"""Play Slipstream twice from Chromium, sharing one discovery through the library.

Uses an isolated library and this checkout's own shared starts, which must be
empty. Everything it creates is removed again.
"""

import argparse
import asyncio
import json
import os
from pathlib import Path

from playwright.async_api import expect

from tools.launcher.flight_shared import STORE
from tools.launcher.library import read, write
from tools.launcher.shader_bench import discard, turn
from tools.launcher.vm_demo import wait_for
from tools.launcher.vm_test import library


async def play(shared, seconds, shot=None):
    """Hold boost from the start, as a player does, then end the game."""
    async with library(["slipstream"]) as (browser, url, units):
        vm = units["slipstream"]
        write(vm.config, {**read(vm.config), "virtax_shared_shaders": shared})
        page = await browser.new_page(viewport={"width": 1456, "height": 864})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        await page.goto(url)
        await page.locator("#vmTab").click()
        await page.locator('.game[data-id="slipstream"] .card').click()
        await expect(page.locator("#stats")).to_contain_text("fps", timeout=60000)
        await expect(page.locator("#course")).to_have_attribute("aria-valuenow", "0")
        await page.locator("#fly").click()
        await page.keyboard.down("Space")
        await page.wait_for_timeout(seconds * 1000)
        if shot:
            await page.screenshot(path=shot)
        gates = int(await page.locator("#course").get_attribute("aria-valuenow"))
        await page.keyboard.up("Space")
        session = vm.state()["session"]
        await vm.end(session["sid"], release=True)
        await wait_for(vm, "off", 60)
        if errors:
            raise RuntimeError(errors[0])
        return {"shared": shared, "start": session["machine"]["start"], "gates": gates}


async def check(args):
    if STORE.root.exists():
        raise RuntimeError("This checkout already has shared starts. Use a separate checkout.")
    rows = []

    async def step(work):
        rows.append(await work)
        print(json.dumps(rows[-1]), flush=True)
        return rows[-1]

    def shot(name):
        return args.shots / f"{name}.png" if args.shots else None

    try:
        off = await step(play("off", 7, shot("off")))
        if "shared" in off["start"] or STORE.root.exists():
            raise RuntimeError("Sharing is not off by default")
        await step(play("use", 7))
        if STORE.root.exists() and STORE.pending()[0]:
            raise RuntimeError("A player who only uses shared starts contributed")
        await step(play("contribute", 7, shot("first")))
        if STORE.pending()[0] != 1:
            raise RuntimeError("The library did not record the discovery")
        built = await step(STORE.build())
        if built["effects"] != ["aurora"]:
            raise RuntimeError("Unexpected shared start")
        later = await step(play("use", 7, shot("later")))
        if not later["start"].endswith("1 shared shader"):
            raise RuntimeError("The next player did not get the shared start")
    finally:
        discard(STORE.root)


async def run(args):
    # About a minute and a half in total.
    with turn(args.lock):
        await check(args)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", type=Path, help="An existing lock file shared with other GPU trials")
    parser.add_argument("--shots", type=Path, help="Save pictures of the running game in this folder")
    args = parser.parse_args()
    os.umask(0o077)
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
