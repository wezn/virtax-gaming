"""Instrument only the private, single-game service started by the field kit."""

import asyncio
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

from tools import gamecast, slipstream
from tools.launcher import avc, flight_vm, identity, vm_service
from tools.launcher.standby import GAMES

from .stages import Trace


class MarkedRange(vm_service.WindowsMachine):
    def __init__(self, **kwargs):
        super().__init__(**{**kwargs, "markers": True})


async def main():
    os.umask(0o077)
    game, mode = sys.argv[1:3]
    directory = Path(os.environ["RUNTIME_DIRECTORY"])
    if game not in GAMES or mode != "once" or not identity.from_environment(directory, game):
        raise ValueError("Expected one disposable player VM")
    trace = Trace(directory, game)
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
        patch.object(vm_service, "WindowsMachine", MarkedRange),
        patch.object(slipstream, "process", trace.process(slipstream.process)),
        patch.object(gamecast, "ivf_frames", trace.parser(gamecast.ivf_frames)),
        patch.object(avc, "access_units", trace.parser(avc.access_units)),
        patch.object(gamecast.FrameWindow, "submit", trace.submit(gamecast.FrameWindow.submit)),
        patch.object(flight_vm.FlightState, "for_frame", trace.hud(flight_vm.FlightState.for_frame)),
        patch.object(vm_service.VMService, "supervise", record),
    ):
        await vm_service.main()


if __name__ == "__main__":
    asyncio.run(main())
