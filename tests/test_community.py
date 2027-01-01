"""Discoveries are names. Only a clean builder can turn them into a shared start."""

import fcntl
import os
import re
import shutil
import threading
from unittest.mock import AsyncMock, Mock

import pytest

from serve.game import ROOT
from serve.storage import InUse, atomic_json
from serve.virtax import IMAGE, boot_spec
from tools import slipstream
from tools.launcher import community, flight_cache, flight_shared, flight_vm, identity, standby, worker
from tools.launcher.flight_shared import FlightStore
from tools.launcher.library import Library, read, write
from tools.launcher.server import configured_games

AURORA, TEMPEST, BOTH = 1, 2, 3
PREFIX = "ptm-0123456789"


@pytest.fixture
def host(tmp_path, monkeypatch):
    """A builder whose checkpoints are the right size but contain no VM."""
    game = tmp_path / "game"
    game.mkdir()
    (game / "game-1080").write_bytes(b"program")
    (game / "flight.frag").write_bytes(b"shader")
    monkeypatch.setattr(slipstream, "GAME", game)
    store = FlightStore(tmp_path / "community")
    monkeypatch.setattr(flight_shared, "STORE", store)
    monkeypatch.setattr(community, "graphics_cards", lambda: [["GPU-1", "bios", "firmware"]])
    store.check_resources = Mock()
    store.system = {"driver": 1}
    store.identity = lambda: store.system
    store.rehearse = AsyncMock()
    serial = iter(range(1, 100))

    async def produce(effects, expected):
        source = tmp_path / "source"
        shutil.rmtree(source, ignore_errors=True)
        source.mkdir()
        spec = boot_spec(None, flight_shared.arguments(effects))
        name = f"{PREFIX}-p{next(serial):06x}"
        for file in flight_cache.FILES:
            (source / file).write_bytes(b"clean")
        for file, size in (("boot.ext4", spec["disk_mib"]), ("ram.raw", slipstream.LIBRARY_MEMORY)):
            os.truncate(source / file, size << 20)
        machine = PREFIX + "-s111222"
        atomic_json(
            source / "config.json",
            {
                "name": name,
                "format": 4,
                "data": [],
                "vgpu_memory_mib": 256,
                "machine": {
                    "name": machine,
                    "disk": machine,
                    "data": None,
                    "network": PREFIX,
                    "command": spec["command"],
                    "cpus": 2,
                    "memory_mib": slipstream.LIBRARY_MEMORY,
                },
                "disk": {"name": machine, "image": {"reference": IMAGE}, "size_mib": spec["disk_mib"]},
            },
        )
        pictures = {n: n[0] * 64 for n in store.names(effects)}
        cache = source / "cache/GLCache"
        cache.mkdir(parents=True)
        for file in ("a.bin", "a.toc", "other"):
            (cache / file).write_bytes(b"driver")

        def fill(path):
            flight_cache.copy(source, path, 0o400)
            flight_shared.pack(source / "cache", path / flight_shared.DRIVER)

        return store.save(fill, name, "a" * 64, effects, expected, pictures)

    store.produce = produce
    return store


def current():
    with flight_shared.STORE.pinned() as point:
        return point and (point.folder.name[:7], point.effects)


async def grow(*masks):
    for mask in masks:
        flight_shared.STORE.submit(mask)
        await flight_shared.STORE.build()


def test_variants_match_the_game():
    source = (ROOT / "examples/slipstream/flight.c").read_text()
    assert tuple(n.lower() for n in re.findall(r'"#define (\w+)\\n"', source)) == FlightStore.variants
    shader = (ROOT / "examples/slipstream/flight.frag").read_text()
    assert all(f"#ifdef {name.upper()}" in shader for name in FlightStore.variants)


@pytest.mark.parametrize("value", [-1, 4, True, "1", None, 1.0, 1 << 40])
def test_guests_can_only_name_known_variants(host, value):
    with pytest.raises(ValueError, match="Unknown"):
        flight_shared.STORE.submit(value)
    assert not flight_shared.STORE.root.exists()


