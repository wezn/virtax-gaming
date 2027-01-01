"""Calibrate both response clocks against delayed simulated VMs. No hardware."""

import argparse
import asyncio
import struct
from contextlib import suppress
from unittest.mock import patch

from aiohttp import WSMsgType

from tools.launcher import library_fixture, server
from tools.launcher.standby import GAMES

from .benchmark import Invalid, score, validate, worker
from .fixtures import video
from .login import private_process
from .protocol import Mode

HOLD_MS = 50
SAMPLES = 6


async def delayed(client, game, mode, pictures):
    """Acknowledge keys immediately but delay changing the picture itself."""
    connections, presses = [], []
    flight = game == "slipstream"

    async def bridge(ws, sid, settings, *, vm_socket):
        connections.append(settings)
        down = False
        ack = 0

        async def frames():
            seq = 0
            while not ws.closed:
                seq += 1
                header = struct.pack("<BI", 8 if flight else 1, seq)
                if flight:
                    header += struct.pack("<IIIBBBB", ack, 0, 0, 0, 0, 64 | (16 * down), 0)
                await ws.send_bytes(header + pictures[int(down)])
                await asyncio.sleep(1 / mode.fps)

        sender = asyncio.create_task(frames())
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                match msg.json():
                    case ["key", "Space", bool(pressed), *extra]:
                        if flight:
                            ack = extra[0]
                        presses.append(pressed)
                        await asyncio.sleep(HOLD_MS / 1000)
                        down = pressed
                    case ["key", "KeyR", True]:
                        down = False
                    case ["button", 0, True]:
                        await asyncio.sleep(HOLD_MS / 1000)
                        down = True
                        await asyncio.sleep(HOLD_MS / 1000)
                        # A single synthetic impulse 5 ms into a PCM block.
                        await ws.send_bytes(
                            b"\x02\0" + bytes(960) + struct.pack("<hh", 8192, 8192) + bytes(956)
                        )
        finally:
            sender.cancel()
            with suppress(asyncio.CancelledError, ConnectionError):
                await sender

    config = dict(
        client=client,
        game=game,
        height=mode.height,
        fps=mode.fps,
        codec=mode.codec,
        decoder="cpu",
        replay=False,
        colors=False,
        samples=SAMPLES,
        hits=0 if flight else 3,
    )
    async with library_fixture.studio("normal", b"") as (_, link):
        with patch.object(server, "bridge", bridge):
            report = score(await worker(config, bookmark=link), config)
    validate(connections, config)
    if presses != [True, False] * (1 + SAMPLES // 2):
        raise Invalid("Expected one opening cycle followed by alternating inputs")
    if min(report["samples"]["input_ms"]) < HOLD_MS - 1:
        raise Invalid("Clock stopped before the simulated response")
    if not flight:
        data = report["samples"]
        if (
            len(data["sound_minus_score_ms"]) != config["hits"]
            or min(data["click_to_score_ms"]) < HOLD_MS - 1
            or min(data["click_to_sound_ms"]) < 2 * HOLD_MS + 5 - 1
        ):
            raise Invalid("Missing or early score or sound")
    return len(report["samples"]["input_ms"])


async def run(codec):
    for game, spec in GAMES.items():
        mode = Mode(codec, spec.height, 60, "balanced")
        pictures = [p[5:] for p in await video(mode, 2, card=True)]
        for client in ("native", "chromium"):
            count = await delayed(client, game, mode, pictures)
            print("Simulation", game, client, count, "transitions included", HOLD_MS, "ms", flush=True)
            if game == "range":
                print("Verified three delayed scores and PCM impulses", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codec", choices=["av1", "h264"], default="av1")
    args = parser.parse_args()
    private_process()
    try:
        asyncio.run(run("h264-52" if args.codec == "h264" else "av1"))
    except Invalid as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    main()
