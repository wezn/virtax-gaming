"""The only reusable flight is an intact built-in start with no viewer."""

import hashlib
import shlex
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, Mock, call

import pytest

from serve.storage import atomic_json, locked_dir
from serve.virtax import IMAGE, boot_spec
from tools import slipstream
from tools.launcher import flight_cache as cache
from tools.launcher import flight_vm

PREFIX = "ptm-0123456789"
POINT = PREFIX + "-p123456"


@pytest.fixture
def pristine(tmp_path, monkeypatch):
    monkeypatch.setattr(cache, "ROOT", tmp_path / "start")
    monkeypatch.setattr(cache, "VMM", tmp_path / "private worker's VMM")
    monkeypatch.setattr(cache, "recipe", lambda: {"version": 1})
    source = tmp_path / "builder"
    source.mkdir()
    spec = boot_spec(None, ("--library",))
    for f in cache.FILES:
        (source / f).write_bytes(b"clean")
    for file, size in (("boot.ext4", spec["disk_mib"]), ("ram.raw", slipstream.LIBRARY_MEMORY)):
        with (source / file).open("ab") as stream:
            stream.truncate(size << 20)
    atomic_json(
        source / "config.json",
        {
            "name": POINT,
            "format": 4,
            "data": [],
            "vgpu_memory_mib": 256,
            "machine": {
                "name": PREFIX + "-s111222",
                "disk": PREFIX + "-s111222",
                "data": None,
                "network": PREFIX,
                "command": spec["command"],
                "cpus": 2,
                "memory_mib": slipstream.LIBRARY_MEMORY,
            },
            "disk": {
                "name": PREFIX + "-s111222",
                "image": {"reference": IMAGE},
                "size_mib": spec["disk_mib"],
            },
        },
    )
    return source


def test_start_files_are_isolated_revalidated_and_private(pristine, tmp_path, monkeypatch):
    assert cache.current() is None
    (pristine / "other").write_bytes(b"unrelated")
    cache.publish(pristine, POINT, b"first", cache.recipe())
    point = cache.current()
    assert point.name == POINT
    assert cache.ROOT.stat().st_mode & 0o777 == 0o700
    assert all((cache.ROOT / f).stat().st_mode & 0o777 == 0o400 for f in cache.FILES)
    worker = tmp_path / "worker"
    point.stage(worker)
    copy = worker / "points" / POINT
    assert {p.name for p in copy.iterdir()} == set(cache.FILES)
    (copy / "ram.raw").write_bytes(b"simulation")
    assert (cache.ROOT / "ram.raw").stat().st_size == slipstream.LIBRARY_MEMORY << 20
    with locked_dir(cache.ROOT):
        assert cache.current() is None
    monkeypatch.setattr(cache, "recipe", lambda: {"version": 2})
    assert cache.current() is None
    with pytest.raises(ValueError, match="changed"):
        point.stage(tmp_path / "next")
    assert not (tmp_path / "next").exists()
    cache.publish(pristine, POINT, b"next", cache.recipe())
    point.invalidate()
    assert cache.current() and cache.current() != point
    cache.current().invalidate()
    assert cache.current() is None


@pytest.mark.parametrize("damage", ["symlink", "missing", "changed", "name", "malformed", "public"])
def test_skip_damaged_checkpoints(pristine, damage):
    cache.publish(pristine, POINT, b"first", cache.recipe())
    marker = cache.ROOT / "ready.json"
    target = cache.ROOT / "state.bin"
    if damage == "name":
        atomic_json(marker, {**cache.read(marker), "name": "../escape"})
    elif damage == "symlink":
        target.unlink()
        target.symlink_to(pristine / "state.bin")
    elif damage == "missing":
        target.unlink()
    elif damage == "changed":
        target.chmod(0o600)
        target.write_bytes(b"other")
        target.chmod(0o400)
    elif damage == "malformed":
        marker.write_text("oops")
    else:
        cache.ROOT.chmod(0o755)
    assert cache.current() is None


def test_wrong_guest_or_changed_recipe_cannot_replace_a_start(pristine):
    cache.publish(pristine, POINT, b"first", cache.recipe())
    point = cache.current()
    with pytest.raises(RuntimeError, match="changed"):
        cache.publish(pristine, POINT, b"later", {"version": 2})
    with pytest.raises(ValueError):
        cache.publish(pristine, "../point", b"later", cache.recipe())
    config = pristine / "config.json"
    data = cache.read(config)
    data["machine"]["command"] = ["other"]
    atomic_json(config, data)
    with pytest.raises(ValueError, match="configuration"):
        cache.publish(pristine, POINT, b"later", cache.recipe())
    assert cache.current() == point