async def test_a_report_is_checked_before_it_becomes_a_discovery():
    seen = []
    state = flight_vm.FlightState(seen.append)
    link = AsyncMock()
    row = b"1 0 0 0 0 0 0 0 0 0 1 %d 0 8333\n"
    link.stdout.readline.side_effect = [row % 0, row % 1, row % 1, row % 3, row % 2, row % 9]
    with pytest.raises(ValueError, match="Unknown"):
        await state.receive(link)
    assert seen == [1, 3]
    link.stdout.readline.side_effect = [b"1 0 0 0 0 0 0 0 0 0 1 1\n"]
    with pytest.raises(ValueError):
        await flight_vm.FlightState(seen.append).receive(link)
    # The ordinary game has ten fields and no way to report anything.
    plain = flight_vm.FlightState()
    link.stdout.readline.side_effect = [b"1 0 0 0 0 0 0 0 0 0\n", b""]
    with pytest.raises(ConnectionError):
        await plain.receive(link)
    assert 1 in plain.history and seen == [1, 3]


def test_concurrent_hints_are_one_bounded_set_of_empty_files(host):
    threads = [threading.Thread(target=flight_shared.STORE.submit, args=(1 + i % 3,)) for i in range(48)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    files = list((flight_shared.STORE.root / "hints").iterdir())
    assert len(files) == len(FlightStore.variants)
    assert not any(f.stat().st_size for f in files)
    assert flight_shared.STORE.pending()[0] == BOTH
    # Names planted by another program are never read as a discovery.
    files[0].unlink()
    files[0].symlink_to(files[1])
    (flight_shared.STORE.root / "hints" / "anything").write_text("aurora")
    assert flight_shared.STORE.pending()[0].bit_count() == 1


@pytest.mark.parametrize("mode", community.MODES)
def test_only_opted_in_players_contribute(host, mode):
    machine = flight_vm.FlightMachine(shared=mode)
    machine.discovered(AURORA)
    machine.discovered(AURORA)
    if mode == "contribute":
        assert flight_shared.STORE.pending()[0] == AURORA
        machine.discovered(BOTH)
        assert flight_shared.STORE.pending()[0] == BOTH
    else:
        assert not flight_shared.STORE.root.exists()


def test_the_host_setting_is_off_by_default_and_checked(tmp_path):
    catalog = Library(tmp_path / "config", tmp_path / "state")
    settings = {"apps": [], "virtax_slipstream": True}
    assert community.configured(settings) == "off"
    for value in (True, "yes", None):
        write(catalog.config, {**settings, "virtax_shared_shaders": value})
        with pytest.raises(ValueError, match="virtax_shared_shaders"):
            configured_games(*catalog.load()[:2])
    write(catalog.config, {**settings, "virtax_shared_shaders": "use"})
    assert len(configured_games(*catalog.load()[:2])) == 1
    with pytest.raises(ValueError):
        flight_vm.FlightMachine(shared="on")


@pytest.mark.parametrize("player,mode", [(None, "contribute"), ("u" + "0" * 12, "use")])
async def test_the_service_receives_only_the_mode(tmp_path, monkeypatch, player, mode):
    # The host's setting never opts in an invited player.
    config = tmp_path / "library.json"
    write(config, {"virtax_shared_shaders": "contribute"})
    start = AsyncMock(side_effect=OSError("stop here"))
    monkeypatch.setattr(standby.asyncio, "create_subprocess_exec", start)
    with pytest.raises(OSError, match="stop here"):
        unit = identity.unit(player, "slipstream") if player else "virtax-slipstream-test-1"
        await standby.Standby(unit, game="slipstream", config=config, player=player).enable()
    assert f"--setenv=VIRTAX_SHARED_SHADERS={mode}" in start.call_args.args


async def test_each_generation_adds_discoveries_and_sessions_keep_theirs(host):
    assert current() is None
    await flight_shared.STORE.build()
    assert current() == ("g000001", 0)
    with flight_shared.STORE.pinned() as alice:
        await grow(AURORA)
        with flight_shared.STORE.pinned() as bob:
            await grow(TEMPEST)
            assert current() == ("g000003", BOTH)
            # Alice's generation is neither current nor the rollback target.
            assert alice.effects == 0 and (alice.folder / "ram.raw").exists()
            assert bob.effects == AURORA and (bob.folder / "ram.raw").exists()
        flight_shared.STORE.evict()
        assert alice.folder.exists()
    flight_shared.STORE.evict()
    assert [p.name[:7] for p in flight_shared.STORE.generations()] == ["g000002", "g000003"]
    assert await flight_shared.STORE.build() is None
    assert not list((flight_shared.STORE.root / "hints").iterdir())
    for path in flight_shared.STORE.generations():
        assert path.stat().st_mode & 0o777 == 0o500
        assert all((path / f).stat().st_mode & 0o777 == 0o400 for f in FlightStore.files)


async def test_a_worker_gets_private_writable_copies(host, tmp_path):
    await flight_shared.STORE.build()
    with flight_shared.STORE.pinned() as point:
        cache = point.stage(tmp_path / "temp/local")
        # The driver's files are beside the worker's own catalog, never in it.
        assert cache == tmp_path / "temp/driver"
        assert sorted(p.name for p in cache.rglob("*.*")) == ["a.bin", "a.toc"]
        (cache / "GLCache/a.bin").write_bytes(b"player")
        copy = tmp_path / "temp/local/points" / point.name
        assert {p.name for p in copy.iterdir()} == set(flight_cache.FILES)
        (copy / "ram.raw").write_bytes(b"player")
    assert current() == ("g000001", 0)


def test_an_oversized_driver_cache_is_not_published(tmp_path, monkeypatch):
    (tmp_path / "a.bin").write_bytes(b"12345")
    monkeypatch.setattr(flight_shared, "DRIVER_BYTES", 4)
    with pytest.raises(RuntimeError, match="driver"):
        flight_shared.pack(tmp_path, tmp_path / "driver.tar")


@pytest.mark.parametrize("choice,expected", [(None, "shipped"), (False, False), ("own", "own")])
async def test_a_session_gets_the_shipped_driver_cache_unless_told_otherwise(monkeypatch, choice, expected):
    point = Mock(stage=Mock(return_value="shipped"))
    prepare = Mock()
    monkeypatch.setattr(worker, "prepare_monitor", prepare)
    monkeypatch.setattr(worker, "available_mib", lambda: 1 << 20)
    tools = Mock()
    tools.Worker.return_value.cleanup.return_value = []
    monkeypatch.setattr(worker, "gpu_tools", lambda name: tools)
    async with worker.flight_worker("renderer", point=point, driver_cache=choice):
        assert prepare.call_args.kwargs["driver_cache"] == expected
        assert prepare.call_args.kwargs["restore"] is True


@pytest.mark.parametrize("stage", ["produce", "rehearse", "publish"])
async def test_a_failed_or_interrupted_build_changes_nothing_for_players(host, monkeypatch, stage):
    await grow(AURORA)
    flight_shared.STORE.submit(TEMPEST)
    with monkeypatch.context() as broken:
        broken.setattr(flight_shared.STORE, stage, Mock(side_effect=RuntimeError("stopped")))
        with pytest.raises(RuntimeError, match="stopped"):
            await flight_shared.STORE.build()
        assert current() == ("g000001", AURORA)
    # A killed builder cannot clean up after itself. The next one does.
    left = flight_shared.STORE.root / "generations/.build-killed"
    left.mkdir(exist_ok=True)
    (left / "ram.raw").write_bytes(b"partial")
    left.chmod(0o500)
    await flight_shared.STORE.build()
    assert not left.exists()
    assert current() == ("g000002", BOTH)


async def test_a_crash_before_the_final_rename_keeps_the_old_generation(host, monkeypatch):
    await grow(AURORA)
    flight_shared.STORE.submit(TEMPEST)
    real = community.atomic_json
    with monkeypatch.context() as broken:

        def crash(path, data):
            if path.name == "state.json" and data["effects"] == BOTH:
                raise KeyboardInterrupt
            real(path, data)

        broken.setattr(community, "atomic_json", crash)
        with pytest.raises(KeyboardInterrupt):
            await flight_shared.STORE.build()
    assert current() == ("g000001", AURORA)
    await flight_shared.STORE.build()
    assert current()[1] == BOTH
    assert len(flight_shared.STORE.generations()) == 2


async def test_a_bad_variant_stops_after_two_attempts_and_keeps_the_good_one(host, monkeypatch):
    await grow(AURORA)
    flight_shared.STORE.submit(TEMPEST)
    produce = AsyncMock(side_effect=RuntimeError("does not compile"))
    monkeypatch.setattr(host, "produce", produce)
    for _ in range(community.ATTEMPTS):
        with pytest.raises(RuntimeError, match="compile"):
            await flight_shared.STORE.build()
    flight_shared.STORE.submit(TEMPEST)
    assert await flight_shared.STORE.build() is None
    assert produce.await_count == community.ATTEMPTS
    assert current() == ("g000001", AURORA)


@pytest.mark.parametrize("damage", ["file", "missing", "symlink", "manifest", "mode", "lease"])
async def test_a_damaged_generation_falls_back_and_is_rebuilt(host, damage):
    await grow(AURORA, TEMPEST)
    with flight_shared.STORE.pinned() as point:
        path = point.folder
    path.chmod(0o700)
    target = path / "state.bin"
    if damage == "file":
        target.chmod(0o600)
        target.write_bytes(b"other")
        target.chmod(0o400)
    elif damage == "missing":
        target.unlink()
    elif damage == "symlink":
        target.unlink()
        target.symlink_to(path / "gpu.bin")
    elif damage == "manifest":
        atomic_json(path / "manifest.json", {**read(path / "manifest.json"), "effects": 7})
    elif damage == "mode":
        target.chmod(0o600)
    else:
        (path / "lease").unlink()
    assert current() == ("g000001", AURORA)
    await flight_shared.STORE.build()
    assert current()[1] == BOTH


@pytest.mark.parametrize("text", ["oops", "[]", '{"current": "../../etc"}', "{}"])
async def test_a_damaged_state_file_means_an_ordinary_start(host, text):
    await flight_shared.STORE.build()
    (flight_shared.STORE.root / "state.json").write_text(text)
    assert current() is None


async def test_a_new_driver_or_game_never_reuses_old_state(host):
    await grow(BOTH)
    host.system["driver"] = 2
    assert current() is None
    # The same game keeps its validated set, and the builder compiles it anew.
    await flight_shared.STORE.build()
    assert current() == ("g000002", BOTH)
    (slipstream.GAME / "flight.frag").write_bytes(b"new shader")
    assert current() is None
    # A new game build starts with no discoveries.
    await flight_shared.STORE.build()
    assert current() == ("g000003", 0)


async def test_a_host_change_during_a_build_is_not_published(host, monkeypatch):
    async def change(path, expected):
        host.system["driver"] = 3

    monkeypatch.setattr(host, "rehearse", change)
    with pytest.raises(RuntimeError, match="changed"):
        await flight_shared.STORE.build()
    assert flight_shared.STORE.load_state()["current"] is None


async def test_rollback_returns_to_the_previous_generation_and_stays_there(host):
    await grow(AURORA, TEMPEST)
    flight_shared.STORE.rollback()
    assert current() == ("g000001", AURORA)
    flight_shared.STORE.submit(TEMPEST)
    assert await flight_shared.STORE.build() is None
    flight_shared.STORE.rollback()
    assert current() is None
    with pytest.raises(RuntimeError, match="no shared"):
        flight_shared.STORE.rollback()
    flight_shared.STORE.clear()
    assert not flight_shared.STORE.generations()
    await grow(BOTH)
    assert current() == ("g000001", BOTH)


async def test_a_restore_failure_retires_only_that_generation(host):
    await grow(AURORA)
    with flight_shared.STORE.pinned() as old:
        await grow(TEMPEST)
        old.invalidate()
        assert current()[1] == BOTH
    with flight_shared.STORE.pinned() as new:
        new.invalidate()
    assert current() == ("g000001", AURORA)


async def test_only_one_builder_runs(host):
    flight_shared.STORE.prepare_root()
    with (flight_shared.STORE.root / "build.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with pytest.raises(InUse):
            await flight_shared.STORE.build()


def test_pinned_copies_bound_the_disk(tmp_path, monkeypatch):
    store = FlightStore(tmp_path)
    monkeypatch.setattr(store, "generations", lambda: [None] * community.LIMIT)
    monkeypatch.setattr(community, "available_mib", lambda: 1 << 20)
    monkeypatch.setattr(community, "FREE_DISK", 0)
    with pytest.raises(RuntimeError, match="older generations"):
        store.check_resources()
    monkeypatch.setattr(community, "available_mib", lambda: 100)
    with pytest.raises(RuntimeError, match="memory"):
        store.check_resources()


@pytest.mark.parametrize("fault", ["picture", "compiled", "random", None])
async def test_test_forks_must_draw_every_variant_without_compiling(tmp_path, monkeypatch, fault):
    point = Mock(effects=BOTH, pictures={"aurora": "a", "tempest": "b"}, clone=AsyncMock())
    store = FlightStore(tmp_path)
    store.open = Mock(return_value=point)
    worker = Mock(return_value=AsyncMock())
    monkeypatch.setattr(flight_shared, "flight_worker", worker)
    engines = [AsyncMock(), AsyncMock()]
    for i, engine in enumerate(engines):
        engine.__aenter__.return_value = engine
        engine.reserve = Mock(return_value=f"fork{i}")
        engine.script.return_value = "same" if fault == "random" else str(i)
    monkeypatch.setattr(slipstream, "library_engine", Mock(side_effect=engines))
    drawn = {"aurora": "a", "tempest": "x" if fault == "picture" else "b"}
    check = AsyncMock(return_value=(drawn, TEMPEST if fault == "compiled" else 0))
    store.pictures = check
    if fault:
        with pytest.raises(RuntimeError, match="random" if fault == "random" else "restore"):
            await store.rehearse(tmp_path, "key")
    else:
        await store.rehearse(tmp_path, "key")
        assert check.await_count == point.clone.await_count == 2
        assert {call.args[0] for call in point.clone.await_args_list} == set(engines)


def test_pictures_ignore_only_the_frame_counter():
    header = slipstream.LIBRARY_HEADER
    screen = bytearray(header + bytes(slipstream.LIBRARY_PICTURE - len(header)))
    first = flight_shared.hidden(bytes(screen))
    screen[len(header) + 15] = 255
    assert flight_shared.hidden(bytes(screen)) == first
    screen[len(header) + 16] = 1
    assert flight_shared.hidden(bytes(screen)) != first
    with pytest.raises(RuntimeError):
        flight_shared.hidden(b"P6")


@pytest.mark.parametrize("broken", [False, True])
async def test_a_player_pins_a_fork_or_falls_back_to_a_cold_boot(host, monkeypatch, broken):
    await grow(AURORA, TEMPEST)
    clone = AsyncMock(return_value=b"opening", side_effect=RuntimeError("bad") if broken else None)
    monkeypatch.setattr(flight_shared.Snapshot, "clone", clone)
    boot = AsyncMock(return_value="fresh")
    monkeypatch.setattr(slipstream, "boot", boot)
    machine = flight_vm.FlightMachine(shared="use")
    machine.engine = AsyncMock()
    machine.engine.reserve = Mock(return_value="fork")
    machine.start_worker = AsyncMock()
    await machine.open()
    if broken:
        # The next player gets the previous generation. This one starts cold.
        boot.assert_awaited_once_with(machine.engine, library=True, effects=0)
        assert machine.vm == "fresh" and current() == ("g000001", AURORA)
        return
    boot.assert_not_awaited()
    assert machine.details["start"] == "Clean graphics checkpoint · 2 shared shaders"
    lease = os.open(machine.prepared.folder / "lease", os.O_RDONLY)
    try:
        with pytest.raises(BlockingIOError):
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        pinned = machine.prepared
        await machine.discard()
        with pytest.raises(BlockingIOError):
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        await machine.create()
        assert machine.prepared is pinned and clone.await_count == 2
        assert machine.start_worker.await_count == 2
        machine.start_worker.assert_awaited_with(pinned)
        await machine.close()
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        os.close(lease)
