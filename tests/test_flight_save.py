"""Private, fixed-size flight saves. All identities and guest states are synthetic."""

import asyncio
import errno
import json
import os
import secrets
import shutil
import socket
import struct
import subprocess
import sys
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import web

from tools.launcher import accounts_fixture as fx
from tools.launcher import flight_save as saves
from tools.launcher import flight_vm, identity, standby, vm_service
from tools.launcher.library import ROOT, write

BUILD = "a" * 64
GAME = "slipstream"
ALICE = "u" + "1" * 12
BOB = "u" + "2" * 12


def race(z=121.125, **changes):
    values = dict(
        x=1.25,
        y=4.5,
        z=z,
        vx=0.125,
        vy=-2.0,
        flash=-0.5,
        speed=40.0,
        gates=2,
        hits=1,
        mask=1,
        elapsed=3.765625,
        marker=secrets.token_bytes(16),
    )
    values.update(changes)
    return saves.FLIGHT.pack(*values.values())


@pytest.fixture
def slot(tmp_path):
    for player in ALICE, BOB:
        identity.provision(tmp_path, {"player": player, "role": "player", "games": [GAME]})
    return saves.Slot(tmp_path / ALICE, ALICE, BUILD)


@pytest.mark.parametrize(
    "bad",
    [
        b"",
        bytes(64),
        race()[:-1],
        race() + b"password",
        race(x=float("nan")),
        race(y=float("inf")),
        race(z=0),
        race(vx=14),
        race(vy=-10),
        race(speed=49),
        race(flash=-1.01),
        race(gates=3),
        race(gates=25),
        race(hits=2),
        race(mask=4),
        race(elapsed=-1),
        race(marker=bytes(16)),
    ],
)
def test_never_accept_a_welcome_screen_or_unbounded_guest_state(slot, bad):
    with pytest.raises(ValueError):
        slot.save(bad, "")
    assert not (slot.storage / "saves").exists()


def test_twenty_exact_round_trips_through_a_new_store_and_guest_each_time(slot, guest):
    revision = ""
    markers = set()
    for i in range(20):
        flight = race(z=112 + i * 0.75)
        slot.save(flight, revision)
        reopened = replace(slot)
        info = reopened.describe()
        assert info["hits"] == 1 and info["gates"] == 2 and info["status"] == "saved"
        assert info["revision"] != revision
        revision = info["revision"]
        result = reopened.load(revision)
        assert result == flight
        guest(result)
        markers.add(result[-16:])
        assert flight[-16:].hex() not in json.dumps(info)
    assert len(markers) == 20
    root = slot.storage / "saves"
    assert root.stat().st_mode & 0o777 == 0o700
    assert len(list(root.iterdir())) == 2
    for file in root.iterdir():
        assert file.stat().st_mode & 0o777 == 0o600
        assert file.stat().st_size == saves.RECORD.size == 112


def test_identity_build_slot_and_tamper_binding(slot, tmp_path):
    slot.save(race(), "")
    rev = slot.describe()["revision"]
    original = slot.storage / "saves" / f"{slot.key}.0"
    for other in (
        replace(slot, player=BOB, storage=tmp_path / BOB),
        replace(slot, build="b" * 64),
        replace(slot, slot=2),
    ):
        assert other.describe()["status"] == ("incompatible" if other.build != slot.build else "empty")
        with pytest.raises(ValueError):
            other.load(rev)
        folder = other.storage / "saves"
        folder.mkdir(exist_ok=True, mode=0o700)
        shutil.copy(original, folder / f"{other.key}.0")
        assert other.describe()["status"] == "damaged"
        with pytest.raises(ValueError):
            other.load(rev)
    for kw in ({"player": BOB}, {"slot": 0}, {"slot": True}, {"build": "../game"}, {"player": "alice"}):
        with pytest.raises(ValueError):
            replace(slot, **kw)
    assert slot.describe()["status"] == "saved"


