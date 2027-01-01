"""Install, use, upgrade and remove the Linux package on a clean Ubuntu 24.04.

Run it with clients/native/packaging/verify-deb.sh. It changes the system it runs
on, so it refuses to start outside a container. The library is the project's
offline fixture with simulated games. The keys go through a real X server to the
installed app, which runs as an ordinary user with its own GNOME Keyring.
"""

import argparse
import asyncio
import json
import os
import pickle
import re
import shutil
import subprocess
import sys
from pathlib import Path

NAME = "virtax-gaming-desktop"
APP = "io.github.wezn.VirtaxGaming"
HOME = Path("/home/player")
SETTINGS = HOME / ".config" / NAME / "settings.json"
OPENED = Path("/tmp/opened")
SESSION = 'echo test | gnome-keyring-daemon --unlock --components=secrets >/dev/null 2>&1; exec "$@"'


async def run(*command, check=True, limit=30, **options):
    done = await asyncio.to_thread(
        subprocess.run, command, text=True, capture_output=True, timeout=limit, **options
    )
    if check and done.returncode:
        raise RuntimeError(f"{command} failed: {done.stdout[-1500:]}{done.stderr[-1500:]}")
    return done.stdout


def report(text):
    print("ok  " + text, flush=True)


async def install(package):
    await run(
        "apt-get",
        "install",
        "-y",
        "--no-install-recommends",
        str(package),
        env={**os.environ, "DEBIAN_FRONTEND": "noninteractive"},
        limit=300,
    )
    return await run("dpkg-query", "-W", "-f", "${Version} ${Status}", NAME)


def menu_command():
    entry = Path(f"/usr/share/applications/{APP}.desktop").read_text()
    return re.search(r"^Exec=(\S+)$", entry, re.M).group(1)


class Desktop:
    """The installed app in its own session, started by the command in its menu entry."""

    def __init__(self, shots):
        self.shots = shots

    async def __aenter__(self):
        command = menu_command()
        environment = {
            "HOME": str(HOME),
            "USER": "player",
            "PATH": "/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "DISPLAY": ":99",
            "XDG_RUNTIME_DIR": "/run/player",
            "SDL_AUDIODRIVER": "dummy",
            "BROWSER": "/usr/local/bin/note-url",
        }
        arguments = ["dbus-run-session", "--", "sh", "-c", SESSION, "-", command]
        self.process = await asyncio.create_subprocess_exec(
            *("runuser", "-u", "player", "--", "env", "-i", *(f"{k}={v}" for k, v in environment.items())),
            *arguments,
            cwd="/",
            stderr=asyncio.subprocess.PIPE,
        )
        for _ in range(100):
            if "Virtax Gaming" in await run("wmctrl", "-l", check=False):
                break
            await asyncio.sleep(0.1)
        else:
            await self.shot("failed")
            self.process.kill()
            raise AssertionError("The app opened no window")
        await asyncio.sleep(1)
        await run("wmctrl", "-a", "Virtax Gaming")
        return self

    async def __aexit__(self, *exc):
        if exc[0]:
            await self.shot("failed")
        # Ask the window to close, as its close button does.
        await run("wmctrl", "-c", "Virtax Gaming")
        async with asyncio.timeout(15):
            code = await self.process.wait()
        if not exc[0]:
            errors = (await self.process.stderr.read()).decode()
            assert code == 0 and "Traceback" not in errors, errors[-3000:]

    async def press(self, *keys):
        for key in keys:
            await run("xdotool", "key", key)
            await asyncio.sleep(0.25)

    async def type(self, text):
        await run("xdotool", "type", "--delay", "20", text)
        await asyncio.sleep(0.3)

    async def shot(self, name):
        await run("import", "-display", ":99", "-window", "root", str(self.shots / f"{name}.png"))


async def until(condition, what, seconds=15):
    for _ in range(seconds * 20):
        if condition():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("Timed out waiting for " + what)


def opened():
    return OPENED.read_text().strip()


def readable(secrets):
    """Files in the player's home folder that hold any of these secrets in plain text."""
    files = [p for p in HOME.rglob("*") if p.is_file()]
    return [p for p in files if any(s.encode() in p.read_bytes() for s in secrets)]


