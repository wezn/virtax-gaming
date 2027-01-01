"""A primed encoder may carry only the current, verified, pre-input picture."""

import asyncio
import subprocess
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

from tools import gamecast, venus
from tools.launcher import flight_vm as flight
from tools.launcher.range_cache import HELPERS, RENDERER
from tools.launcher.range_video import RangeVideo
from tools.launcher.windows_vm import WindowsMachine, runtime_path

SETTINGS = {"fps": 120, "codec": "av1", "quality": "balanced"}


def test_only_the_offline_range_can_choose_the_arm_image(monkeypatch, tmp_path):
    monkeypatch.setattr(venus, "LAB", tmp_path)
    fallback = tmp_path / "runtime.tar.zst"
    assert runtime_path() == fallback
    arm = tmp_path / "range-arm64/runtime.tar.zst"
    arm.parent.mkdir()
    arm.touch()
    assert runtime_path() == fallback
    for name in (*HELPERS, *RENDERER):
        path = arm.parent / "host" / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.touch()
        path.chmod(0o700)
    assert runtime_path() == arm
    assert runtime_path(object()) == fallback
    for name in ("virtax-gpud", "virtax-worker", "renderer/server/virgl_render_server"):
        binary = arm.parent / "host" / name
        binary.chmod(0o600)
        assert runtime_path() == fallback
        binary.chmod(0o700)
    assert runtime_path() == arm
    path.unlink()
    assert runtime_path() == fallback


@pytest.mark.parametrize("portable", [False, True])
async def test_a_missing_video_socket_uses_the_verified_tunnel(portable):
    machine = WindowsMachine(program=object() if portable else None)
    machine.worker, machine.vm = object(), "clean"
    machine.video = RangeVideo("provisional")
    order = []

    def check():
        order.append("verified")
        return False

    async def prepare(worker, name, *, paused=False, **options):
        assert worker is machine.worker and name == "clean" and options == SETTINGS
        if paused:
            assert not portable
            machine.video.key = "discard"
            return
        assert machine.video.direct is None and order == ["verified"]
        order.append("tunnel")

    machine.video.prepare = prepare
    machine.check_copy = check
    machine.video.capture_opening = AsyncMock()
    await machine.prime(**SETTINGS)
    assert order == ["verified", "tunnel"]
    assert machine.video.capture_opening.await_count == int(not portable)


async def test_lost_first_guest_packet_discards_primed_encoder(monkeypatch):
    video = RangeVideo("local")
    writer = Mock(drain=AsyncMock())
    closed = asyncio.Event()

    async def empty():
        raise EOFError
        yield  # make this an async iterator

    @asynccontextmanager
    async def encoder(*args, **kwargs):
        try:
            yield SimpleNamespace(returncode=None), empty(), writer
        finally:
            closed.set()

    monkeypatch.setattr(venus, "encoder", encoder)
    monkeypatch.setattr(venus, "video", live := AsyncMock())
    await video.prepare(None, "a", paused=True, **SETTINGS)
    await video.capture_opening()
    assert closed.is_set() and video.key is None and video.opening is None
    await video.send(None, "a", "av1", None, 120, set(), (1920, 1080), bitrate=30)
    live.assert_awaited_once()
    await video.close()


async def test_first_credit_is_bounded_on_a_link_with_no_initial_ack():
    video = RangeVideo()
    video.opening = b"current guest only"
    video.requests = Mock(drain=AsyncMock())

    async def packets():
        yield b"next guest frame"

    video.packets = packets()
    pending = gamecast.FrameWindow()
    await pending.submit(1, len(video.opening), 120)
    assert not pending.drained.is_set()
    stream = video.from_opening(pending)
    assert await anext(stream) == b"current guest only"
    video.requests.write.assert_not_called()
    async with asyncio.timeout(1):
        assert await anext(stream) == b"next guest frame"
    video.requests.write.assert_called_once_with(b"ff")
    assert video.opening is None
    await stream.aclose()


