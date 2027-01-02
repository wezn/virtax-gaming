"""Only synthetic launcher state. Run the fixed guest wrapper in a disposable folder."""

import asyncio
import json
import os
import shutil
import subprocess
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from tools import slipstream
from tools.launcher import (
    flight_cache,
    flight_save,
    flight_shared,
    flight_vm,
    identity,
    library,
    player_cleanup,
    players,
    standby,
    vm_service,
)
from tools.launcher import player_profile as profile
from tools.launcher.accounts import Accounts

GAME = profile.GAME


@pytest.fixture
def pair(tmp_path):
    store = Accounts(tmp_path / "test.db", players=tmp_path / "players")

    def register(subject):
        user = store.sign_in("issuer", subject, invite=store.invite([GAME, "range"], name=subject))
        return profile.Profile(store.storage(user.id), user.id)

    return store, register("Alice"), register("Bob")


def path(account, file=profile.FILE):
    return account.storage / "profiles" / file


def another(account):
    return profile.Profile(account.storage, account.player)


def purge(store, account):
    return player_cleanup.purge(store, account.player, reservations=list, confirm=account.player)


def test_operator_opt_in_cannot_select_any_store_or_supply_a_command(tmp_path):
    settings = tmp_path / "settings"
    data = {
        "enabled": True,
        "origin": "https://game.example",
        "provider": {"issuer": "https://login.example", "client_id": "test"},
    }
    library.write(settings, data)
    assert players.load_settings(settings).player_launcher == "off"
    library.write(settings, {**data, "player_launcher": profile.NAME})
    assert players.load_settings(settings).player_launcher == profile.NAME
    for unsupported in ("steam", "prism", "unknown", "off ", True, "", None, {"cmd": "play"}):
        library.write(settings, {**data, "player_launcher": unsupported})
        with pytest.raises(ValueError, match="Unsupported"):
            players.load_settings(settings)


async def test_tenant_only_binds_an_enabled_granted_flight(pair, tmp_path):
    store, alice, bob = pair
    config = tmp_path / "library"
    library.write(config, {"apps": [], "virtax_range": True, "virtax_slipstream": True})
    store.grant(bob.player, ["range"])
    for owner, launcher in ((alice, "off"), (bob, profile.NAME), (alice, profile.NAME)):
        tenant = players.Tenant(
            store.user(owner.player), owner.storage, None, config=config, launcher=launcher
        )
        try:
            for machine in tenant.machines:
                enabled = launcher == profile.NAME and machine.game == GAME
                entry = tenant.library.load()[1][machine.game]
                assert (entry.via == profile.LABEL) == enabled
                assert bool(machine.profile) == enabled
                if enabled:
                    assert machine.profile.storage == alice.storage
            if owner is bob:
                assert [m.game for m in tenant.machines] == ["range"]
            assert not path(owner).parent.exists()
        finally:
            await tenant.stop()
    assert not standby.Standby(game=GAME, config=config).profile


