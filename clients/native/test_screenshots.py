"""Draw the pictures for the guide. Run make -C clients/native screenshots to update them.

The account, library and game are simulated. The game picture is the project's own artwork.
"""

import asyncio
import os
from pathlib import Path

import pytest
from PIL import Image

from .desktop import fixture, ui
from .fixtures import video
from .protocol import Mode
from .test_desktop import F12, Keyring, running

FOLDER = os.environ.get("VIRTAX_SCREENSHOTS")
pytestmark = pytest.mark.skipif(not FOLDER, reason="Set VIRTAX_SCREENSHOTS to draw them")


def save(driver, name):
    player = driver.app.player
    width, height = player.size[2:]
    player.draw()
    picture = Image.frombytes("RGBA", (width, height), player.read(0, 0, width, height))
    player.present()
    folder = Path(FOLDER)
    folder.mkdir(exist_ok=True)
    picture.convert("RGB").save(folder / f"{name}.webp", quality=88, method=6)


async def test_screenshots(window, tmp_path):
    source = f"movie={ui.ROOT / 'examples/launcher/slipstream.png'},loop=-1:1,fps=60,scale=1920:1080:flags=lanczos,setsar=1"
    frames = [f[5:] for f in await video(Mode("av1", 1080, 60, "balanced"), 1, card=True, source=source)]
    async with fixture.library(frames) as stack, await fixture.player(stack) as user:
        async with running(stack, tmp_path, Keyring(), origin="") as driver:
            await driver.on("setup")
            driver.app.ui.type("games.example.org")
            await asyncio.sleep(0.2)
            save(driver, "setup")
        async with running(stack, tmp_path, Keyring()) as driver:
            await driver.on("sign-in")
            save(driver, "sign-in")
            await driver.choose("go")
            await driver.on("pair")
            save(driver, "approve")
            await fixture.decide(user, stack.codes[-1])
            await driver.on("library")
            await driver.choose(("play", "slipstream"))
            await driver.until(lambda: stack.rooms and next(iter(stack.rooms.values()))[0].machine.streams)
            await asyncio.sleep(0.5)
            await driver.key(F12)
            await driver.on("overlay")
            save(driver, "menu")
            await driver.choose("leave")
            await driver.on("library")
            await driver.until(lambda: driver.app.find("slipstream")[1].entry["phase"] == "paused")
            save(driver, "library")
            await driver.choose("settings")
            await driver.on("settings")
            save(driver, "settings")
