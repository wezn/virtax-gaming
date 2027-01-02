"""Install, use, upgrade and remove the Linux package on a clean Ubuntu 24.04.

Run it with clients/native/packaging/verify-deb.sh. It changes the system it runs
on, so it refuses to start outside a container. The library is the project's
offline fixture with simulated games. The keys go through a real X server to the
installed app, which runs as an ordinary user with its own GNOME Keyring.
"""

import argparse
import asyncio
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from . import journey
from .host import Library
from .journey import run, until

NAME = "virtax-gaming-desktop"
APP = "io.github.wezn.VirtaxGaming"
HOME = Path("/home/player")
OPENED = Path("/tmp/opened")
SESSION = 'echo test | gnome-keyring-daemon --unlock --components=secrets >/dev/null 2>&1; exec "$@"'


def menu_commands():
    """What the menu entry starts: the app, then the action that removes it."""
    entry = Path(f"/usr/share/applications/{APP}.desktop").read_text()
    return [command.split() for command in re.findall(r"^Exec=(.+)$", entry, re.M)]


def opened():
    return OPENED.read_text().strip()


class Desktop(journey.Desktop):
    """The app in its own session, started by the command in its menu entry."""

    async def start(self):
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
        return await asyncio.create_subprocess_exec(
            *("runuser", "-u", "player", "--", "env", "-i", *(f"{k}={v}" for k, v in environment.items())),
            *("dbus-run-session", "--", "sh", "-c", SESSION, "-", *menu_commands()[0]),
            cwd="/",
            stderr=asyncio.subprocess.PIPE,
        )

    async def visible(self):
        return "Virtax Gaming" in await run("wmctrl", "-l", check=False)

    async def focus(self):
        await run("wmctrl", "-a", "Virtax Gaming")

    async def quit(self):
        await run("wmctrl", "-c", "Virtax Gaming")

    async def key(self, name):
        await run("xdotool", "key", name)

    async def text(self, text):
        await run("xdotool", "type", "--delay", "20", text)

    async def shot(self, name):
        await run("import", "-display", ":99", "-window", "root", self.shots / f"{name}.png")


class System:
    desktop = Desktop
    keeps_sign_in = True
    settings = HOME / ".config" / NAME / "settings.json"

    async def trust(self, certificate):
        shutil.copy(certificate, "/usr/local/share/ca-certificates/fixture.crt")
        await run("update-ca-certificates")

    async def install(self, package):
        """Use the system service behind graphical installers, as opening the file does."""
        command = "pkcon", "--noninteractive", "--plain", "--allow-untrusted", "install-local", package
        denied = await run("runuser", "-u", "player", "--", *command, check=False, limit=60)
        assert "authentication" in denied, denied
        await run(*command, limit=600)
        version = await run("dpkg-query", "-W", "-f", "${Version} ${Status}", NAME)
        assert version.endswith("install ok installed"), version
        return version.split()[0]

    async def check(self):
        environment = "DISPLAY=:99", "SDL_AUDIODRIVER=dummy"
        return await run("runuser", "-u", "player", "--", "env", *environment, NAME, "--check")

    async def opened(self, address):
        await until(OPENED.exists, "the browser")
        # The whole address, so no code or token can be in it.
        assert opened() == address

    def readable(self, secrets):
        """Files in the player's home folder that hold any of these secrets in plain text."""
        files = [p for p in HOME.rglob("*") if p.is_file()]
        return [p for p in files if any(s.encode() in p.read_bytes() for s in secrets)]

    async def remove(self):
        """Use the menu entry's own action. Without a password, a player can't remove anything."""
        command = menu_commands()[1]
        merged = "sh", "-c", 'exec "$@" 2>&1', "-"
        denied = await run("runuser", "-u", "player", "--", *merged, *command, check=False, limit=60)
        assert "authentication agent" in denied, denied
        assert await run("dpkg-query", "-W", NAME)
        await run(*command, limit=120)

    def left(self):
        """Files of the package that are still on this system."""
        folders = "/usr/bin", "/usr/lib", "/usr/share"
        left = [p for folder in folders for p in Path(folder).rglob(f"*{NAME}*")]
        return left + list(Path("/usr/share").rglob(f"{APP}*"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("old", "new", "frames", "shots"):
        parser.add_argument("--" + name, type=Path, required=True)
    options = parser.parse_args()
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
        library = Library(sys.executable, "-m", "clients.native.packaging.host", "--frames", options.frames)
        asyncio.run(journey.journey(System(), library, options.old, options.new, options.shots))
    finally:
        manager.terminate()
        server.terminate()


if __name__ == "__main__":
    main()