async def test_only_the_matching_supervised_service_can_receive_the_profile(pair, monkeypatch, tmp_path):
    _, alice, bob = pair
    machine = players.PlayerStandby(alice.player, GAME, None)
    machine.profile = alice
    machine.directory = tmp_path
    child = AsyncMock(return_value=SimpleNamespace(wait=AsyncMock(return_value=1)))
    monkeypatch.setattr(standby.asyncio, "create_subprocess_exec", child)
    monkeypatch.setattr(standby, "configured", Mock(side_effect=AssertionError("shared shader path")))
    with pytest.raises(ValueError, match="Could not prepare"):
        await standby.Standby.enable(machine)
    args = child.await_args.args
    assert "--setenv=VIRTAX_SHARED_SHADERS=off" in args
    assert f"--setenv={profile.ENV}={profile.NAME}" in args
    assert f"--setenv={profile.STORAGE}={alice.storage}" in args
    for player, game in ((None, GAME), (bob.player, GAME), (alice.player, "range")):
        with pytest.raises(ValueError):
            alice.environment(player, game)
        with pytest.raises(ValueError):
            profile.from_environment(player, game, alice.environment(alice.player, GAME))
    for data in (
        {profile.ENV: profile.NAME},
        {profile.STORAGE: alice.storage},
        {profile.ENV: "other", profile.STORAGE: alice.storage},
    ):
        with pytest.raises(ValueError):
            profile.from_environment(alice.player, GAME, data)
    for name in ("relative/" + alice.player, bob.storage, "/tmp/../" + alice.player):
        with pytest.raises(ValueError):
            profile.Profile(name, alice.player)
    for key, value in alice.environment(alice.player, GAME).items():
        monkeypatch.setenv(key, str(value))
    monkeypatch.setenv("RUNTIME_DIRECTORY", str(tmp_path / machine.unit))
    monkeypatch.setenv(identity.ENV, alice.player)
    monkeypatch.setenv("VIRTAX_SHARED_SHADERS", "off")
    monkeypatch.setattr(
        vm_service.sys, "argv", ["service", GAME, "keep", "ticket", "av1", "60", "balanced"]
    )
    monkeypatch.setattr(vm_service.os, "umask", Mock())
    monkeypatch.setattr(asyncio.get_running_loop(), "add_signal_handler", Mock())

    async def check(room):
        assert room.machine.profile.storage == alice.storage
        assert not {identity.ENV, profile.ENV, profile.STORAGE, "RUNTIME_DIRECTORY"}.intersection(
            os.environ
        )
        room.directory.mkdir(mode=0o700)
        machine.directory = room.directory
        room.publish("ready")
        assert machine.state()["phase"] == "ready"
        assert str(alice.storage) not in json.dumps(machine.state())
        machine.profile = None
        assert machine.state()["phase"] == "unavailable"

    monkeypatch.setattr(vm_service.VMService, "run", check)
    await vm_service.main()
    library.write(machine.directory / "state.json", {"player": alice.player, "phase": "ready"})
    machine.profile = alice
    assert machine.state()["phase"] == "unavailable"


def test_no_fallback_to_shared_or_prepared_guest(pair):
    _, alice, _ = pair
    for options in ({"prepared_only": True}, {"shared": "use"}, {"shared": "contribute"}):
        with pytest.raises(ValueError, match="unshared"):
            flight_vm.FlightMachine(profile=alice, **options)


async def test_wrong_boot_type_fails_before_any_guest(pair):
    _, alice, _ = pair
    for options in ({}, {"library": True, "effects": 0}):
        with pytest.raises(ValueError, match="unshared"):
            await slipstream.boot(None, profile=alice, **options)


class Guest:
    """Substitute local files and a stub game for a fresh, offline GPU guest."""

    prefix = "offline"
    net_serial = 71

    def __init__(self, folder):
        self.folder = folder
        folder.mkdir()
        self.vm = "own"
        self.network = {"name": self.prefix, "serial": self.net_serial, "internet": False}
        self.machine = {
            "network": self.prefix,
            "name": self.vm,
            "disk": self.vm,
            "data": None,
            "phase": "paused",
        }
        self.inventory = {
            "machines": [self.machine],
            "networks": [{"name": "lab", "internet": False}, self.network],
            "disks": [{"name": self.vm, "machine": self.vm}],
            "points": [],
        }
        self.requests = []
        self.check_room = AsyncMock()
        self.remove = AsyncMock()
        self.api = AsyncMock(return_value=self.inventory)
        self.screen = AsyncMock(return_value=flight_vm.HEADER.ljust(flight_vm.PICTURE, b"\0"))

    def reserve(self, kind):
        assert kind == "s"
        return self.vm

    async def boot(self, vm, runtime, windows, args, **options):
        assert vm == self.vm and runtime is None and windows is None and args == ("--library",)

    async def record(self, kind, name):
        if kind == "networks":
            assert name == self.prefix
            return self.network
        assert kind == "machines" and name == self.vm
        return self.machine

    async def send(self, vm, source, dest):
        assert vm == self.vm
        if dest.startswith("/opt/quay/"):
            return
        assert dest == profile.GUEST + "/request"
        self.requests.append(source.read_bytes())
        (self.folder / "private/request").write_bytes(self.requests[-1])

    async def script(self, vm, script, **options):
        assert vm == self.vm
        if script == profile.SETUP:
            (self.folder / "private").mkdir(mode=0o700)
            return ""
        if script == profile.RECEIPT:
            result = await asyncio.to_thread(
                subprocess.run,
                ["/bin/sh", "-euc", script.replace(profile.GUEST, "private")],
                cwd=self.folder,
                capture_output=True,
                check=True,
                timeout=2,
                text=True,
            )
            assert not (self.folder / "private/receipt").exists()
            return result.stdout
        assert script.startswith(slipstream.LIBRARY_RUNTIME + profile.WRAPPER)
        (self.folder / "game").write_text("#!/bin/sh\nprintf '%s' \"$*\" > started\n")
        install = profile.WRAPPER.replace("/opt/quay", ".").replace(profile.GUEST, "private")
        await asyncio.to_thread(
            subprocess.run,
            ["/bin/sh", "-euc", install + "\nchmod 700 game\n./game --virtax --library"],
            cwd=self.folder,
            check=True,
            timeout=2,
        )
        assert (self.folder / "started").read_text() == "--virtax --library"
        assert not (self.folder / "private/request").exists()
        assert (self.folder / "private/receipt").stat().st_mode & 0o777 == 0o600
        return "virgl test (library 4)\n"