@pytest.mark.parametrize("fault", ["file", "replace", "directory", "interrupted"])
def test_power_loss_and_full_disks_leave_a_verified_copy(slot, monkeypatch, fault):
    original, changed = race(), race()
    slot.save(original, "")
    rev = slot.describe()["revision"]
    root = slot.storage / "saves"

    def fail(*args, **kwargs):
        raise OSError(errno.ENOSPC, "full")

    if fault == "interrupted":
        # A killed writer can leave only this name, ignored until the next commit.
        (root / slot.staging).touch(mode=0o600)
        (root / slot.staging).write_bytes(changed[:23])
    else:
        with monkeypatch.context() as patch:
            if fault == "replace":
                patch.setattr(os, "replace", fail)
            else:
                sync = os.fsync
                calls = 0

                def failed_sync(fd):
                    nonlocal calls
                    calls += 1
                    if calls == (2 if fault == "file" else 3):
                        fail()
                    sync(fd)

                patch.setattr(os, "fsync", failed_sync)
            with pytest.raises(OSError):
                slot.save(changed, rev)
    assert (root / f"{slot.key}.0").read_bytes()[16:-32] == original
    if fault == "directory":
        # After rename the new record may already be visible, even on failure.
        assert slot.load(slot.describe()["revision"]) == changed
    else:
        assert slot.load(rev) == original
        slot.save(changed, rev)
    assert not (root / slot.staging).exists()


def test_killed_writer_cannot_replace_the_current_save(slot):
    original = race()
    slot.save(original, "")
    rev = slot.describe()["revision"]
    child = """
from pathlib import Path
import os, sys
from tools.launcher.flight_save import Slot
slot = Slot(Path(sys.argv[1]), sys.argv[2], sys.argv[3])
os.replace = lambda *a, **kw: os._exit(27)
slot.save(sys.stdin.buffer.read(), sys.argv[4])
"""
    result = subprocess.run(
        [sys.executable, "-c", child, slot.storage, slot.player, slot.build, rev],
        cwd=ROOT,
        timeout=5,
        input=race(),
    )
    assert result.returncode == 27
    stage = slot.storage / "saves" / slot.staging
    assert stage.stat().st_size == saves.RECORD.size and slot.load(rev) == original
    slot.save(race(), rev)
    assert not stage.exists()


@pytest.mark.parametrize("fault", ["short", "full"])
def test_kernel_write_failure_preserves_both_generations(slot, fault):
    # A per-process limit and /dev/full exercise the kernel errors without
    # filling a shared filesystem or changing the test runner's limits.
    slot.save(race(), "")
    flight, replacement = race(), race()
    rev = slot.save(flight, slot.describe()["revision"])
    folder = slot.storage / "saves"
    before = {p.name: p.read_bytes() for p in folder.iterdir()}
    child = """
import errno, os, resource, signal, sys
from pathlib import Path
from tools.launcher.flight_save import Slot
storage, player, build, rev, fault = sys.argv[1:]
slot = Slot(Path(storage), player, build)
if fault == "short":
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_FSIZE, (51, 51))
else:
    open_file = os.open
    def redirect_staging(path, flags, *args, **kw):
        fd = open_file(path, flags, *args, **kw)
        if path == slot.staging:
            assert flags & os.O_EXCL
            with open("/dev/full", "wb", buffering=0) as full:
                os.dup2(full.fileno(), fd)
        return fd
    os.open = redirect_staging
try:
    slot.save(sys.stdin.buffer.read(), rev)
except OSError as exc:
    assert exc.errno == (errno.EFBIG if fault == "short" else errno.ENOSPC)
else:
    raise AssertionError("expected a write failure")
"""
    subprocess.run(
        [sys.executable, "-c", child, slot.storage, slot.player, slot.build, rev, fault],
        check=True,
        cwd=ROOT,
        input=replacement,
        timeout=5,
    )
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == before
    assert slot.load(rev) == flight
    assert slot.load(slot.save(replacement, rev)) == replacement


