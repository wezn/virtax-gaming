"""Optional Virtax Gaming desktop viewer. Never pass a bookmark as an argument."""

import argparse
import asyncio
import sys

import aiohttp

from .access import Access, Gateway, Refused
from .formats import Formats
from .login import private_line, private_process, sign_in
from .media import BACKENDS, MediaError, Player
from .playback import play
from .protocol import RATES, TIERS, ProtocolError


def ask(prompt):
    # A redirected private link is never a source of transfer consent.
    try:
        with (
            open("/dev/tty", encoding="utf-8") as reader,
            open("/dev/tty", "w", encoding="utf-8") as tty,
        ):
            tty.write(prompt)
            tty.flush()
            return reader.readline(80).strip()
    except OSError:
        raise Refused("Selecting or transferring a game requires a terminal.") from None


def confirm():
    return ask("Move this game here and disconnect the other screen? Type MOVE to confirm: ") == "MOVE"


async def run(options):
    if options.account:
        access = await sign_in(private_line("HTTPS player origin: "))
    else:
        access = Access.bookmark(private_line("Private VM library link: ", stdin=options.link_stdin))
    formats = []
    codec = "h264-52" if options.codec == "h264" and options.fps > 60 else options.codec
    if codec == "auto":
        backends = BACKENDS if options.decoder == "auto" else (options.decoder,)
        formats = (await asyncio.to_thread(Formats.probe, backends)).order(options.fps)
        if not formats:
            raise MediaError("No video decoder works on this computer.")
        codec = formats[0]
    async with Gateway(access) as api:
        games = await api.games(codec, options.fps, options.quality)
        if not games:
            raise Refused("No compatible VMs are available to this account.")
        key = options.game or ask(
            "VM games\n" + "\n".join(f"  {k}" for k in games) + "\nChoose a game ID: "
        )
        if key not in games:
            raise Refused("That VM is unavailable.")
        game = games[key]
        with Player(
            game.mode, decoder=options.decoder, vsync=options.vsync, audio=key != "slipstream", hidden=True
        ) as player:
            # Validate the local display and decoder before reserving a VM.
            # Keep the terminal visible for the explicit transfer decision.
            print("Preparing the selected VM…", flush=True)
            command = await api.prepare(game, confirm=confirm)
            player.lib.vx_show(player.handle)
            print("F9 audio · F10 mouse capture · F11 fullscreen · F12 pause and exit", flush=True)
            if key in ("slipstream", "range"):
                player.lib.vx_controllers(player.handle)
            if options.fullscreen and player.lib.vx_fullscreen(player.handle):
                raise MediaError("Fullscreen unavailable.")
            await play(api, game, player, muted=options.mute, command=command, formats=formats)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    auth = parser.add_mutually_exclusive_group()
    auth.add_argument(
        "--link-stdin", action="store_true", help="Read a loopback bookmark from a file or pipe"
    )
    auth.add_argument("--account", action="store_true", help="Sign in to an invited player account")
    parser.add_argument("--game", help="Choose a VM game ID, or select one in the terminal")
    parser.add_argument("--codec", choices=("auto", "av1-10", "av1", "h264"), default="av1")
    parser.add_argument("--fps", type=int, choices=RATES, default=60)
    parser.add_argument("--quality", choices=TIERS, default="balanced")
    parser.add_argument("--decoder", choices=("cpu", "auto", "cuda", "vaapi"), default="auto")
    parser.add_argument("--fullscreen", action="store_true")
    parser.add_argument("--mute", action="store_true")
    parser.add_argument("--vsync", action="store_true")
    options = parser.parse_args()
    private_process()
    try:
        asyncio.run(run(options))
        return 0
    except KeyboardInterrupt:
        return 130
    except (Refused, MediaError, ProtocolError) as exc:
        print(str(exc), file=sys.stderr)
    except (aiohttp.ClientError, TimeoutError, OSError):
        print("Unable to connect. Check the library, TLS certificate and network.", file=sys.stderr)
    except Exception:
        # Transport and provider exceptions may include private URLs.
        print("Could not start playback. Check the client build and library.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
