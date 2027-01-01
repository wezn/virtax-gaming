"""The only reusable flight is an intact built-in start with no viewer."""

import hashlib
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
