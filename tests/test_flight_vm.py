"""The small VirGL game shares the library but has its own HUD and input format."""

import asyncio
import struct
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from tools import gamecast, slipstream
from tools.launcher import flight_vm as flight
from tools.launcher import worker
from tools.launcher.library import Library, write
from tools.launcher.quality import AV1_DEEP, AVC_HIGH, STREAMS, options
from tools.launcher.server import configured_games


def test_guest_library_needs_no_host_command_and_preserves_existing_entries(tmp_path):
    catalog = Library(tmp_path / "config", tmp_path / "state")
    settings = {"apps": [], "virtax_range": True, "virtax_slipstream": True}
    write(catalog.config, settings)
    public = catalog.describe()["apps"]
    assert {a["id"] for a in public} == {"range", "slipstream"}
    assert all(a["vmOnly"] and "command" not in a for a in public)
    games = configured_games(*catalog.load()[:2])
    assert {vm.game: vm.spec.height for vm in games} == {"range": 1080, "slipstream": 1080}
    assert len({vm.socket for vm in games}) == 2
    settings["apps"] = [
        {"id": key, "name": key, "command": ["/bin/true"]} for key in ("range", "slipstream")
    ]
    write(catalog.config, settings)
    apps = catalog.load()[1]
    assert all(a.command == ("/bin/true",) for a in apps.values())
    assert [vm.game for vm in configured_games(settings, apps)] == ["range"]


def test_only_the_private_worker_uses_the_faster_monitor_and_a_copy_of_the_base(tmp_path):
    profile = tmp_path / "profile"
    cache = profile / "images/id"
    cache.mkdir(parents=True)
    write(cache / "config.json", {"reference": "test"})
    (cache / "base.ext4").write_bytes(b"clean image")
    installed = profile / "virtax-virgl"
    installed.write_text("normal monitor")
    renderer = tmp_path / "test build/virtax-virgl"
    renderer.parent.mkdir()
    renderer.touch()
    renderer.with_name("libvirglrenderer.so.1").touch()
    vm = SimpleNamespace(home=tmp_path / "flight", start=Mock())
    wrapper = vm.home / "bin/virtax-virgl"
    wrapper.parent.mkdir(parents=True)
    wrapper.symlink_to(installed)
    worker.prepare_monitor(vm, renderer, profile, "test")
    assert not wrapper.is_symlink() and wrapper.stat().st_mode & 0o777 == 0o700
    assert "export VIRTAX_GAMECAST=1" in wrapper.read_text()
    assert f"exec '{renderer}'" in wrapper.read_text()
    assert installed.read_text() == "normal monitor"
    base = vm.home / "images/id/base.ext4"
    assert base.read_bytes() == b"clean image"
    base.write_bytes(b"local change")
    assert (cache / "base.ext4").read_bytes() == b"clean image"
    vm.start.assert_called_once_with()
    with pytest.raises(RuntimeError, match="symlink"):
        worker.prepare_monitor(vm, renderer, profile, "test")
    with pytest.raises(RuntimeError, match="Cache"):
        worker.image_cache(profile, "unavailable")


def test_restored_worker_needs_no_copy_of_the_os_image(tmp_path):
    renderer = tmp_path / "virtax-virgl"
    renderer.touch()
    renderer.with_name("libvirglrenderer.so.1").touch()
    vm = SimpleNamespace(home=tmp_path / "restored", start=Mock())
    wrapper = vm.home / "bin/virtax-virgl"
    wrapper.parent.mkdir(parents=True)
    wrapper.symlink_to(renderer)
    worker.prepare_monitor(vm, renderer, tmp_path / "no-images", restore=True)
    assert not (vm.home / "images").exists()
    assert not wrapper.is_symlink()
    vm.start.assert_called_once_with()