@pytest.mark.parametrize("damage", ["short", "bit", "oversize"])
def test_corruption_recovers_only_the_verified_previous_flight(slot, damage):
    first, second, third = race(), race(), race()
    slot.save(first, "")
    old = slot.describe()["revision"]
    slot.save(second, old)
    latest = slot.describe()["revision"]
    root = slot.storage / "saves"
    current = root / f"{slot.key}.1"
    raw = bytearray(current.read_bytes())
    raw[20] ^= 8
    current.write_bytes({"short": b"x", "bit": raw, "oversize": bytes(5000)}[damage])
    assert slot.describe()["status"] == "backup"
    assert slot.load(old) == first
    with pytest.raises(ValueError):
        slot.load(latest)
    with pytest.raises(ValueError):
        slot.save(third, latest)
    slot.save(third, old)
    assert slot.load(slot.describe()["revision"]) == third
    current.write_bytes(b"bad")
    assert slot.load(old) == first
    (root / f"{slot.key}.0").write_bytes(b"bad")
    assert slot.describe()["status"] == "damaged"
    with pytest.raises(ValueError):
        slot.save(first, "")


def test_quota_and_parallel_writers_are_bounded(slot, monkeypatch):
    monkeypatch.setattr(saves, "MAX_FILES", 2)
    slot.save(race(), "")
    current = slot.describe()["revision"]
    slot.save(race(), current)
    with pytest.raises(OSError):
        replace(slot, slot=2).save(race(), "")
    with pytest.raises(ValueError):
        slot.save(race(), current)
    with slot._folder(write=True), pytest.raises(BlockingIOError):
        slot.save(race(), slot.describe().get("revision", ""))
    slot.save(race(), slot.describe()["revision"])


def test_resaving_the_good_copy_repairs_a_damaged_generation(slot):
    flight = race()
    slot.save(flight, "")
    revision = slot.describe()["revision"]
    slot.save(race(), revision)
    (slot.storage / "saves" / f"{slot.key}.1").write_bytes(b"bad")
    assert slot.describe()["status"] == "backup"
    slot.save(flight, revision)
    info = slot.describe()
    assert info["status"] == "saved" and info["revision"] != revision
    assert slot.load(info["revision"]) == flight


@pytest.mark.parametrize("unsafe", ["file-link", "hardlink", "fifo", "dir-link", "public", "public-file"])
def test_reject_links_shared_files_and_nonprivate_storage(slot, tmp_path, unsafe):
    outside = tmp_path / "other"
    outside.write_bytes(b"private")
    folder = slot.storage / "saves"
    if unsafe == "dir-link":
        folder.symlink_to(tmp_path)
    else:
        folder.mkdir(mode=0o700)
        dst = folder / f"{slot.key}.0"
        match unsafe:
            case "fifo":
                os.mkfifo(dst)
            case "file-link":
                dst.symlink_to(outside)
            case "hardlink":
                dst.hardlink_to(outside)
            case "public":
                folder.chmod(0o755)
            case "public-file":
                dst.touch()
                dst.chmod(0o644)
    assert slot.describe()["status"] == "unavailable"
    with pytest.raises(OSError):
        slot.save(race(), "")
    assert outside.read_bytes() == b"private"


@pytest.fixture
def guest(tmp_path):
    # Actual C import/export code on a socket pair. No VM or renderer.
    binary = tmp_path / "test"
    subprocess.run(
        ["cc", "-I", ROOT / "examples/slipstream", "-x", "c", "-", "-o", binary, "-Wall", "-Werror", "-lm"],
        check=True,
        input=b"""
#include "flight_state.h"
int main(void) {
    struct flight s = start;
    if (exchange_flight(0, &s, PLAY) || exchange_flight(0, &s, IMPORT)) return 1;
    if (exchange_flight(0, &s, PARK) || exchange_flight(0, &s, PLAY)) return 2;
    return exchange_flight(0, &s, IMPORT) == 0 ? 3 : 0;
}
""",
    )

    def restore(flight, *, success=True):
        a, b = socket.socketpair()
        with a, b, subprocess.Popen([binary], stdin=b) as child:
            b.close()
            a.settimeout(2)
            a.sendall(flight * 2)  # Import, then try to overwrite a played guest.
            assert child.wait(timeout=2) == (0 if success else 1)
            reply = b"VXF1 " + flight.hex().encode() + b"\n"
            assert a.recv(2048) == b"VXF1 \n" + (reply * 3 if success else b"")

    return restore