@pytest.fixture
def simulated(tmp_path, monkeypatch):
    guests = []
    monkeypatch.setattr(slipstream, "GAME", tmp_path)
    for key, _ in slipstream.LIBRARY_GAME:
        (tmp_path / key).touch()

    @asynccontextmanager
    async def worker(renderer, *, point):
        assert point is None
        yield tmp_path / f"guest-{len(guests)}"

    @asynccontextmanager
    async def engine(home):
        guest = Guest(home)
        guests.append(guest)
        yield guest

    def forbidden(*args, **kwargs):
        pytest.fail("a private guest accessed a reusable checkpoint or shader path")

    monkeypatch.setattr(flight_vm, "flight_worker", worker)
    monkeypatch.setattr(slipstream, "library_engine", engine)
    monkeypatch.setattr(flight_cache, "current", forbidden)
    monkeypatch.setattr(flight_shared.STORE, "pinned", forbidden)
    monkeypatch.setattr(flight_shared.STORE, "submit", forbidden)
    return guests


@pytest.mark.parametrize(
    "mismatch",
    [
        "internet",
        "missing",
        "wrong network",
        "serial",
        "disk",
        "volume",
        "point",
        "sibling",
        "duplicate",
        "lab online",
    ],
)
async def test_never_stage_on_an_unverified_network(pair, tmp_path, mismatch):
    _, alice, _ = pair
    guest = Guest(tmp_path / "guest")
    match mismatch:
        case "internet":
            guest.network["internet"] = True
        case "missing":
            del guest.network["internet"]
        case "wrong network":
            guest.machine["network"] = "another"
        case "serial":
            guest.network["serial"] += 1
        case "disk":
            guest.machine["disk"] = "another"
        case "volume":
            guest.machine["data"] = "shared"
        case "point":
            guest.inventory["points"].append({})
        case "sibling":
            guest.inventory["machines"].append({})
        case "duplicate":
            guest.inventory["networks"].append(guest.network)
        case "lab online":
            guest.inventory["networks"][0]["internet"] = True
    with alice.locked(), pytest.raises(RuntimeError, match="offline"):
        await alice.stage(guest, guest.vm)
    assert not guest.requests and not path(alice).exists()


async def prepare(account):
    machine = flight_vm.FlightMachine(profile=account)
    try:
        await machine.open()
        await machine.prepare()
        return machine
    except BaseException:
        await machine.close()
        raise


