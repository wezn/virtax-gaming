"""Play a reactive test card through the real test sign-in and library. No GPU or VM."""

import argparse
import asyncio
import json
import struct
from unittest.mock import patch

from aiohttp import WSMsgType

from tools.launcher import accounts_fixture as fx

from .access import Gateway, Refused
from .fixtures import authorized, video
from .login import private_process
from .media import Player
from .playback import Playback, play
from .protocol import Mode


async def card(machine, ws, **settings):
    """Test double for a keyboard-controlled game. Both pictures are independent."""
    down = False
    sequence = ack = 0
    machine.streams += 1
    while not ws.closed:
        sequence += 1
        header = struct.pack("<BI", 8, sequence)
        status = struct.pack("<IIIBBBB", ack, 0, 0, 0, 0, 16 * down, 0)
        await ws.send_bytes(header + status + machine.frame[int(down)])
        try:
            async with asyncio.timeout(0.1):
                while True:
                    msg = await ws.receive()
                    if msg.type != WSMsgType.TEXT:
                        return
                    match msg.json():
                        case ["key", "Space", bool(pressed), int(number)]:
                            down, ack = pressed, number
                            break
                        case ["release"]:
                            down = False
                            break
        except TimeoutError:
            pass


class Check:
    def __init__(self):
        self.changed = asyncio.Event()
        self.target = 0
        self.verified = 0

    def frame(self, playback, packet, timing, received, drawn):
        if packet.flight.ack != self.target or self.changed.is_set():
            return
        expected = self.target == 1
        _, green, _ = playback.player.rgb(640, 360)
        if (green > 150) != expected or bool(packet.flight.controls & 16) != expected:
            raise RuntimeError("Displayed test card and input did not agree")
        self.verified += 1
        self.changed.set()

    async def exercise(self, playback):
        async with asyncio.timeout(5):
            await self.changed.wait()
            for down in (True, False):
                self.changed.clear()
                self.target += 1
                for event in await playback.key(44, down):
                    await playback.send(event)
                await self.changed.wait()


async def run(codec, window=False, *, browser_login=False):
    mode = Mode(codec, 720, 60, "balanced")
    pictures = [packet[5:] for packet in await video(mode, 2, card=True)]
    with patch.object(fx.Machine, "stream", card):
        async with fx.stack(frame=pictures) as stack:
            if browser_login:
                from . import browser_fixture

                access = await browser_fixture.player(stack, "slipstream")
            else:
                access = await authorized(stack, "alice", games=("slipstream",))
            async with Gateway(access, ca=stack.ca) as api:
                game = (await api.games(codec, 60, "balanced"))["slipstream"]
                with Player(mode, headless=not window) as player:
                    if window:
                        print("Simulated VM · Hold Space to light the panel · F12 to leave", flush=True)
                        await play(api, game, player)
                        return
                    check = Check()
                    command = await api.prepare(game)
                    async with api.attach(game, command) as (ws, _):
                        await Playback(player, game).run(ws, probe=check, interactive=False)
                    return {"simulation": True, "codec": codec, "verified_pictures": check.verified}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--window", action="store_true", help="Use the keyboard in an SDL window")
    parser.add_argument("--codec", choices=("av1", "h264"), default="av1")
    parser.add_argument(
        "--browser-login", action="store_true", help="Check the actual sign-in page in Chromium"
    )
    args = parser.parse_args()
    private_process()
    try:
        result = asyncio.run(run(args.codec, args.window, browser_login=args.browser_login))
    except Refused as exc:
        raise SystemExit(str(exc)) from None
    except Exception:
        raise SystemExit("Could not complete the test. Check the build, encoders and display.") from None
    if result:
        print(json.dumps(result))


if __name__ == "__main__":
    main()