@pytest.mark.parametrize("restore", [True, False])
async def test_worker_skips_base_only_after_staging_a_checkpoint(tmp_path, monkeypatch, restore):
    vm = Mock()
    vm.cleanup.return_value = []
    point = Mock() if restore else None
    renderer = tmp_path / "monitor"
    operations = []

    def prepare(machine, chosen, *, restore, driver_cache):
        assert driver_cache == tmp_path / "cache"
        assert machine is vm and chosen == renderer
        if restore:
            point.stage.assert_called_once()
        operations.append(restore)

    monkeypatch.setattr(worker.os, "geteuid", lambda: 1234)
    monkeypatch.setattr(worker, "gpu_tools", lambda _: SimpleNamespace(Worker=lambda *args: vm))
    monkeypatch.setattr(worker, "scratch", lambda _: tmp_path)
    monkeypatch.setattr(worker, "available_mib", lambda: 32768)
    monkeypatch.setattr(worker, "prepare_monitor", prepare)
    async with worker.flight_worker(renderer, point=point, driver_cache=tmp_path / "cache") as home:
        assert operations == [restore]
        if restore:
            point.stage.assert_called_once_with(home)
        assert home.is_dir()
    vm.cleanup.assert_called_once_with()
    assert not home.exists()


async def test_flight_reaps_its_private_worker_if_preparation_fails(tmp_path, monkeypatch):
    vm = Mock()
    vm.cleanup.return_value = []
    monkeypatch.setattr(worker.os, "geteuid", lambda: 1234)
    monkeypatch.setattr(worker, "gpu_tools", lambda _: SimpleNamespace(Worker=lambda *args: vm))
    monkeypatch.setattr(worker, "scratch", lambda _: tmp_path)
    monkeypatch.setattr(worker, "available_mib", lambda: 32768)
    with pytest.raises(RuntimeError, match="Build the library monitor"):
        async with worker.flight_worker(tmp_path / "missing"):
            pytest.fail("Cannot launch a VM without a monitor")
    vm.cleanup.assert_called_once_with()
    assert not list(tmp_path.iterdir())


def test_720p_uses_only_its_own_rate_ladder():
    assert set(STREAMS[720]) == {30, 60, 90, 120}
    assert options({"fps": "120"}, 720, 60)["fps"] == 120
    assert options({"fps": "120", "codec": "h264"}, 720, 120)["fps"] == 60
    assert options({"fps": "30", "codec": "h264", "quality": "high"}, 720, 60) == {
        "fps": 30,
        "codec": "h264",
        "quality": "high",
    }


@pytest.mark.parametrize("scaled,height", [(None, 720), (900, 720), (540, 540)])
def test_fast_avc_fits_a_software_decoder_and_every_other_mode_keeps_1080p(scaled, height):
    def output(codec, fps, size=None):
        args, _ = flight.encoding(codec, fps, 30, height=size)
        return args[args.index("-s:v") + 1] if "-s:v" in args else "native"

    assert output(AVC_HIGH, 120, scaled) == f"{height * 16 // 9}x{height}"
    assert output(AVC_HIGH, 60) == output("h264", 60) == "native"
    assert output("av1", 120) == output(AV1_DEEP, 120) == "native"


def test_refresh_changes_are_distinct_from_input_and_preserve_held_keys():
    writer = Mock()
    writer.transport.get_write_buffer_size.return_value = 0
    controls = flight.Controls(writer)
    controls.event(["key", "Space", True, 1])
    for fps in (60, 120, 120, 90, 60, 30):
        controls.set_rate(fps)
    controls.event(["key", "KeyA", True, 2])
    assert [struct.unpack("<II", call.args[0]) for call in writer.write.call_args_list] == [
        (1, 16),
        (120, 0x80000000),
        (90, 0x80000000),
        (60, 0x80000000),
        (2, 17),
    ]