async def test_simulated_guest_keeps_exact_marker_through_end_and_restart(pair, simulated):
    store, alice, bob = pair
    first, second = await asyncio.gather(prepare(alice), prepare(bob))
    try:
        first.engine.check_room.assert_awaited_once_with(1, captures=0)
        assert first.point is second.point is None and first.engine != second.engine
        assert not path(alice).exists() and not path(bob).exists()
        alice.commit()
        bob.commit()
        a, b = alice.current, bob.current
        assert a.marker != b.marker and a.launches == b.launches == 1
        assert path(alice).stat().st_size == profile.SIZE
        assert path(alice).stat().st_mode & 0o777 == 0o600
        assert path(alice).parent.stat().st_mode & 0o777 == 0o700
        assert a.marker.hex() not in repr(a)
        await first.discard()
        with pytest.raises(BlockingIOError), another(alice).locked():
            pytest.fail("second writer")
        await first.create()
        assert first.engine.requests == [f"{a.marker.hex()} 1\n".encode()]
        alice.commit()
        assert alice.current == profile.Record(a.marker, 2) and bob.current == b
        await first.close()
        restarted = another(alice)
        first = await prepare(restarted)
        restarted.commit()
        assert restarted.current == profile.Record(a.marker, 3)
        assert len(simulated) == 4
        store.revoke_user(alice.player)
        with pytest.raises(ValueError, match="still has"):
            purge(store, alice)
        await first.close()
        assert purge(store, alice)["removed"] and not alice.storage.exists()
        assert profile.read(bob.folder, bob.player) == b
    finally:
        await first.close()
        await second.close()


@pytest.mark.parametrize("cause", ["prepare", "pause", "write", "stop"])
async def test_failed_setup_never_publishes_a_profile_or_offers_a_guest(
    pair, simulated, tmp_path, monkeypatch, cause
):
    _, alice, _ = pair
    machine = flight_vm.FlightMachine(profile=alice)
    machine.video = AsyncMock()
    room = vm_service.VMService(tmp_path, "ticket", machine, game=GAME, player=alice.player)
    phases = []
    original = room.publish

    def observe(phase, **kwargs):
        phases.append(phase)
        original(phase, **kwargs)
        if phase in ("ready", "failed") or (phase == "loading" and cause == "stop"):
            room.stop()

    room.publish = observe
    failure = RuntimeError("test failure")
    if cause in ("prepare", "pause"):
        monkeypatch.setattr(machine, cause, AsyncMock(side_effect=failure))
    if cause == "write":
        monkeypatch.setattr(profile, "publish", Mock(side_effect=OSError("full")))
    async with asyncio.timeout(3):
        await room.run()
    assert "ready" not in phases and len(simulated) == 1
    if cause != "stop":
        assert phases[-1] == "failed"
    assert not path(alice).exists()
    with another(alice).locked() as restarted:
        assert restarted.current is None


@pytest.mark.parametrize("bad", ["missing", "truncated", "identity", "counter", "oversize", "zero"])
async def test_receipt_never_adopts_a_different_account(pair, simulated, bad):
    _, alice, bob = pair
    first = await prepare(alice)
    alice.commit()
    previous = path(alice).read_bytes()
    current = alice.current
    await first.close()
    guest = Guest(simulated[0].folder / "next")
    marker = current.marker.hex()
    value = {
        "missing": "",
        "truncated": f"{marker} 2",
        "identity": f"{'b' * 64} 2\n",
        "counter": f"{marker} 1\n",
        "oversize": f"{marker} 2\nmore",
        "zero": f"{'0' * 64} 2\n",
    }[bad]
    guest.script = AsyncMock(return_value=value)
    with alice.locked():
        with pytest.raises(RuntimeError, match="verify"):
            await alice.receive(guest, guest.vm)
        with pytest.raises(ValueError):
            alice.commit()
    assert path(alice).read_bytes() == previous and not path(bob).exists()


@pytest.mark.parametrize("interrupted", ["sync", "replace", "crash"])
async def test_interrupted_write_restarts_from_last_verified_record(
    pair, simulated, monkeypatch, interrupted
):
    _, alice, _ = pair
    machine = await prepare(alice)
    try:
        alice.commit()
        record = alice.current
        await machine.discard()
        await machine.create()
        with monkeypatch.context() as m:
            if interrupted == "crash":
                abandoned = path(alice, profile.STAGING)
                abandoned.write_bytes(alice.pending.encode(alice.player)[:16])
                abandoned.chmod(0o600)
            else:
                m.setattr(os, "fsync" if interrupted == "sync" else "replace", Mock(side_effect=OSError()))
                with pytest.raises(OSError):
                    alice.commit()
    finally:
        await machine.close()
    restarted = another(alice)
    machine = await prepare(restarted)
    try:
        assert restarted.current == record
        restarted.commit()
        assert restarted.current == profile.Record(record.marker, 2)
        assert not path(alice, profile.STAGING).exists()
    finally:
        await machine.close()


