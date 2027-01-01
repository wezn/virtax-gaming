"""The project's offline library for the app's tests and pictures. The games are simulated.

Accounts, sign-in, pairing and streams are the real server code. Nothing here
starts a VM, touches a GPU or reads the owner's library.
"""

import asyncio
import struct
from contextlib import asynccontextmanager, suppress
from unittest.mock import patch

from aiohttp import WSMsgType

from tools.launcher import accounts_fixture as fx
from tools.launcher import device_grants


async def scene(machine, ws, **settings):
    """Play the machine's pictures in the game's own framing and note every input."""
    flight = machine.game == "slipstream"
    machine.streams += 1
    sequence = 0
    while not ws.closed:
        sequence += 1
        header = struct.pack("<BI", 8 if flight else 1, sequence)
        status = struct.pack("<IIIBBBB", 0, 0, 0, 0, 0, 0, 0) if flight else b""
        # Each picture stands alone, so a stream can begin with any of them.
        await ws.send_bytes(header + status + machine.frame[sequence % len(machine.frame)])
        end = asyncio.get_running_loop().time() + 1 / 30
        with suppress(TimeoutError):
            async with asyncio.timeout_at(end):
                while True:
                    message = await ws.receive()
                    if message.type != WSMsgType.TEXT:
                        return
                    event = message.json()
                    if event[0] != "ack":
                        machine.inputs.append(event)


@asynccontextmanager
async def library(frames=(b"picture",), *, pairing=True, interval=1, **options):
    """A library with device pairing. A short interval keeps the tests quick.

    stack.codes lists the codes that it gave out, since the server keeps only digests.
    """
    codes = []
    generate = device_grants.Authorization.generate_user_code

    def note(self):
        codes.append(generate(self))
        return codes[-1]

    with (
        patch.object(device_grants.Authorization, "INTERVAL", interval),
        patch.object(device_grants.Authorization, "generate_user_code", note),
        patch.object(fx.Machine, "stream", scene),
    ):
        async with fx.stack(list(frames), native_pairing=pairing, **options) as stack:
            stack.codes = codes
            yield stack


async def player(stack, name="alice", games=("range", "slipstream")):
    """An invited player, signed in with their own browser. Close it when done."""
    browser = fx.Browser(stack)
    await browser.sign_in(name, invite=stack.invite(games, name=name.title()))
    browser.user = (await (await browser.refresh()).json())["player"]
    return browser


async def decide(browser, code, approve=True):
    """What the Account page does after the player has compared the code."""
    for body in ({"code": code}, {"code": code, "approve": approve}):
        reply = await browser.post("/account/pair", body)
        if reply.status != 200:
            raise RuntimeError("Test approval failed")