def test_guest_protocol_refuses_invalid_flights(guest):
    guest(race(x=float("nan")), success=False)
    guest(bytes(64), success=False)


async def test_guest_exchange_requires_exact_receipt_and_rejects_wrong_build():
    flight = race()
    link = SimpleNamespace(stdout=asyncio.StreamReader(), stdin=Mock(drain=AsyncMock()))
    link.stdout.feed_data(b"1 0 0 0 0 0 0 0 0 0\nVXF1 " + flight.hex().encode() + b"\nVXF1 bad\n")
    assert await saves.exchange(link, restore=flight) == flight
    link.stdin.write.assert_called_once_with(struct.pack("<II", 64, 0x80000040) + flight)
    with pytest.raises(ConnectionError):
        await saves.exchange(link, play=True)
    with pytest.raises(ValueError):
        await saves.verify_guest(AsyncMock(script=AsyncMock(return_value="old")), "vm", BUILD)


async def test_save_aware_guest_must_match_exact_installed_game_and_course(tmp_path, monkeypatch):
    monkeypatch.setattr(saves.slipstream, "GAME", tmp_path)
    binary = tmp_path / "game-1080"
    shader = tmp_path / "flight.frag"
    binary.write_bytes(b"old game")
    assert saves.build_id() is None
    binary.write_bytes(b"game (flight-save-v1)")
    shader.write_bytes(b"original course")
    build = saves.build_id()
    # LIBRARY_RUNTIME installs the binary as flight and wraps it with a shell script.
    shutil.copyfile(binary, tmp_path / "flight")

    async def report(vm, script, **options):
        assert vm == "fresh" and options["timeout"] <= 3
        assert script.startswith("cd /opt/quay && ")
        args = script.split(" && ")[1].split()
        return await asyncio.to_thread(subprocess.check_output, args, cwd=tmp_path, text=True)

    engine = SimpleNamespace(script=report)
    await saves.verify_guest(engine, "fresh", build)
    shader.write_bytes(b"updated course")
    assert saves.build_id() != build
    with pytest.raises(ValueError, match="build changed"):
        await saves.verify_guest(engine, "fresh", build)


