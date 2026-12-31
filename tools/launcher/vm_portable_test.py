"""Test an offline, host-selected Windows game in real throwaway Virtax VMs.

Uses only our cross-compiled DXVK fixture. Its startup fails if the requested
asset is missing, a neighbouring file is included or it sees a previous save.
"""

import asyncio
import shutil
import tempfile
from pathlib import Path

from playwright.async_api import expect

from tools import venus
from tools.launcher import vm_test
from tools.launcher.portable import Portable
from tools.launcher.portable_shaders import ShaderCache


async def play(page, machine, card):
    await card.locator(".card").click()
    await expect(page.locator("#stats")).to_contain_text("fps", timeout=15000)
    state = machine.state()["session"]
    assert state["portable"] and state["virtual"] and "2 shader hits" in state["machine"]["start"]
    await expect(page.locator("#controls")).to_be_hidden()
    await page.locator("#tune").click()
    await expect(page.locator("[name=mouse]")).to_have_value("auto")
    await page.locator("#quality .accent").click()
    await expect(page.locator("canvas")).to_be_focused()

    async def score(present):
        async with asyncio.timeout(5):
            while present != await page.evaluate(
                "document.querySelector('canvas').getContext('2d').getImageData(690,75,1,1).data[1]>160"
            ):
                await page.wait_for_timeout(40)

    await score(False)
    await page.locator("canvas").click()
    await score(True)
    # The game hides its cursor in play and shows it in the menu E opens.
    held, lock = page.locator("#player.locked"), page.locator("#lock")
    await lock.click()
    await expect(held).to_have_count(1)
    for _ in range(2):
        await page.keyboard.press("KeyE", delay=60)
        await expect(held).to_have_count(0)
        await page.keyboard.press("KeyE", delay=60)
        await expect(held).to_have_count(1)
    await page.keyboard.press("KeyE", delay=60)
    await expect(held).to_have_count(0)
    await lock.click()
    await expect(lock).to_have_attribute("aria-pressed", "false")
    await page.keyboard.press("KeyE", delay=60)
    await page.wait_for_timeout(300)
    await expect(held).to_have_count(0)
    print("Mouse lock followed the Windows game's menu")
    await page.locator("#metrics").click()
    await expect(page.locator("#responseTest")).to_be_hidden()
    if not await page.locator("#vmSource").is_visible():
        await page.locator("#vmInfo summary").click()
    await expect(page.locator("#vmSource")).to_contain_text("2 shader hits")
    print("Windows VM prepared in", state["preparationMs"], "ms, verified shader reuse and input")
    await page.keyboard.press("Escape")


async def check(spec, root, path):
    async with vm_test.library(["range"], windows=[spec]) as (browser, url, units):
        page = await browser.new_page(viewport={"width": 1432, "height": 865})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        await page.goto(url)
        await page.locator("#vmTab").click()
        assert str(root) not in await page.content()
        machine, other = units["win-local"], units["range"]
        card = page.locator(".game[data-id=win-local]")
        # This also tests two independent graphics workers preparing at once.
        await page.locator(".game[data-id=range] .standby").click()
        await expect(page.locator(".game[data-id=range] .standby")).to_have_attribute(
            "aria-pressed", "true"
        )
        await card.locator(".standby").click()
        await vm_test.wait_for(machine, "ready", 240)
        await vm_test.wait_for(other, "ready", 150)
        assert path.is_file()
        cache_stamp = path.stat().st_mtime_ns
        other_ticket = other.state()["ticket"]
        first = machine.state()["ticket"]
        await play(page, machine, card)
        await page.locator("#player .end").click()
        await page.locator("#confirm .danger").click()
        await expect(page.locator("#shell")).to_be_visible()
        await vm_test.wait_for(machine, "ready", 80)
        assert machine.state()["ticket"] != first
        await play(page, machine, card)
        # Close the Windows app itself. The supervisor should release the
        # play slot and the next browser session must have a new identity.
        await page.keyboard.press("Alt+F4")
        await expect(page.locator("#shell")).to_be_visible(timeout=18000)
        await expect(page.locator("#now")).to_be_hidden()
        assert other.state()["ticket"] == other_ticket and not other.state()["session"]
        assert path.stat().st_mtime_ns == cache_stamp
        assert not any((root / "Assets/Saves").iterdir())
        assert not errors, errors


async def run():
    source = venus.LAB / "portable-check.exe"
    if not source.is_file():
        raise RuntimeError("Run bash tools/windows/venus-build.sh first")
    with tempfile.TemporaryDirectory(prefix="offline-game-") as folder:
        root = Path(folder)
        exe = root / "Offline range (64).exe"
        shutil.copyfile(source, exe)
        (root / "Assets/Saves").mkdir(parents=True)
        (root / "Assets/example.txt").write_text("demo")
        (root / "excluded.txt").write_text("do not copy")
        spec = {
            "name": "Offline range",
            "id": "local",
            "exe": str(exe),
            "include": ["Assets"],
            "shader_cache": True,
        }
        path = ShaderCache.location(venus.LAB / "portable-shaders", Portable.parse(spec))
        assert not path.exists()
        try:
            await check(spec, root, path)
        finally:
            path.unlink(missing_ok=True)
    print("Private assets, clean copies, shader reuse, Windows exit and independent reservations passed")


if __name__ == "__main__":
    asyncio.run(run())