@pytest.mark.parametrize("verified", [True, False])
async def test_host_primer_overlaps_boot_but_no_guest_credit_precedes_verification(verified):
    machine = WindowsMachine()
    machine.vm = "new"
    video = machine.video = RangeVideo("local")
    began = threading.Event()
    complete = threading.Event()

    async def prime(worker, vm, **options):
        assert vm == "new" and options == {**SETTINGS, "paused": True}
        began.set()
        video.key = "unused"

    def check():
        assert began.wait(2)
        if not verified:
            raise ValueError("no shader hits")
        complete.set()
        return True

    machine.check_copy = check
    video.prepare = prime
    video.capture_opening = AsyncMock(side_effect=lambda: complete.is_set() or pytest.fail("early credit"))
    if verified:
        await machine.prime(**SETTINGS)
        video.capture_opening.assert_awaited_once()
    else:
        with pytest.raises(ExceptionGroup) as failure:
            await machine.prime(**SETTINGS)
        assert isinstance(failure.value.exceptions[0], ValueError)
        video.capture_opening.assert_not_called()


@pytest.mark.parametrize("other", [False, True])
async def test_range_first_idr_stays_bound_to_one_encoder_and_game(monkeypatch, other):
    video = RangeVideo("local")
    writer = Mock(drain=AsyncMock())
    pending = gamecast.FrameWindow()
    frames = []

    async def packets():
        yield b"guest idr"
        yield b"delta"

    @asynccontextmanager
    async def encoder(*args, **kwargs):
        assert kwargs["prime"] and kwargs["paused"]
        yield SimpleNamespace(returncode=None), packets(), writer

    async def receive(packet):
        frames.append(packet[5:])
        if len(frames) == 1:
            assert writer.write.call_args_list == [call(b"f")]
        pending.discard(int.from_bytes(packet[1:5], "little"))

    monkeypatch.setattr(venus, "encoder", encoder)
    monkeypatch.setattr(venus, "video", live := AsyncMock())
    await video.prepare(None, "a", paused=True, **SETTINGS)
    await video.capture_opening()
    ws = SimpleNamespace(send_bytes=receive)
    await video.send(None, "b" if other else "a", "av1", ws, 120, pending, (1920, 1080), bitrate=30)
    if other:
        assert not frames and live.await_count == 1
    else:
        assert frames == [b"guest idr", b"delta"]
        assert writer.write.call_args_list == [call(b"f"), call(b"ff"), call(b"f")]
        await video.send(None, "a", "av1", ws, 120, pending, (1920, 1080), bitrate=30)
        live.assert_awaited_once()
    assert video.opening is None and video.key is None
    await video.close()


async def test_flight_first_scanout_is_masked_and_never_sent_on_resume(monkeypatch):
    video = flight.FlightVideo()
    frame = bytearray(flight.PICTURE)
    first = len(flight.HEADER)
    chroma = 1920 * 1080
    frame[:first] = flight.HEADER
    frame[first + 16 : first + 32] = b"x" * 16
    frame[first + chroma + 16 : first + chroma + 32] = b"y" * 16
    screen = bytes(frame)

    async def packets():
        yield b"opening"

    async def start(*args, **kwargs):
        video.writer = object()
        video.packets = packets()

    video.start = AsyncMock(side_effect=start)
    monkeypatch.setattr(asyncio.get_running_loop(), "sock_sendall", send := AsyncMock())
    await video.prepare(screen, opening=True, **SETTINGS)
    assert not video.start.await_args.kwargs["warm"]
    sent = bytes(send.await_args.args[1])
    assert len(sent) == chroma * 3 // 2
    assert sent[:32] == b"x" * 32 and sent[chroma : chroma + 32] == b"y" * 32
    assert screen[first : first + 16] == screen[first + chroma : first + chroma + 16] == bytes(16)
    assert await anext(video.frames(None, None, 120)) == bytes(flight.HUD.size) + b"opening"
    assert video.opening is None
    await video.prepare(screen, **SETTINGS)
    assert video.start.await_args.kwargs["warm"] and video.opening is None
    frame[first] = 255
    with pytest.raises(ValueError, match="initial scanout"):
        await video.prepare(bytes(frame), opening=True, **SETTINGS)
    assert video.key is None