async def test_restore_is_on_the_new_local_network_and_verifies_every_frame():
    point = cache.Checkpoint(POINT, hashlib.sha256(b"clean").hexdigest())
    engine = AsyncMock()
    engine.prefix, engine.net_serial = "new", 91
    engine.screen.side_effect = [b"clean", b"old"]
    assert await point.clone(engine, "guest") == b"clean"
    engine.api.assert_awaited_once_with(
        f"points/{POINT}/clone", {"name": "guest", "network": "new", "network_serial": 91}
    )
    with pytest.raises(RuntimeError, match="clean opening"):
        await point.clone(engine, "again")


@pytest.mark.parametrize("broken", [False, True])
async def test_flight_uses_an_unplayed_point_or_retries_in_a_new_worker(monkeypatch, broken):
    monkeypatch.setattr(Path, "is_file", lambda p: True)
    point = Mock()
    point.name = POINT
    point.clone = AsyncMock(return_value=b"clean")
    if broken:
        point.clone.side_effect = RuntimeError("bad screen")
    monkeypatch.setattr(cache, "current", lambda: point)
    monkeypatch.setattr(slipstream, "boot", AsyncMock(return_value="fresh"))
    machine = flight_vm.FlightMachine()
    machine.engine = AsyncMock()
    machine.engine.reserve = Mock(side_effect=["one", "two"])
    machine.start_worker = AsyncMock()
    closed = Mock()
    machine.stack.callback(closed)
    await machine.open()
    if broken:
        closed.assert_called_once()
        machine.engine.api.assert_not_awaited()
        point.invalidate.assert_called_once()
        assert machine.start_worker.await_count == 2
        machine.start_worker.assert_awaited_with()
        assert machine.vm == "fresh" and not machine.cloned
        return
    await machine.prepare()
    await machine.create()
    assert machine.cloned and machine.vm == "one"
    machine.engine.api.assert_awaited_once_with(f"points/{POINT}", delete=True)
    await machine.discard()
    closed.assert_called_once_with()
    await machine.create()
    assert machine.vm == "two"
    assert point.clone.await_count == 2
    assert machine.engine.api.await_args_list == [call(f"points/{POINT}", delete=True)] * 2
    assert machine.start_worker.await_args_list == [call(point), call(point)]
    machine.engine.capture.assert_not_awaited()
    slipstream.boot.assert_not_awaited()
    point.invalidate.assert_not_called()
    await machine.close()
    closed.assert_called_once()


async def test_retiring_private_point_cannot_invalidate_or_replace_builder(pristine, monkeypatch):
    cache.publish(pristine, POINT, b"clean", cache.recipe())
    monkeypatch.setattr(slipstream, "GAME", pristine)
    (pristine / "game").touch()
    (pristine / "flight.frag").touch()
    machine = flight_vm.FlightMachine(keep=False)
    machine.start_worker = AsyncMock()
    engine = machine.engine = AsyncMock()
    engine.prefix, engine.net_serial = "new", 91
    engine.reserve = Mock(return_value="one")
    engine.screen.return_value = b"clean"
    engine.api.side_effect = [{}, RuntimeError("worker disconnected")]
    with pytest.raises(RuntimeError, match="worker disconnected"):
        await machine.open()
    assert engine.api.await_args_list[-1] == call(f"points/{POINT}", delete=True)
    assert cache.current().name == POINT
    assert (cache.ROOT / "ram.raw").stat().st_size == slipstream.LIBRARY_MEMORY << 20
    await machine.close()


