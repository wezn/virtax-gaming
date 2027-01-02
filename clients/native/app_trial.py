"""Play one disposable VM game through the whole desktop app, twice. No personal library.

The app pairs with a temporary library through the real sign-in pages, starts the
game at 1080p, pauses it, closes, opens again and resumes the same machine. It draws
with the GPU to an offscreen window. Needs the prepared GB10 host in VM-TRIALS.md.
"""

import argparse
import asyncio
import itertools
import json
import statistics
import sys
import tempfile
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from PIL import Image, ImageChops, ImageStat

from tools.launcher import accounts_fixture as fx
from tools.launcher import capacity_host as host
from tools.launcher import device_grants, players
from tools.launcher.library import write

from .benchmark import Invalid
from .desktop import app as desktop
from .desktop import fixture, store
from .gpu_probe import offscreen
from .login import private_process
from .media import Player
from .protocol import Mode
from .test_desktop import F12, SPACE, Driver, Keyring, sign_in
from .trial import bounded, finish, hardware, idle, supervise
from .vm_benchmark import release_player

R, W = 21, 26


@asynccontextmanager
async def library(game):
    """The real player server and VM service with a throwaway provider and account."""
    with tempfile.TemporaryDirectory() as folder:
        stack = fx.Stack(Path(folder) / "s", max_vms=1, native_pairing=True)
        write(stack.config, {"computer": "Test host", "apps": [], "virtax_" + game: True})
        stack.capacity = players.Capacity(stack.settings)
        stack.standby = lambda uid, key: players.PlayerStandby(
            uid, key, stack.capacity, config=stack.config
        )
        stack.codes, generate = [], device_grants.Authorization.generate_user_code

        def note(self):
            stack.codes.append(generate(self))
            return stack.codes[-1]

        device_grants.Authorization.generate_user_code = note
        vm = browser = None
        try:
            await stack.start_provider()
            await stack.start()
            browser = await fixture.player(stack, games=(game,))
            candidate = stack.standby(browser.user, game)
            if candidate.directory.exists():
                raise host.Refused("expected a new temporary player")
            idle()
            vm = candidate
            yield stack, browser, vm
        finally:
            device_grants.Authorization.generate_user_code = generate
            try:
                if browser:
                    await browser.http.close()
                await finish(stack.close())
            finally:
                if vm is not None:
                    await finish(release_player(vm, browser.user))


class Patient(Driver):
    """A full-size page on the real GPU path takes longer to answer a key than a test page."""

    async def key(self, *codes, **options):
        for code in codes:
            await super().key(code, **options)
            await asyncio.sleep(0.15)


class Watch(Player):
    """Notes when each picture was handed to the display."""

    def __init__(self, *args, **options):
        self.shown = []
        super().__init__(*args, **options)

    def present(self, times=None):
        result = super().present(times)
        if times:  # Not the app's own pages.
            self.shown.append(time.perf_counter())
        return result


@asynccontextmanager
async def opened(stack, folder, keyring, settings):
    # An offscreen surface can't be resized, so open it at the full size.
    with Watch(Mode("h264", 1080, 60, "balanced"), audio=True) as player:
        player.lib.vx_show(player.handle)
        pages, reasons = [], []

        def explain(exc):
            reasons.append(desktop_explain(exc)[1])  # Written for players. Names no address.
            return desktop_explain(exc)

        desktop_explain, desktop.explain = desktop.explain, explain
        app = desktop.App(player, settings, folder, store.Grants(keyring), ca=stack.ca, browse=pages.append)
        task = asyncio.create_task(app.run())
        driver = Patient(app, task, pages)
        try:
            await driver.until(lambda: driver.page)
            driver.focus()
            yield driver
        except AssertionError as exc:
            raise Invalid(" ".join([str(exc), *reasons])) from None
        finally:
            desktop.explain = desktop_explain
            if not task.done():
                driver.push(0x200, 14)  # Close the window.
                with suppress(TimeoutError):
                    await asyncio.wait_for(asyncio.shield(task), 15)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


def picture(player, shots=None, name=None):
    player.draw()
    width, height = player.size[2:]
    image = Image.frombytes("RGBA", (width, height), player.read(0, 0, width, height)).convert("RGB")
    if shots:
        image.save(shots / f"{name}.png")
    return image