def installed():
    """Files of the package that are still on this system."""
    left = [p for folder in ("/usr/bin", "/usr/lib", "/usr/share") for p in Path(folder).rglob(f"*{NAME}*")]
    return left + list(Path("/usr/share").rglob(f"{APP}*"))


async def journey(options):
    from clients.native.desktop import fixture
    from tools.launcher import device_grants

    secrets, generate = [], device_grants.Server.generate_token

    def note(self, **details):
        token = generate(self, **details)
        secrets.extend((token["access_token"], token["refresh_token"]))
        return token

    device_grants.Server.generate_token = note

    async with fixture.library(options.pictures) as stack, await fixture.player(stack) as browser:
        shutil.copy(stack.ca, "/usr/local/share/ca-certificates/fixture.crt")
        await run("update-ca-certificates")

        def devices():
            return [
                d for d in stack.accounts.devices(browser.user) if d["name"].startswith("Virtax desktop")
            ]

        def machine():
            return next((room.machine for room, _ in stack.rooms.values()), None)

        version = await install(options.old)
        assert version.endswith("install ok installed"), version
        report(f"clean install of {version.split()[0]} with its dependencies")
        check = await run(
            "runuser", "-u", "player", "--", "env", "DISPLAY=:99", "SDL_AUDIODRIVER=dummy", NAME, "--check"
        )
        assert "av1-10: cpu" in check and "h264-52: cpu" in check, check
        report("decoder check: " + "; ".join(check.strip().splitlines()))

        async with Desktop(options.shots) as app:
            await app.shot("1-setup")
            await app.type(stack.origin)
            await app.press("Return")
            await until(SETTINGS.exists, "the saved address")
            await app.press("Up", "Return")  # Stay signed in
            await app.shot("2-sign-in")
            await app.press("Down", "Return")
            await until(lambda: stack.codes, "a pairing code")
            await asyncio.sleep(0.5)
            await app.shot("3-code")
            await app.press("Return")
            await until(OPENED.exists, "the browser")
            assert opened() == stack.origin + "/account"
            await fixture.decide(browser, stack.codes[-1])
            await until(devices, "the device")
            await asyncio.sleep(2)
            await app.shot("4-library")
            report("signed in through the player's browser, and the code was never in an address")
            await app.press("Return")
            await until(lambda: machine() and machine().streams, "the game")
            await asyncio.sleep(1)
            await app.shot("5-playing")
            await app.press("r")
            await until(lambda: ["key", "KeyR", False] in machine().inputs, "input in the game")
            await app.press("F12")
            await app.shot("6-menu")
            report("played a simulated game and controlled it with the keyboard")
        assert len(secrets) == 2 and not readable(secrets)
        assert json.loads(SETTINGS.read_text())["origin"] == stack.origin
        report("closed the app. No token is readable in the player's home folder")

        version = await install(options.new)
        assert version.endswith("install ok installed"), version
        before = machine().streams
        async with Desktop(options.shots) as app:
            await until(lambda: len(secrets) == 4, "the remembered device")
            await asyncio.sleep(2)
            await app.shot("7-after-upgrade")
            await app.press("Return")
            await until(lambda: machine().streams > before, "the resumed game")
            assert len(stack.rooms) == 1 and len(devices()) == 1
            await asyncio.sleep(1)
        report(f"upgraded to {version.split()[0]}. It stayed signed in and resumed the same paused game")

        await run("apt-get", "remove", "-y", NAME)
        assert not installed(), installed()
        assert SETTINGS.exists()
        report("removed the package and every file it installed. The player's own settings stay")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("old", "new", "frames", "shots"):
        parser.add_argument("--" + name, type=Path, required=True)
    options = parser.parse_args()
    options.pictures = pickle.loads(options.frames.read_bytes())
    if not Path("/.dockerenv").exists():
        sys.exit("Run this only in a disposable container, through verify-deb.sh")
    os.environ["DISPLAY"] = ":99"
    server = subprocess.Popen(
        ["Xvfb", ":99", "-screen", "0", "1440x900x24", "-nolisten", "tcp"], stderr=subprocess.DEVNULL
    )
    manager = subprocess.Popen(
        ["sh", "-c", "until wmctrl -m >/dev/null 2>&1; do openbox; sleep 0.2; done"],
        stderr=subprocess.DEVNULL,
    )
    try:
        asyncio.run(journey(options))
    finally:
        manager.terminate()
        server.terminate()


if __name__ == "__main__":
    main()