async def test_after_end_missing_start_falls_back_to_a_new_unplayed_worker(monkeypatch):
    monkeypatch.setattr(Path, "is_file", lambda p: True)
    point = Mock()
    point.name = POINT
    point.clone = AsyncMock(return_value=b"clean")
    monkeypatch.setattr(cache, "current", Mock(side_effect=[point, None]))
    monkeypatch.setattr(slipstream, "boot", AsyncMock(return_value="fresh"))
    machine = flight_vm.FlightMachine()
    machine.start_worker = AsyncMock()
    engine = machine.engine = AsyncMock()
    engine.reserve = Mock(return_value="one")
    engine.screen.return_value = flight_vm.PPM_HEADER + bytes(
        flight_vm.PPM_SIZE - len(flight_vm.PPM_HEADER)
    )
    engine.capture.return_value = "fresh-point", {}
    await machine.open()
    await machine.discard()
    await machine.create()
    assert machine.vm == "fresh" and not machine.cloned
    assert machine.prepared is None
    assert machine.start_worker.await_args_list == [call(point), call()]
    engine.capture.assert_awaited_once_with("fresh")
    point.clone.assert_awaited_once_with(engine, "one")
    await machine.close()


def test_optional_vmm_maps_only_the_sealed_boot_image(pristine, tmp_path, monkeypatch):
    cache.publish(pristine, POINT, b"clean", cache.recipe())
    point = cache.current()
    assert cache.restore_options(point) == (point,)
    cache.VMM.touch()
    monkeypatch.setattr(cache, "features", lambda binary: b"--gamecast-base ")
    assert cache.restore_options(point) == (point,)
    monkeypatch.setattr(cache, "features", lambda binary: b"--virgl-checkpoint-base <path>")
    mapped, ordinary = cache.restore_options(point)
    assert mapped.vmm == cache.VMM and ordinary.vmm is None
    installed = tmp_path / "installed"
    installed.write_text("real VMM")
    homes = [tmp_path / name for name in ("one", "two")]
    for home in homes:
        wrapper = home / "bin/virtax-vmm"
        wrapper.parent.mkdir(parents=True)
        wrapper.symlink_to(installed)
        mapped.stage(home)
        assert installed.read_text() == "real VMM"
        assert not wrapper.is_symlink() and wrapper.stat().st_mode & 0o777 == 0o700
        assert shlex.split(wrapper.read_text().splitlines()[1]) == [
            "exec",
            str(cache.VMM),
            "--virgl-checkpoint-base",
            str(cache.ROOT / "boot.ext4"),
            "$@",
        ]
        folder = home / "points" / POINT
        image = folder / "boot.ext4"
        assert image.stat().st_size == 512 and image.stat().st_mode & 0o777 == 0o600
        assert image.read_bytes() == cache.ticket(cache.ROOT / "boot.ext4")
        for name in cache.FILES:
            assert not (folder / name).samefile(cache.ROOT / name)
    first, other = [h / "points" / POINT for h in homes]
    for name in cache.FILES:
        assert not (first / name).samefile(other / name)
        (first / name).write_bytes(b"changed")
        assert (other / name).stat().st_size != len(b"changed")
    assert cache.current() == point
    assert (cache.ROOT / "boot.ext4").stat().st_size > 512


def test_private_disk_requires_the_expected_wrapper_and_a_stable_checkpoint(
    pristine, monkeypatch, tmp_path
):
    cache.publish(pristine, POINT, b"clean", cache.recipe())
    cache.VMM.touch()
    monkeypatch.setattr(cache, "features", lambda binary: b"--virgl-checkpoint-base <path>")
    point, _ = cache.restore_options(cache.current())
    home = tmp_path / "test"
    (home / "bin").mkdir(parents=True)
    wrapper = home / "bin/virtax-vmm"
    wrapper.write_text("keep this")
    with pytest.raises(RuntimeError, match="symlink"):
        point.stage(home)
    assert wrapper.read_text() == "keep this"
    (cache.ROOT / "boot.ext4").chmod(0o600)
    with pytest.raises(ValueError, match="changed"):
        point.stage(tmp_path / "next")