async def play(driver, seconds, shots, name):
    """Fly for a while. Returns the time to the first picture and the spacing of the rest."""
    player, before = driver.app.player, len(driver.app.player.shown)
    start = time.perf_counter()
    await driver.key(40)  # Enter, on the focused game.
    await driver.until(lambda: len(player.shown) > before, 200)
    first = player.shown[before] - start
    await asyncio.sleep(1)
    still = picture(player)
    await driver.key(R)
    driver.push(0x300, 1, SPACE, 0, 0)
    begin = len(player.shown)
    await asyncio.sleep(seconds)
    driver.push(0x301, 0, SPACE, 0, 0)
    moments = player.shown[begin:]
    moved = picture(player, shots, name)
    change = statistics.fmean(ImageStat.Stat(ImageChops.difference(still, moved)).mean)
    if change < 2:
        raise Invalid("The picture did not respond to the controls")
    gaps = sorted((b - a) * 1000 for a, b in itertools.pairwise(moments))
    return {
        "first_picture_s": round(first, 2),
        "pictures": len(moments),
        "fps": round((len(moments) - 1) / (moments[-1] - moments[0]), 2),
        "interval_ms": {p: round(gaps[int(len(gaps) * p / 100)], 2) for p in (50, 95, 99)},
        "codec": driver.app.player.mode.codec,
        "height": driver.app.player.mode.height,
        "decoder": driver.app.player.backend,
        "presenter": player.renderer,
    }


async def leave(driver, vm):
    await driver.key(F12)
    await driver.on("overlay")
    await driver.choose("leave")
    await driver.on("library")
    await driver.until(lambda: vm.state()["phase"] == "paused", 15)
    return vm.state()["session"]["sid"]


async def journey(stack, browser, vm, args, folder):
    keyring = Keyring()
    settings = store.Settings(origin=stack.origin, fps=args.fps, codec=args.codec, fullscreen=False)
    settings.save(folder)
    async with opened(stack, folder, keyring, settings) as driver:
        await sign_in(driver, stack, browser, stay=True)
        # Only the game in the invitation. The tab and the host's own programs never appear.
        if [game.key for _, game, _ in driver.app.games()] != [args.game]:
            raise Invalid("Expected exactly the invited game")
        if args.shots:
            await asyncio.sleep(1)  # Covers load in the background.
            picture(driver.app.player, args.shots, "vm-library")
        fresh = await play(driver, args.seconds, args.shots, "vm-first-visit")
        session = await leave(driver, vm)
    async with opened(stack, folder, keyring, store.Settings.load(folder)) as driver:
        await driver.on("library")
        again = await play(driver, args.seconds, args.shots, "vm-next-visit")
        if await leave(driver, vm) != session:
            raise Invalid("The next visit opened another machine")
    if len(stack.accounts.devices(browser.user)) != 2:  # The browser and this app.
        raise Invalid("Expected one paired app")
    return {"first_visit": fresh, "next_visit": again, "same_machine": True}


async def run(args):
    offscreen()
    async with hardware(args.lock, wait=args.wait) as counters, library(args.game) as (stack, user, vm):
        with tempfile.TemporaryDirectory() as folder:
            async with asyncio.timeout(400):
                result = await supervise(vm, lambda: journey(stack, user, vm, args, Path(folder)))
    return {"config": {"game": args.game, "fps": args.fps, "codec": args.codec}, "idle": counters, **result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", type=Path, required=True, help="Existing hardware coordination file")
    parser.add_argument("--wait", type=int, default=0)
    parser.add_argument("--game", choices=("slipstream", "range"), default="slipstream")
    parser.add_argument("--codec", choices=("auto", "av1-10", "av1", "h264"), default="auto")
    parser.add_argument("--fps", type=int, choices=(60, 120), default=120)
    parser.add_argument("--seconds", type=int, default=10)
    parser.add_argument("--shots", type=Path, help="Folder for three pictures of the run")
    args = parser.parse_args()
    private_process()
    if not args.lock.is_file():
        parser.error("Use an existing lock")
    try:
        print(json.dumps(asyncio.run(bounded(run(args))), indent=2))
    except (host.Refused, Invalid, AssertionError) as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
