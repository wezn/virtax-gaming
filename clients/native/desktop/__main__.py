"""Virtax Gaming for the desktop. Takes no addresses, codes or tokens as arguments."""

import argparse
import asyncio
import os
import sys
from contextlib import contextmanager

from ..formats import Formats
from ..login import private_process
from ..media import MediaError, Player, library
from ..protocol import Mode
from . import ui
from .app import App
from .store import Grants, Settings, folder


class Running(Exception):
    """Another copy holds the lock."""


@contextmanager
def only(directory):
    """One copy per user. Two would spend each other's refresh tokens."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(directory / "app.lock", "a+b") as file:
        try:
            if os.name == "nt":
                import msvcrt

                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Running from None
        yield


def environment():
    """Set what SDL reads when it starts. Keep any value the player has chosen."""
    for name, value in (
        ("SDL_VIDEO_X11_WMCLASS", "virtax-gaming"),
        ("SDL_VIDEO_WAYLAND_WMCLASS", "virtax-gaming"),
        ("SDL_APP_NAME", "Virtax Gaming"),
        ("SDL_VIDEO_ALLOW_SCREENSAVER", "1"),
        ("SDL_VIDEO_MINIMIZE_ON_FOCUS_LOSS", "0"),
    ):
        os.environ.setdefault(name, value)


def report():
    """What this computer can do, for a support request. Nothing personal is included."""
    formats = Formats.probe()
    lines = [f"{codec}: {', '.join(found)}" for codec, found in formats.found.items()]
    with Player(Mode("h264", 720, 60, "balanced"), hidden=True) as player:
        lines += [f"presenter: {player.renderer}", f"display: {player.lib.vx_refresh(player.handle)} Hz"]
    lines.append(f"credential store: {Grants().store.name or 'none'}")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(prog="virtax-gaming", description=__doc__)
    parser.add_argument("--check", action="store_true", help="Show what this computer supports and exit")
    options = parser.parse_args()
    environment()
    private_process()
    try:
        if options.check:
            print(report())
            return 0
        directory = folder()
        with only(directory):
            formats = Formats.probe()
            settings = Settings.load(directory)
            mode = Mode("h264", 720, 60, "balanced")
            with Player(mode, decoder="auto", vsync=settings.vsync, audio=True) as player:
                player.lib.vx_title(player.handle, b"Virtax Gaming")
                player.lib.vx_fit(player.handle)
                player.lib.vx_icon(player.handle, ui.icon(64).tobytes(), 64)
                player.lib.vx_controllers(player.handle)
                asyncio.run(App(player, settings, directory, Grants(), formats=formats).run())
        return 0
    except KeyboardInterrupt:
        return 130
    except Running:
        text = "Virtax Gaming is already open."
    except MediaError as exc:
        text = f"{exc} Update your graphics driver and try again."
    except OSError:
        text = "Virtax Gaming could not use its settings folder. Check its permissions and free space."
    print(text, file=sys.stderr)
    try:
        library().vx_message(text.encode())
    except MediaError:
        pass
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