@pytest.mark.parametrize("move", [True, False])
async def test_first_live_flight_waits_for_play_but_never_requires_input(monkeypatch, move):
    video = flight.FlightVideo()
    video.opening = b"unplayed"
    video.writer = object()
    state = flight.FlightState()
    link = SimpleNamespace(stdout=asyncio.StreamReader())
    receive = asyncio.create_task(state.receive(link))
    pending = gamecast.FrameWindow()
    stream = video.frames(None, state, 120, pending)
    monitor = AsyncMock()
    monkeypatch.setattr(flight.slipstream, "read_monitor", monitor)
    monkeypatch.setattr(flight.slipstream, "library_serial", lambda _: 2 if move else 1)
    monkeypatch.setattr(asyncio.get_running_loop(), "sock_sendall", AsyncMock())

    async def packets():
        yield b"next"

    video.packets = packets()
    try:
        assert await anext(stream) == b"unplayed"
        await pending.submit(1, 8, 120)
        link.stdout.feed_data(b"1 0 0 0 0 0 0 0 0 0\n")
        await asyncio.wait_for(state.changed.wait(), timeout=1)
        frame = asyncio.create_task(anext(stream))
        await asyncio.sleep(0)
        monitor.assert_not_awaited()
        pending.discard(1)
        await asyncio.sleep(0)
        assert not state.started.is_set()
        monitor.assert_not_awaited()
        if move:
            link.stdout.feed_data(b"2 1 0 0 2 1 16 0 0 8\n")
        result = await asyncio.wait_for(frame, timeout=1)
        assert state.started.is_set() is move
        assert result == state.history[2 if move else 1] + b"next"
        monitor.assert_awaited_once()
    finally:
        link.stdout.feed_eof()
        with pytest.raises(ConnectionError):
            await receive
        await stream.aclose()


def test_range_readback_rejects_a_slot_about_to_be_overwritten_including_rollover(tmp_path):
    directory = Path(__file__).resolve().parents[1] / "tools/windows"
    probe = tmp_path / "surface"
    subprocess.run(
        ["cc", "-I", directory, "-std=c11", "-Werror", "-x", "c", "-", "-o", probe],
        input="""
        #include <assert.h>
        #include <stddef.h>
        #include "range_surface.h"
        int main(void) {
            assert(offsetof(RangeSurface, frames) == 64);
            RangeInput q = {.read = UINT32_MAX - 1, .written = UINT32_MAX - 1};
            RangeEvent event;
            for (int i = 0; i < RangeCapacity - 1; ++i)
                assert(range_push(&q, (RangeEvent){RangeMove, i, -i}));
            assert(!range_push(&q, (RangeEvent){RangeMove, 42, 0}));
            assert(range_push(&q, (RangeEvent){RangeRelease, 0, 0}));
            assert(!range_push(&q, (RangeEvent){RangeRelease, 0, 0}));
            for (int i = 0; i < RangeCapacity - 1; ++i) {
                assert(range_pop(&q, &event));
                assert(event.op == RangeMove && event.x == i && event.y == -i);
            }
            assert(range_pop(&q, &event) && event.op == RangeRelease);
            assert(!range_pop(&q, &event));
            for (uint32_t i = 0; i < 16; ++i) {
                uint32_t start = UINT32_MAX - i;
                for (uint32_t step = 0; step < 2 * RangeSlots; ++step) {
                    uint32_t latest = start + step;
                    assert(range_intact(start, latest) == (step + 1 < RangeSlots));
                    if (range_intact(start, latest))
                        assert(range_slot(start) != range_slot(latest + 1));
                }
            }
        }
        """,
        text=True,
        check=True,
    )
    subprocess.run([probe], check=True)


def test_guest_capture_and_ordered_input_share_the_verified_mapping(tmp_path):
    root = Path(__file__).resolve().parents[1]
    headers = root / ".build/venus-gamecast/deps/usr/include"
    if not (headers / "libyuv/convert_from_argb.h").is_file():
        pytest.skip("Run tools/windows/venus-build.sh to stage the guest capture headers")
    probe = tmp_path / "capture"
    subprocess.run(
        [
            "cc",
            "-std=c11",
            "-O2",
            "-Wall",
            "-Werror",
            "-pthread",
            "-ffunction-sections",
            "-fdata-sections",
            "-Wl,--gc-sections",
            "-I",
            root / "tools/windows",
            "-I",
            headers,
            root / "tests/range_surface_test.c",
            "-l:libyuv.so.0",
            "-o",
            probe,
        ],
        check=True,
    )
    subprocess.run([probe], check=True, timeout=45)