@pytest.mark.parametrize("fallback", [False, True])
async def test_failed_optional_vmm_retries_with_a_new_worker_and_original_copy(
    pristine, monkeypatch, fallback
):
    cache.publish(pristine, POINT, b"clean", cache.recipe())
    cache.VMM.touch()
    monkeypatch.setattr(cache, "features", lambda binary: b"--virgl-checkpoint-base <path>")
    monkeypatch.setattr(slipstream, "GAME", pristine)
    (pristine / "game").touch()
    (pristine / "flight.frag").touch()
    machine = flight_vm.FlightMachine()
    engine = machine.engine = AsyncMock()
    engine.prefix, engine.net_serial = "new", 9
    engine.reserve = Mock(side_effect=["one", "two"])
    engine.screen.return_value = b"clean"
    if fallback:
        engine.api.side_effect = [RuntimeError("cannot start VMM"), {}, {}]
    machine.start_worker = AsyncMock()
    await machine.open()
    calls = machine.start_worker.await_args_list
    assert calls[0].args[0].vmm == cache.VMM
    if fallback:
        assert calls[1].args[0].vmm is None and machine.vm == "two"
    else:
        assert len(calls) == 1 and machine.vm == "one"
    assert machine.details["privateBoot"] == (not fallback)
    assert machine.cloned and cache.current().name == POINT
    engine.api.assert_awaited_with(f"points/{POINT}", delete=True)
    await machine.close()


def test_capacity_checks_the_staged_vmm_identity_and_skips_symlinks(pristine, monkeypatch):
    from tools.launcher import vm_capacity

    features = Mock(return_value=b"--virgl-checkpoint-base <path>")
    monkeypatch.setattr(cache, "features", features)
    assert vm_capacity.checkpoint_vmm() is None
    cache.VMM.symlink_to(pristine / "state.bin")
    assert vm_capacity.checkpoint_vmm() is None
    features.assert_not_called()
    cache.VMM.unlink()
    cache.VMM.write_bytes(b"first build")
    first = vm_capacity.checkpoint_vmm()
    cache.VMM.write_bytes(b"second build")
    assert first and first != vm_capacity.checkpoint_vmm()


def test_staged_helper_keeps_the_vmm_process_name(tmp_path):
    # The service accounting and fault checks identify the VMM within
    # its private systemd unit by the Linux task name.
    binary = tmp_path / "source/target/release/virtax-vmm"
    binary.parent.mkdir(parents=True)
    binary.write_text(
        "#!/bin/sh\n"
        'if test "$1" = --help; then echo "--virgl-checkpoint-base PATH"; exit; fi\n'
        "cat /proc/$$/comm\n"
    )
    binary.chmod(0o700)
    subprocess.run(
        [
            "make",
            "-C",
            str(Path(__file__).resolve().parents[1] / "examples/slipstream"),
            "checkpoint-vmm",
            f"ROOT={tmp_path}",
            f"VIRTAX={tmp_path}/source",
        ],
        check=True,
    )
    staged = tmp_path / ".build" / cache.VMM.relative_to(slipstream.GAME.parent)
    assert subprocess.check_output([staged], text=True).strip() == "virtax-vmm"


@pytest.mark.parametrize("condition", ["removed", "worker", "clone", "frame", "mapped", "ok"])
async def test_capacity_restore_never_rebuilds_or_invalidates_the_clean_start(
    pristine, monkeypatch, condition
):
    cache.publish(pristine, POINT, b"clean", cache.recipe())
    if condition == "removed":
        (cache.ROOT / "ready.json").unlink()
    if condition == "mapped":
        cache.VMM.touch()
        monkeypatch.setattr(cache, "features", lambda binary: b"--virgl-checkpoint-base <path>")
    point = cache.current()
    monkeypatch.setattr(slipstream, "GAME", pristine)
    monkeypatch.setattr(slipstream, "boot", AsyncMock())
    (pristine / "game").touch()
    (pristine / "flight.frag").touch()
    machine = flight_vm.FlightMachine(prepared_only=True)
    machine.start_worker = AsyncMock()
    engine = machine.engine = AsyncMock()
    engine.prefix, engine.net_serial = "new", 9
    engine.reserve = Mock(return_value="new-guest")
    engine.screen.return_value = b"wrong" if condition == "frame" else b"clean"
    if condition == "worker":
        machine.start_worker.side_effect = RuntimeError("worker failed")
    if condition in ("clone", "mapped"):
        engine.api.side_effect = RuntimeError("clone failed")
    retired = Mock()
    machine.stack.callback(retired)
    try:
        if condition == "ok":
            await machine.open()
            assert machine.cloned
            engine.api.assert_awaited_with(f"points/{POINT}", delete=True)
        else:
            with pytest.raises(RuntimeError):
                await machine.open()
            assert not machine.cloned
    finally:
        await machine.close()
    retired.assert_called_once()
    assert machine.start_worker.await_count == int(condition != "removed")
    slipstream.boot.assert_not_awaited()
    assert cache.current() == point