async def test_account_save_then_service_exit_then_racing_restores(monkeypatch):
    payload = race()
    started, resume = asyncio.Event(), asyncio.Event()

    class Guest(fx.Machine):
        save_build = BUILD
        flight = None

        async def stream(self, ws, **kw):
            self.flight = payload
            await super().stream(ws, **kw)

        async def restore_flight(self, flight):
            assert self.flight is None
            started.set()
            await resume.wait()
            self.flight = flight

    monkeypatch.setattr(fx, "Machine", Guest)
    monkeypatch.setattr(saves, "build_id", lambda: BUILD)
    async with fx.stack(b"picture") as stack, fx.Browser(stack) as alice, fx.Browser(stack) as bob:
        write(
            stack.config,
            {"apps": [], "virtax_range": True, "virtax_slipstream": True, "virtax_slipstream_saves": True},
        )
        for browser, name in ((alice, "alice"), (bob, "bob")):
            assert (await browser.sign_in(name, invite=stack.invite()))[0] in (302, 303)
        status, data, ws = await alice.launch(GAME, 1080)
        assert status == 200 and await fx.frame(ws)
        user = (await (await alice.refresh()).json())["player"]
        room, task = stack.rooms[user, GAME]
        sid = data["session"]["sid"]
        assert "progress" not in data["standby"]["range"]
        await ws.close()
        async with asyncio.timeout(3):
            while True:
                _, public = await alice.library()
                progress = public["standby"][GAME]["progress"]
                if progress["canSave"]:
                    break
                await asyncio.sleep(0.01)
        request = {"sid": sid, "park": progress["park"], "revision": ""}
        assert (await bob.api("save", request))[0] == 409
        assert (await alice.api("save", request | {"park": "0" * 16}))[0] == 409
        assert (await alice.api("save", request | {"player": BOB}))[0] == 400
        assert (await alice.post("/api/save", request, csrf=False)).status == 403
        with monkeypatch.context() as patch:
            patch.setattr(saves.Slot, "save", Mock(side_effect=OSError(errno.ENOSPC, "full")))
            assert (await alice.api("save", request))[0] == 409
        assert room.phase == "paused" and room.machine.flight == payload
        before = request
        again = await alice.stream(sid)
        assert await fx.frame(again)
        assert (await alice.api("save", before))[0] == 409
        await again.close()
        async with asyncio.timeout(3):
            while not room.park:  # noqa: ASYNC110
                await asyncio.sleep(0.01)
        assert room.park != before["park"]
        assert (await alice.api("save", before))[0] == 409
        request = before | {"park": room.park}
        status, saved = await alice.api("save", request)
        assert status == 200
        revision = saved["standby"][GAME]["progress"]["revision"]
        assert payload[-16:].hex() not in json.dumps(saved)
        assert "flight" not in json.loads((room.directory / "state.json").read_text())
        assert (await bob.library())[1]["standby"][GAME]["progress"]["status"] == "empty"
        assert (await alice.api("save", request))[0] == 409
        room.stop()
        await task
        await stack.stop()
        await stack.start()
        assert (await alice.library())[1]["standby"][GAME]["progress"]["canLoad"]
        assert (await alice.api("standby", {"id": GAME, "enabled": True}))[0] == 200
        ready = await alice.ready(GAME)
        command = {"id": GAME, "ticket": ready["ticket"], "fps": 60, "height": 1080, "loadFlight": revision}
        assert (await alice.api("start", command | {"loadFlight": "0" * 16}))[0] == 409
        one = asyncio.create_task(alice.api("start", command))
        await asyncio.wait_for(started.wait(), 3)
        second, _ = stack.rooms[user, GAME]
        assert not second.session
        local = standby.Standby(game=GAME)
        local.socket = second.directory / "game.sock"
        with pytest.raises(ValueError):
            await local.claim(ready["ticket"], 60)
        with pytest.raises(ValueError):
            await local.disable(ready["ticket"])
        two = asyncio.create_task(alice.api("start", command))
        resume.set()
        assert (await one)[0] == 200 and (await two)[0] == 409
        assert second.machine.flight == payload
        assert second.session["sid"] != sid


@pytest.mark.parametrize("outcome", ["accepted", "rejected", "cancelled"])
async def test_claim_keeps_the_selected_revision_until_import_finishes(slot, monkeypatch, outcome):
    payload = race()
    revision = slot.save(payload, "")
    other = replace(slot)
    vm = standby.Standby(game=GAME)
    vm.saves = slot
    monkeypatch.setattr(vm, "state", lambda: {"saveBuild": slot.build})

    async def importing(action, data):
        assert action == "claim" and bytes.fromhex(data["flight"]) == payload
        # A writer that exported earlier may still be finishing in another library.
        assert other.load(revision) == payload
        with pytest.raises(BlockingIOError):
            other.save(race(), revision)
        if outcome == "rejected":
            raise ValueError("Guest refused")
        if outcome == "cancelled":
            raise asyncio.CancelledError

    monkeypatch.setattr(vm, "request", request := AsyncMock(side_effect=importing))
    if outcome == "accepted":
        await vm.claim("ticket", 60, load=revision)
    else:
        with pytest.raises(ValueError if outcome == "rejected" else asyncio.CancelledError):
            await vm.claim("ticket", 60, load=revision)
    other.save(race(), revision)
    with pytest.raises(ValueError, match="changed"):
        await vm.claim("ticket", 60, load=revision)
    assert request.await_count == 1


