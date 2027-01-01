"""Play one built-in VM game from Chromium, sharing one discovery through the library.

Uses an isolated library and this checkout's own shared starts, which must be
empty. Everything it creates is removed again.
"""

import argparse
import asyncio
import json
import os
from pathlib import Path

from playwright.async_api import expect

from tools.launcher import flight_shared, range_shared
from tools.launcher.library import read, write
from tools.launcher.range_community_test import Aim
from tools.launcher.shader_bench import discard, turn
from tools.launcher.vm_demo import wait_for
from tools.launcher.vm_test import library

STORES = {"slipstream": flight_shared.STORE, "range": range_shared.STORE}
SIZE = {"width": 1456, "height": 864}


async def fly(page):
    """Hold boost until the sky changes."""
    await expect(page.locator("#course")).to_have_attribute("aria-valuenow", "0")
    await page.locator("#fly").click()
    await page.keyboard.down("Space")
    await page.wait_for_timeout(7000)


async def shoot(page):
    """Hit three targets with the ordinary free mouse."""
    aim = Aim()
    moves = [aim.step() for _ in range(3)]
    # Start where the whole path stays inside the picture.
    x, y = (
        size / 2 - (max(path) + min(path)) / 2
        for size, path in zip(
            SIZE.values(), ([sum(m[i] for m in moves[:n]) for n in range(4)] for i in (0, 1)), strict=True
        )
    )
    await page.mouse.move(x, y)
    for dx, dy in moves:
        x, y = x + dx, y + dy
        await page.mouse.move(x, y, steps=12)
        await page.wait_for_timeout(100)
        await page.mouse.click(x, y)
        await page.wait_for_timeout(500)
    await page.wait_for_timeout(500)


async def play(game, shared, shot=None):
    async with library([game]) as (browser, url, units):
        vm = units[game]
        write(vm.config, {**read(vm.config), "virtax_shared_shaders": shared})
        page = await browser.new_page(viewport=SIZE)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        await page.goto(url)
        await page.locator("#vmTab").click()
        await page.locator(f'.game[data-id="{game}"] .card').click()
        await expect(page.locator("#stats")).to_contain_text("fps", timeout=210000)
        await (fly if game == "slipstream" else shoot)(page)
        if shot:
            await page.screenshot(path=shot)
        session = vm.state()["session"]
        await vm.end(session["sid"], release=True)
        await wait_for(vm, "off", 60)
        if errors:
            raise RuntimeError(errors[0])
        return {"shared": shared, "start": session["machine"]["start"]}


async def check(args):
    store = STORES[args.game]
    if store.root.exists():
        raise RuntimeError("This checkout already has shared starts. Use a separate checkout.")
    rows = []

    async def step(work):
        rows.append(await work)
        print(json.dumps(rows[-1]), flush=True)
        return rows[-1]

    def shot(name):
        return args.shots / f"{args.game}-{name}.png" if args.shots else None

    try:
        off = await step(play(args.game, "off", shot("off")))
        if "shared" in off["start"] or store.root.exists():
            raise RuntimeError("Sharing is not off by default")
        await step(play(args.game, "use"))
        if store.root.exists() and store.pending()[0]:
            raise RuntimeError("A player who only uses shared starts contributed")
        await step(play(args.game, "contribute", shot("first")))
        if store.pending()[0] != 1:
            raise RuntimeError("The library did not record the discovery")
        built = await step(store.build())
        if built["effects"] != [store.variants[0]]:
            raise RuntimeError("Unexpected shared start")
        later = await step(play(args.game, "use", shot("later")))
        if not later["start"].endswith("1 shared shader"):
            raise RuntimeError("The next player did not get the shared start")
    finally:
        discard(store.root)


async def run(args):
    # About a minute and a half in total, or three minutes for Vector Range.
    with turn(args.lock):
        await check(args)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--game", choices=STORES, default="slipstream")
    parser.add_argument("--lock", type=Path, help="An existing lock file shared with other GPU trials")
    parser.add_argument("--shots", type=Path, help="Save pictures of the running game in this folder")
    args = parser.parse_args()
    os.umask(0o077)
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
