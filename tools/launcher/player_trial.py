"""Guard one hardware exercise and clean up only its new synthetic player units."""

import asyncio
import os
import tempfile
import time
from contextlib import asynccontextmanager, contextmanager, nullcontext
from dataclasses import replace
from pathlib import Path

from tools.launcher import accounts_fixture as fx
from tools.launcher import capacity_host, identity, players, server, vm_demo
from tools.launcher.library import RUNTIME, write
from tools.launcher.vm_save_test import cancel_on_termination, released


@contextmanager
def hardware(lock, *, wait=0):
    """Each acquisition covers host checks, one bounded exercise and all cleanup."""
    with capacity_host.exclusive(lock, wait=wait) if lock else nullcontext():
        vm_demo.check_idle()
        active, total = capacity_host.cpu()
        time.sleep(1)
        host, _ = capacity_host.host_sample()
        busy, ticks = capacity_host.cpu()
        host["cpu_pct"] = 100 * (busy - active) / max(1, ticks - total)
        capacity_host.check(host, idle=True)
        vm_demo.check_idle()
        try:
            yield host["load1"]
        finally:
            vm_demo.check_idle()


class Units:
    """Limit the test server's unit enumeration to its own disposable catalog."""

    def __init__(self, stack, games):
        self.stack = stack
        self.games = games
        self.owned = {}

    def standby(self, player, game):
        if game not in self.games or not self.stack.accounts.user(player):
            raise ValueError("Unexpected trial player or game")
        unit = identity.unit(player, game)
        if unit not in self.owned:
            vm = players.PlayerStandby(player, game, self.stack.capacity, config=self.stack.config)
            if vm.directory != RUNTIME / unit or os.path.lexists(vm.directory):
                raise ValueError("Trial unit is already in use")
            self.owned[unit] = vm
        return self.owned[unit]

    def running(self):
        return [name for name, vm in self.owned.items() if (vm.directory / "state.json").exists()]

    async def stop(self, name):
        vm = self.owned[name]
        if vm.directory.exists():
            if name != identity.unit(vm.player, vm.game) or vm.state()["phase"] == "unavailable":
                raise ValueError("Trial unit ownership changed")
            await server.run("systemctl", "--user", "stop", f"{name}.service")
            await released(vm)

    async def cleanup(self):
        failures = await asyncio.gather(*(self.stop(n) for n in self.owned), return_exceptions=True)
        if any(isinstance(item, BaseException) for item in failures):
            raise RuntimeError("Could not verify cleanup of a disposable VM")


@asynccontextmanager
async def library(*games, max_vms=1, native_pairing=False, player_launcher="off", **options):
    """Use no host accounts, catalog, orphan sweep or personal VM service."""
    with cancel_on_termination(), tempfile.TemporaryDirectory() as folder:
        stack = fx.Stack(Path(folder) / "s", max_vms=max_vms, max_vms_per_player=1)
        write(
            stack.config,
            {"computer": "Trial host", "apps": [], **{"virtax_" + g: True for g in games}, **options},
        )
        stack.settings = replace(
            stack.settings,
            yield_to_owner=True,
            native_pairing=native_pairing,
            player_launcher=player_launcher,
        )
        stack.capacity = players.Capacity(stack.settings)
        units = Units(stack, games)
        stack.standby = units.standby
        stack.units = units.running
        stack.stop_unit = units.stop
        try:
            await stack.start_provider()
            await stack.start()
            yield stack
        finally:
            try:
                await stack.close()
            finally:
                await units.cleanup()