@pytest.mark.parametrize("codec", ["av1", "h264", "h264-52"])
async def test_loaded_flight_skips_the_opening_and_encodes_a_new_keyframe(monkeypatch, codec):
    machine = flight_vm.FlightMachine(save_build=BUILD)
    machine.vm = "clean"
    machine.engine = AsyncMock()
    machine.clean = flight_vm.HEADER.ljust(flight_vm.PICTURE, b"\0")
    machine.pause = AsyncMock()
    machine.resume = AsyncMock()
    video = machine.video
    payload = race()
    monkeypatch.setattr(saves, "verify_guest", verify := AsyncMock())
    monkeypatch.setattr(saves, "exchange", AsyncMock(return_value=payload))
    monkeypatch.setattr(asyncio.get_running_loop(), "sock_sendall", AsyncMock())
    monkeypatch.setattr(flight_vm.slipstream, "read_monitor", AsyncMock())
    monkeypatch.setattr(
        flight_vm.slipstream, "library_serial", lambda raw: 0 if raw is machine.clean else 1
    )

    @asynccontextmanager
    async def tunnel(*args):
        yield None

    async def packets(reader):
        yield b"opening"
        yield b"played"

    starts = []

    @asynccontextmanager
    async def encoder(*args, **kwargs):
        starts.append(args)
        yield SimpleNamespace(stdout=None, returncode=None)

    monkeypatch.setattr(flight_vm.slipstream, "tunnel", tunnel)
    monkeypatch.setattr(flight_vm.slipstream, "process", encoder)
    monkeypatch.setattr(flight_vm.gamecast, "ivf_frames", packets)
    monkeypatch.setattr(flight_vm.avc, "access_units", packets)
    try:
        await machine.prime(fps=60, codec=codec, quality="balanced")
        verify.assert_awaited_once_with(machine.engine, machine.vm, BUILD)
        assert "expr:eq(n,1)" in starts[0] and "-forced-idr" in starts[0]
        assert video.opening.endswith(b"opening")
        await machine.restore_flight(payload)
        assert video.opening is None and machine.flight == payload
        state = flight_vm.FlightState()
        state.history[1] = b"race"
        state.changed.set()
        first = []

        async def receive(ws, fps, pending, frames, **kwargs):
            first.append(await anext(frames))
            await frames.aclose()

        monkeypatch.setattr(flight_vm.gamecast, "send_frames", receive)
        await video.send(None, state, Mock(), codec, None, 60, None, flight_vm.SIZE, bitrate=18)
        assert first == [b"raceplayed"] and len(starts) == 1
    finally:
        await video.close()


async def test_restore_rejects_a_welcome_screen_before_claim(monkeypatch):
    @asynccontextmanager
    async def tunnel(*args):
        yield None

    machine = flight_vm.FlightMachine(save_build=BUILD)
    machine.vm = "fresh"
    machine.engine = AsyncMock()
    machine.video.opening = b"welcome"
    machine.video.close = AsyncMock()
    monkeypatch.setattr(flight_vm.slipstream, "tunnel", tunnel)
    monkeypatch.setattr(saves, "exchange", AsyncMock(return_value=None))
    with pytest.raises(ValueError, match="did not restore"):
        await machine.restore_flight(race())
    assert machine.flight is None and machine.video.opening is None
    machine.video.close.assert_awaited_once()


@pytest.mark.parametrize("result", ["different", "timeout", "welcome"])
async def test_a_failed_import_retires_only_the_unclaimed_copy(tmp_path, slot, result):
    payload = race()
    slot.save(payload, "")
    revision = slot.describe()["revision"]
    guest = SimpleNamespace(save_build=BUILD, flight=None)

    async def restore(data):
        assert data == payload
        if result == "timeout":
            raise TimeoutError
        if result == "different":
            guest.flight = race()  # Same score and position, different private marker.

    guest.restore_flight = AsyncMock(side_effect=restore)
    service = vm_service.VMService(tmp_path, "ticket", guest, game=GAME, player=ALICE)
    service.publish("ready")
    request = {"ticket": "ticket", "fps": 60, "flight": payload.hex(), "build": BUILD}
    for invalid in ({"ticket": "stale"}, {"build": "b" * 64}, {"flight": "00"}):
        with pytest.raises(web.HTTPConflict):
            await service.claim(SimpleNamespace(json=AsyncMock(return_value=request | invalid)))
        assert service.phase == "ready" and not service.stopping
    guest.restore_flight.assert_not_called()
    with pytest.raises(web.HTTPConflict):
        await service.claim(SimpleNamespace(json=AsyncMock(return_value=request)))
    assert service.phase == "releasing" and service.stopping and service.session is None
    assert slot.load(revision) == payload


