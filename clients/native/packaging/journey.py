"""A new player's whole path through an installed package, on any system.

The library is the project's offline fixture with simulated games. The app under
test is the installed one. It is controlled only through the system's own input.
"""

import asyncio
import json
import subprocess
import tempfile
from pathlib import Path


async def run(*command, check=True, limit=30, **options):
    done = await asyncio.to_thread(
        subprocess.run, [str(c) for c in command], text=True, capture_output=True, timeout=limit, **options
    )
    if check and done.returncode:
        raise RuntimeError(f"{command} failed: {done.stdout[-1500:]}{done.stderr[-1500:]}")
    return done.stdout


def report(text):
    print("ok  " + text, flush=True)


async def until(condition, what, library=None, seconds=20):
    """Wait for a condition. With a library, ask it for news before each look."""
    end = asyncio.get_running_loop().time() + seconds
    while asyncio.get_running_loop().time() < end:
        if library:
            await library.ask()
        if condition():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("Timed out waiting for " + what)


class Desktop:
    """The installed app in the player's session. Each system adds its own ways to control it."""

    def __init__(self, shots):
        self.shots = shots

    async def start(self):
        """Start the app as its menu entry does, and return the process."""
        raise NotImplementedError

    async def visible(self):
        raise NotImplementedError

    async def focus(self):
        raise NotImplementedError

    async def quit(self):
        """Ask the window to close, as its close button does."""
        raise NotImplementedError

    async def key(self, name):
        raise NotImplementedError

    async def text(self, text):
        raise NotImplementedError

    async def shot(self, name):
        raise NotImplementedError

    async def __aenter__(self):
        self.process = await self.start()
        for _ in range(150):
            if await self.visible():
                break
            if self.process.returncode is not None:
                break
            await asyncio.sleep(0.1)
        else:
            await self.shot("failed")
            self.process.kill()
            raise AssertionError("The app opened no window")
        if self.process.returncode is not None:
            raise AssertionError("The app ended: " + (await self.process.stderr.read()).decode()[-3000:])
        await asyncio.sleep(1)
        await self.focus()
        return self

    async def __aexit__(self, *exc):
        if exc[0]:
            await self.shot("failed")
        try:
            await self.quit()
            async with asyncio.timeout(15):
                code = await self.process.wait()
        except BaseException:
            if self.process.returncode is None:
                self.process.kill()
            if not exc[0]:
                raise
            return
        if not exc[0]:
            errors = (await self.process.stderr.read()).decode()
            assert code == 0 and "Traceback" not in errors, errors[-3000:]

    async def press(self, *keys):
        for key in keys:
            await self.key(key)
            await asyncio.sleep(0.25)

    async def type(self, text):
        await self.text(text)
        await asyncio.sleep(0.3)


def saved(certificate):
    path = Path(tempfile.mkdtemp(), "test.crt")
    path.write_text(certificate)
    return path


async def journey(system, library, old, new, shots):
    """system has: settings, desktop, trust, install, check, opened, readable, remove and left."""
    async with library:
        await system.trust(saved(library.ca))
        report(f"clean install of {await system.install(old)}")
        check = await system.check()
        assert "av1-10: " in check and "h264-52: " in check, check
        report("decoder check: " + "; ".join(check.strip().splitlines()))

        async with system.desktop(shots) as app:
            await app.shot("1-setup")
            await app.type(library.origin)
            await app.press("Return")
            await until(system.settings.exists, "the saved address")
            await app.press("Up", "Return")  # Stay signed in
            await app.shot("2-sign-in")
            await app.press("Down", "Return")
            await until(lambda: library.codes, "a pairing code", library)
            await asyncio.sleep(0.5)
            await app.shot("3-code")
            await app.press("Return")
            await system.opened(library.origin + "/account")
            await app.focus()
            await library.ask("approve")
            await until(lambda: library.devices, "the device", library)
            await asyncio.sleep(2)
            await app.shot("4-library")
            report("signed in through the player's browser")
            await app.press("Return")
            await until(lambda: library.streams, "the game", library)
            await asyncio.sleep(1)
            await app.shot("5-playing")
            await app.press("r")
            await until(lambda: ["KeyR", False] in library.keys, "input in the game", library)
            await app.press("F12")
            await app.shot("6-menu")
            report("played a simulated game and controlled it with the keyboard")
        assert len(library.secrets) == 2 and not system.readable(library.secrets)
        assert json.loads(system.settings.read_text())["origin"] == library.origin
        report("closed the app. No token is readable in the player's own files")

        version, before = await system.install(new), library.streams
        async with system.desktop(shots) as app:
            await until(lambda: len(library.secrets) == 4, "the remembered device", library)
            await asyncio.sleep(2)
            await app.shot("7-after-upgrade")
            await app.press("Return")
            await until(lambda: library.streams > before, "the resumed game", library)
            assert library.rooms == 1 and library.devices == 1
            await asyncio.sleep(1)
        report(f"upgraded to {version}. It stayed signed in and resumed the same paused game")

        await system.remove()
        assert not system.left(), system.left()
        assert system.settings.exists()
        report("removed the package and every file it installed. The player's own settings stay")
