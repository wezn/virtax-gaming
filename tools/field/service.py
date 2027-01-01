"""Instrument only the private, single-game service started by the field kit."""

import asyncio
import json
import os
import sys
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from tools import gamecast, slipstream, venus
from tools.launcher import avc, flight_vm, identity, vm_service
from tools.launcher.range_video import RangeVideo
from tools.launcher.standby import GAMES

from .stages import CREDITS, Trace


class MarkedRange(vm_service.WindowsMachine):
    def __init__(self, **kwargs):
        super().__init__(**{**kwargs, "markers": True})


def ahead(requests, credits):
    """Change only the opening request. Keep the object, whose type detach() checks."""
    write = requests.write
    requests.write = lambda data: write(b"f" * credits if data == b"ff" else data)


def limited(credits):
    relay, opening = venus.relay, RangeVideo.from_opening

    async def start(ws, fps, pending, frames, requests):
        ahead(requests, credits)
        await relay(ws, fps, pending, frames, requests)

    async def first(video, pending):
        ahead(video.requests, credits)
        async for packet in opening(video, pending):
            yield packet

    return patch.object(venus, "relay", start), patch.object(RangeVideo, "from_opening", first)


async def main():
    os.umask(0o077)
    game, mode = sys.argv[1:3]
    directory = Path(os.environ["RUNTIME_DIRECTORY"])
    if game not in GAMES or mode != "once" or not identity.from_environment(directory, game):
        raise ValueError("Expected one disposable player VM")
    trace = Trace(directory, game)
    credits = os.environ.get(CREDITS)
    if credits not in (None, "1", "2") or (credits and game != "range"):
        raise ValueError("Unexpected capture experiment")
    changes = ExitStack()
    supervise = vm_service.VMService.supervise

    async def record(room, ws):
        try:
            return await supervise(room, ws)
        finally:
            # The parent waits only for complete records. The whole directory
            # goes away with the service, even after a failed connection.
            partial = directory / "stages.tmp"
            with partial.open("x") as file:
                json.dump(trace.snapshot(), file, separators=(",", ":"), allow_nan=False)
            partial.replace(directory / "stages.json")

    with (
        changes,
        patch.object(vm_service, "WindowsMachine", MarkedRange),
        patch.object(slipstream, "process", trace.process(slipstream.process)),
        patch.object(gamecast, "ivf_frames", trace.parser(gamecast.ivf_frames)),
        patch.object(avc, "access_units", trace.parser(avc.access_units)),
        patch.object(gamecast.FrameWindow, "submit", trace.submit(gamecast.FrameWindow.submit)),
        patch.object(flight_vm.FlightState, "for_frame", trace.hud(flight_vm.FlightState.for_frame)),
        patch.object(vm_service.VMService, "supervise", record),
    ):
        for change in limited(int(credits)) if credits else ():
            changes.enter_context(change)
        await vm_service.main()


if __name__ == "__main__":
    asyncio.run(main())
