"""Disposable loopback identities for the optional invite-only capacity test."""

import os
import tempfile
from dataclasses import replace

from tools.launcher import accounts_fixture, accounts_test, identity, players, vm_demo
from tools.launcher.capacity_host import Refused
from tools.launcher.library import write


async def invited_rooms(stack, browser, game, count, monitor):
    """Authenticate all browsers before opening any VM. Use no operator account."""
    folder = stack.enter_context(tempfile.TemporaryDirectory())
    users = {f"seat{i}": f"test-subject-{i}" for i in range(count)}
    site = accounts_fixture.Stack(folder, max_vms=count, max_vms_per_player=1, users=users)
    stack.push_async_callback(site.close)
    write(site.config, {"computer": "Test host", "apps": [], "virtax_" + game: True})
    site.settings = replace(site.settings, yield_to_owner=True)
    machines = {}

    def resident():
        # Account admission uses production names, but the service manager
        # and the safety monitor see only our own temporary units.
        return [identity.unit(p, game) for p, vm in machines.items() if vm.directory.is_dir()]

    # Honor even a starting owner reservation without opening any live state file.
    site.capacity = players.Capacity(site.settings, count=resident, owner=vm_demo.personal_game_active)

    def temporary(player, key):
        if player in machines or key != game:
            raise Refused("unexpected player library")
        vm = players.PlayerStandby(player, key, site.capacity, config=site.config, owner_pid=os.getpid())
        if vm.directory.exists():
            raise Refused("test player unit already exists")
        machines[player] = vm
        return vm

    site.standby = temporary
    await site.start_provider()
    await site.start()
    rooms = []
    for alias in users:
        page = await browser.new_page(ignore_https_errors=True, viewport={"width": 1456, "height": 864})
        await accounts_test.redeem(page, site, site.invite([game], name=alias), alias)
        await accounts_test.library_ready(page, site)
        await page.locator("#vmTab").click()
        await page.locator(f'.game[data-id="{game}"]').wait_for(state="attached")
        player = await page.evaluate("async () => (await (await fetch('/account/session')).json()).player")
        vm = machines.get(player)
        if vm is None or vm.unit in monitor.units:
            raise Refused("missing or duplicate player library")
        monitor.units.add(vm.unit)
        stack.push_async_callback(vm_demo.release, vm)
        rooms.append((page, vm))
    return rooms