@pytest.mark.parametrize("owner, game", [(None, GAME), (ALICE, "range")])
async def test_demo_owner_and_unsupported_games_cannot_claim_or_export_saves(tmp_path, owner, game):
    machine = SimpleNamespace(save_build=BUILD, flight=race())
    service = vm_service.VMService(tmp_path, "ticket", machine, game=game, player=owner)
    service.publish("ready")
    request = {"ticket": "ticket", "fps": 60, "flight": machine.flight.hex(), "build": BUILD}
    with pytest.raises(web.HTTPConflict):
        await service.claim(SimpleNamespace(json=AsyncMock(return_value=request)))
    await service.claim(SimpleNamespace(json=AsyncMock(return_value={"ticket": "ticket", "fps": 60})))
    assert not service.park and "saveBuild" not in json.loads((tmp_path / "state.json").read_text())
    with pytest.raises(web.HTTPConflict):
        await service.export(SimpleNamespace(json=AsyncMock(return_value={"sid": service.session["sid"]})))


@pytest.mark.parametrize("fault", ["full", "stale", "damaged", "replaced", "build", "reconnected", None])
async def test_release_only_after_a_matching_durable_save(monkeypatch, fault):
    payload = race()

    class Guest(fx.Machine):
        save_build = BUILD
        flight = payload

    monkeypatch.setattr(fx, "Machine", Guest)
    monkeypatch.setattr(saves, "build_id", lambda: BUILD)
    async with fx.stack(b"picture", max_vms=1) as stack, fx.Browser(stack) as alice:
        write(stack.config, {"apps": [], "virtax_slipstream": True, "virtax_slipstream_saves": True})
        assert (await alice.sign_in("alice", invite=stack.invite([GAME])))[0] in (302, 303)
        status, state, ws = await alice.launch(GAME, 1080)
        assert status == 200 and await fx.frame(ws)
        player = (await (await alice.refresh()).json())["player"]
        room, task = stack.rooms[player, GAME]
        assert (
            room.keep and not (await alice.library())[1]["standby"][GAME]["progress"]["canSaveAndRelease"]
        )
        await ws.close()
        async with asyncio.timeout(3):
            while not room.park or room.using.locked():  # noqa: ASYNC110
                await asyncio.sleep(0.01)
        status, data = await alice.library()
        slot = data["standby"][GAME]["progress"]
        assert slot["canSaveAndRelease"] and slot["canSave"]
        request = dict(sid=state["session"]["sid"], park=slot["park"], revision="", release=True)
        for extra in ({"release": 1}, {"release": "true"}, {"flight": payload.hex()}):
            assert (await alice.api("save", request | extra))[0] == 400
        assert (await alice.post("/api/save", request, csrf=False)).status == 403

        commit = saves.Slot.save

        def intercepted(store, data, revision):
            if fault == "full":
                raise OSError(errno.ENOSPC, "full")
            result = commit(store, data, revision)
            if fault == "damaged":
                (store.storage / "saves" / (store.key + ".0")).write_bytes(b"broken")
            if fault == "replaced":
                commit(store, race(), result)
            if fault == "reconnected":
                # An attachment through another library process changes the pause, even
                # if the current sid and the visible score remain the same.
                room.park = secrets.token_hex(8)
            return result

        monkeypatch.setattr(saves.Slot, "save", intercepted)
        if fault == "stale":
            request["revision"] = "0" * 16
        if fault == "build":
            monkeypatch.setattr(saves, "build_id", lambda: "b" * 64)
        status, result = await alice.api("save", request)
        assert payload[-16:].hex() not in json.dumps(result)
        if fault:
            assert status == 409 and room.phase == "paused" and not room.stopping
            assert room.machine.flight == payload and room.keep and not task.done()
            reconnect = await alice.stream(request["sid"])
            try:
                assert await fx.frame(reconnect)
            finally:
                await reconnect.close()
        else:
            assert status == 200
            await asyncio.wait_for(task, 5)
            assert not room.keep and room.stopping and "close" in room.machine.calls
            slot = (await alice.library())[1]["standby"][GAME]["progress"]
            assert slot["canLoad"] and not slot["canSaveAndRelease"]
            assert slot["status"] == "saved" and slot["hits"] == 1 and slot["gates"] == 2
            assert (await alice.api("save", request))[0] == 409


