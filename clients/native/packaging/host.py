"""The offline library as its own process, so that an app on another system can use it.

It runs on Linux or macOS. Windows runs it in the Windows Subsystem for Linux. Each
line on standard input gets one line of JSON with what the library knows.
"""

import argparse
import asyncio
import json
import pickle
import sys
from pathlib import Path


async def pictures(path):
    if path:
        return pickle.loads(path.read_bytes())
    from clients.native.fixtures import video
    from clients.native.protocol import Mode

    return [frame[5:] for frame in await video(Mode("av1", 1080, 60, "balanced"), 2, card=True)]


async def serve(options):
    from aiohttp import web_protocol

    from clients.native.desktop import fixture
    from tools.launcher import device_grants

    secrets, generate = [], device_grants.Server.generate_token

    def note(self, **details):
        token = generate(self, **details)
        secrets.extend((token["access_token"], token["refresh_token"]))
        return token

    device_grants.Server.generate_token = note
    # Version 1 of the Windows Subsystem for Linux refuses this on Unix sockets.
    web_protocol.tcp_keepalive = lambda _: None
    frames = await pictures(options.frames)
    async with fixture.library(frames) as stack, await fixture.player(stack) as browser:
        while line := await asyncio.to_thread(sys.stdin.readline):
            if line.strip() == "approve":
                await fixture.decide(browser, stack.codes[-1])
            machines = [room.machine for room, _ in stack.rooms.values()]
            devices = stack.accounts.devices(browser.user)
            state = {
                "origin": stack.origin,
                "ca": stack.ca.read_text(),
                "codes": len(stack.codes),
                "devices": sum(d["name"].startswith("Virtax desktop") for d in devices),
                "rooms": len(machines),
                "streams": sum(machine.streams for machine in machines),
                "keys": [e[1:] for machine in machines for e in machine.inputs if e[0] == "key"],
                "secrets": secrets,
            }
            print(json.dumps(state), flush=True)


class Library:
    """Controls the process from the check. It only ever holds simulated accounts and games."""

    def __init__(self, *command):
        self.command = command

    async def __aenter__(self):
        pipe = asyncio.subprocess.PIPE
        self.process = await asyncio.create_subprocess_exec(
            *(str(part) for part in self.command), stdin=pipe, stdout=pipe, limit=1 << 20
        )
        async with asyncio.timeout(120):
            await self.ask()
        return self

    async def __aexit__(self, *exc):
        self.process.stdin.close()
        try:
            async with asyncio.timeout(20):
                await self.process.wait()
        except TimeoutError:
            self.process.kill()

    async def ask(self, command=""):
        self.process.stdin.write(command.encode() + b"\n")
        line = await self.process.stdout.readline()
        if not line:
            raise RuntimeError("The test library ended")
        self.__dict__.update(json.loads(line))
        return self


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frames", type=Path, help="Encoded pictures, where FFmpeg is missing")
    asyncio.run(serve(parser.parse_args()))