def test_flight_sends_held_mask_without_duplicate_edges_or_stuck_restart():
    writer = Mock()
    writer.transport.get_write_buffer_size.return_value = 0
    controls = flight.Controls(writer)
    for event in (
        ["key", "Space", True, 1],
        ["key", "Space", True, 2],
        ["key", "KeyW", True, 3],
        ["key", "ArrowUp", True, 4],
        ["key", "KeyW", False, 5],
        ["key", "KeyR", True, 6],
        ["key", "KeyD", True, 7],
        ["key", "KeyS", True, -1],
        ["key", "KeyS", True, 2**32],
        ["key", "KeyS", True, True],
        ["key", "KeyS", True, 2, 3],
        ["key", "MetaLeft", True, 8],
        ["move", 4, 12],
        ["release"],
    ):
        controls.event(event)
    assert [struct.unpack("<II", call.args[0]) for call in writer.write.call_args_list] == [
        (1, 16),
        (3, 20),
        (4, 20),
        (5, 20),
        (6, 52),
        (7, 22),
        (0, 0),
    ]
    assert not controls.held
    writer.transport.get_write_buffer_size.return_value = 70000
    with pytest.raises(ConnectionError):
        controls.event(["key", "Space", True])
    controls.close()
    assert not controls.held


async def test_flight_hud_follows_the_display_serial_including_wrap():
    state = flight.FlightState()
    link = SimpleNamespace(stdout=asyncio.StreamReader())
    task = asyncio.create_task(state.receive(link))
    try:
        link.stdout.feed_data(b"65535 4294967295 3 2 161 1 16 98 5 8010\n0 1 4 2 110 1 1 -60 5 8030\n")
        last = await asyncio.wait_for(state.for_frame(65535), timeout=1)
        assert len(last) == 16
        assert flight.HUD.unpack(last) == (0xFFFFFFFF, 5, 8010, 3, 161, 80, 1)
        assert flight.HUD.unpack(await state.for_frame(0)) == (1, 5, 8030, 4, 110, 65, 2)
        delayed = asyncio.create_task(state.for_frame(1))
        await asyncio.sleep(0)
        assert not delayed.done()
        for frame in range(1, 72):
            link.stdout.feed_data(f"{frame} 2 0 0 0 0 0 0 0 0\n".encode())
        # An old picture may fall out of history. Never pair it with a newer HUD.
        assert await asyncio.wait_for(delayed, timeout=1) is None
        assert len(state.history) == 64 and 65535 not in state.history
    finally:
        link.stdout.feed_eof()
        with pytest.raises(ConnectionError):
            await task


async def test_flight_recovers_only_if_encoder_died_before_its_first_frame(monkeypatch):
    video = flight.FlightVideo()
    state = flight.FlightState()
    state.history = {0: b"first", 1: b"second"}
    state.changed.set()
    monkeypatch.setattr(slipstream, "read_monitor", AsyncMock())
    loop = asyncio.get_running_loop()
    send = AsyncMock(side_effect=[BrokenPipeError(), None, BrokenPipeError()])
    monkeypatch.setattr(loop, "sock_sendall", send)
    video.writer = object()

    async def packets():
        yield b"image"

    video.packets = packets()
    with pytest.raises(gamecast.EncoderUnavailable):
        await anext(video.frames(None, state, 60))
    state.changed.set()
    frames = video.frames(None, state, 60)
    assert await anext(frames) == b"firstimage"
    state.changed.set()
    monkeypatch.setattr(slipstream, "library_serial", lambda frame: 1)
    with pytest.raises(BrokenPipeError):
        await anext(frames)


@pytest.mark.parametrize("keep", [True, False])
async def test_replace_only_from_a_verified_unplayed_frame(keep):
    machine = flight.FlightMachine(keep=keep)
    screen = flight.HEADER + bytes(flight.PICTURE - len(flight.HEADER))
    engine = AsyncMock()
    engine.screen.return_value = screen
    engine.capture.return_value = "clean", {}
    engine.reserve = Mock(side_effect=["new", "unexpected"])
    machine.engine = engine
    machine.vm = "original"
    await machine.prepare()
    await machine.create()
    assert machine.vm == "original"
    engine.clone.assert_not_awaited()
    if not keep:
        engine.capture.assert_not_awaited()
        return
    engine.capture.assert_awaited_once_with("original")
    await machine.discard()
    await machine.create()
    engine.clone.assert_awaited_once_with("clean", "new")
    assert machine.vm == "new" and machine.cloned
    await machine.discard()
    engine.screen.return_value = screen[:-1] + b"x"
    with pytest.raises(RuntimeError, match="clean checkpoint"):
        await machine.create()