async def test_release_requires_the_actual_flight_and_an_idle_viewer(tmp_path):
    payload = race()
    service = vm_service.VMService(
        tmp_path, "ticket", SimpleNamespace(save_build=BUILD, flight=payload), game=GAME, player=ALICE
    )
    service.session = {"sid": "current"}
    service.publish("paused")
    command = dict(sid="current", park=service.park, build=BUILD, flight=payload.hex())

    async def release(**changes):
        return await service.release_saved(SimpleNamespace(json=AsyncMock(return_value=command | changes)))

    for bad in ({"sid": "old"}, {"park": "old"}, {"build": "c" * 64}, {"flight": race().hex()}):
        with pytest.raises(web.HTTPConflict):
            await release(**bad)
    async with service.using:
        with pytest.raises(web.HTTPConflict):
            await release()
    service.viewer = object()
    with pytest.raises(web.HTTPConflict):
        await release()
    service.viewer = None
    assert service.phase == "paused" and not service.stopping
    assert (await release()).status == 204
    assert service.phase == "releasing" and service.stopping and not service.session
    with pytest.raises(web.HTTPConflict):
        await release()


def test_release_pins_the_verified_generation_while_the_vm_checks_the_pause(slot):
    payload = race()
    rev = slot.save(payload, "")
    assert rev == slot.save(payload, rev) == slot.describe()["revision"]
    with slot.pinned(rev) as saved:
        assert saved == payload
        with pytest.raises(BlockingIOError):
            slot.save(race(), rev)
    slot.save(race(), rev)
    with pytest.raises(ValueError):
        with slot.pinned(rev):
            pytest.fail("A different save must not release the VM")


async def test_release_is_unavailable_on_older_services(slot, monkeypatch):
    vm = standby.Standby(game=GAME)
    vm.saves = slot
    state = {"phase": "paused", "park": "now", "saveBuild": slot.build}
    monkeypatch.setattr(vm, "state", lambda: state)
    monkeypatch.setattr(vm, "request", request := AsyncMock(return_value=race()))
    assert vm.progress(state)["canSave"] and not vm.progress(state)["canSaveAndRelease"]
    with pytest.raises(ValueError, match="save in place"):
        await vm.save("sid", "now", "", release=True)
    request.assert_not_called()
    await vm.save("sid", "now", "")
    request.assert_awaited_once_with("export", {"sid": "sid", "park": "now", "build": slot.build})
    assert slot.describe()["status"] == "saved"


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("unsafe", ["link", "hardlink", "public", "fifo"])
def test_refuse_to_replace_an_unsafe_save_staging_entry(slot, tmp_path, unsafe, legacy):
    game = race()
    revision = slot.save(game, "")
    outside = tmp_path / "other"
    outside.write_bytes(b"untouched")
    path = slot.storage / "saves" / (saves.STAGING if legacy else slot.staging)
    match unsafe:
        case "link":
            path.symlink_to(outside)
        case "hardlink":
            path.hardlink_to(outside)
        case "public":
            path.touch()
            path.chmod(0o644)
        case "fifo":
            os.mkfifo(path, mode=0o600)
    before = path.lstat()
    with pytest.raises(PermissionError):
        slot.save(race(), revision)
    assert os.path.samestat(before, path.lstat())
    assert slot.load(revision) == game and outside.read_bytes() == b"untouched"


def test_recheck_the_game_grant_on_save_and_load(slot):
    data = race()
    revision = slot.save(data, "")
    identity.write(slot.storage, {"player": slot.player, "role": "player", "games": ["range"]})
    assert slot.describe()["status"] == "unavailable"
    with pytest.raises(PermissionError):
        slot.save(race(), revision)
    with pytest.raises(PermissionError):
        slot.load(revision)
    identity.write(slot.storage, {"player": slot.player, "role": "player", "games": [GAME]})
    assert slot.load(revision) == data