@pytest.mark.parametrize(
    "fault",
    ["copied", "symlink", "hardlink", "foreign", "damaged", "loose", "stage", "foreign stage", "too big"],
)
async def test_suspect_profile_blocks_both_setup_and_purge(pair, simulated, fault):
    store, alice, bob = pair
    for account in (alice, bob):
        machine = await prepare(account)
        account.commit()
        await machine.close()
    target = path(bob)
    original = target.read_bytes()
    file = path(alice)
    match fault:
        case "copied":
            shutil.copyfile(target, file)
        case "symlink":
            file.unlink()
            file.symlink_to(target)
        case "hardlink":
            file.unlink()
            file.hardlink_to(target)
        case "foreign":
            file.with_name("other-store").touch(mode=0o600)
        case "damaged":
            file.write_bytes(b"x")
        case "loose":
            file.chmod(0o644)
        case "stage":
            path(alice, profile.STAGING).symlink_to(target)
        case "foreign stage":
            shutil.copy(target, path(alice, profile.STAGING))
        case "too big":
            staged = path(alice, profile.STAGING)
            staged.write_bytes(b"x" * (profile.SIZE + 1))
            staged.chmod(0o600)
    with pytest.raises((OSError, ValueError)):
        await prepare(alice)
    assert len(simulated) == 2  # Before opening any further worker.
    store.revoke_user(alice.player)
    with pytest.raises((OSError, ValueError)):
        purge(store, alice)
    assert file.exists() and target.read_bytes() == original and store.user(bob.player)


async def test_grant_checked_before_worker_and_saves_contain_no_profile(pair, simulated):
    store, alice, bob = pair
    machine = await prepare(alice)
    try:
        alice.commit()
        slot = flight_save.Slot(alice.storage, alice.player, "a" * 64)
        payload = flight_save.FLIGHT.pack(1, 3, 121, 0, 0, 0.25, 40, 2, 1, 1, 3.25, b"s" * 16)
        revision = slot.save(payload, "")
        assert slot.load(revision) == payload
        files = list((alice.storage / "saves").iterdir())
        assert len(files) == 1 and alice.current.marker not in files[0].read_bytes()
        assert files[0].stat().st_size == flight_save.RECORD.size
        assert set(os.listdir(alice.folder)) == {profile.FILE}
    finally:
        await machine.close()
    store.grant(bob.player, ["range"])
    identity.write(bob.storage, store.user(bob.player).contract())
    with pytest.raises(ValueError, match="grant"):
        await prepare(bob)
    assert len(simulated) == 1 and not path(bob).parent.exists()


async def test_replaced_profile_directory_cannot_receive_an_inflight_write(pair, simulated, tmp_path):
    _, alice, _ = pair
    machine = await prepare(alice)
    holding = tmp_path / "original"
    try:
        path(alice).parent.rename(holding)
        path(alice).parent.mkdir(mode=0o700)
        with pytest.raises(ValueError, match="changed"):
            alice.commit()
        assert not os.listdir(holding) and not os.listdir(path(alice).parent)
    finally:
        await machine.close()


@pytest.mark.parametrize("fault", ["root", "permission", "grant", "record"])
async def test_changed_lease_blocks_both_publication_and_a_later_transfer(pair, simulated, tmp_path, fault):
    store, alice, _ = pair
    machine = await prepare(alice)
    try:
        alice.commit()
        await machine.discard()
        await machine.create()
        original = path(alice)
        before = original.read_bytes()
        if fault == "root":
            moved = alice.storage.rename(tmp_path / "moved")
            alice.storage.mkdir(mode=0o700)
            original = moved / "profiles" / profile.FILE
        elif fault == "permission":
            path(alice).parent.chmod(0o755)
        elif fault == "grant":
            store.grant(alice.player, ["range"])
            identity.write(alice.storage, store.user(alice.player).contract())
        else:
            before = profile.Record(b"b" * 32, 1).encode(alice.player)
            original.write_bytes(before)
        with pytest.raises((OSError, ValueError)):
            alice.commit()
        assert original.read_bytes() == before
        alice.pending = None
        guest = Guest(tmp_path / "new-guest")
        with pytest.raises(RuntimeError, match="offline"):
            await alice.stage(guest, guest.vm)
        assert not guest.requests
    finally:
        await machine.close()
