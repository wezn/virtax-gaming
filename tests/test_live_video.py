"""A mode switch never mixes old frames, leaks a process or interrupts input."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from tools import gamecast
from tools.launcher.live_video import LiveVideo


def encoder(send=None):
    return SimpleNamespace(key=None, close=AsyncMock(), detach=Mock(), send=AsyncMock(side_effect=send))


@pytest.mark.parametrize("codec", ["av1", "h264"])
async def test_play_keeps_drawing_until_primer_and_drains_before_reusing_sequence(codec):
    waiting, allow = asyncio.Event(), asyncio.Event()
    old_closed, detached = asyncio.Event(), asyncio.Event()
    window = gamecast.FrameWindow()
    remember = Mock()
    ws = SimpleNamespace(closed=False, send_bytes=AsyncMock())

    async def prime(next_video, **settings):
        assert settings == dict(codec=codec, fps=30, quality="high", scaled=None)
        waiting.set()
        await allow.wait()
        next_video.key = "prepared"

    async def send_before(*args, **kw):
        window.request(30, "high")
        await window.submit(1, 10000, 60)
        await waiting.wait()
        await window.submit(2, 10000, 60)
        allow.set()
        await asyncio.sleep(0)
        await window.submit(3, 10000, 60)
        pytest.fail("Did not switch at the next picture")

    async def send_after(name, sock, fps, *args, **kw):
        assert name == codec and fps == 30 and kw == {"bitrate": 20}
        assert not window.frames and not window.selection
        before.detach.assert_called_once()
        ws.send_bytes.assert_awaited_once_with(b"\x0b\x1ehigh")
        old_closed.set()

    before, after = encoder(send_before), encoder(send_after)
    before.detach.side_effect = detached.set
    before.close.side_effect = old_closed.wait
    pool = LiveVideo(before, (), Mock(return_value=after), prime, codec)
    async with asyncio.timeout(2):
        task = asyncio.create_task(
            pool.capture(ws, 60, window, (1920, 1080), quality="balanced", on_tune=remember)
        )
        await waiting.wait()
        await detached.wait()
        pool.make.assert_called_once_with()
        ws.send_bytes.assert_not_awaited()
        assert list(window.frames) == [1, 2]
        window.discard(1)
        window.discard(2)
        await task
    assert window.switch_ready is None and old_closed.is_set()
    remember.assert_called_once_with(30, "high")
    before.close.assert_awaited_once()
    after.close.assert_awaited()


async def test_an_interrupted_prepare_releases_both_encoders():
    started, cancelled = asyncio.Event(), asyncio.Event()
    window = gamecast.FrameWindow()

    async def prime(*args, **settings):
        try:
            started.set()
            await asyncio.Future()
        finally:
            cancelled.set()

    async def draw(*args, **settings):
        window.request(90, "balanced")
        await window.submit(1, 2000, 60)
        await asyncio.Future()

    first, second = encoder(draw), encoder()
    live = LiveVideo(first, (), lambda: second, prime, "av1")
    task = asyncio.create_task(live.capture(Mock(), 60, window, (1280, 720), quality="high", on_tune=None))
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancelled.is_set() and window.switch_ready is None
    first.detach.assert_not_called()
    first.close.assert_awaited()
    second.close.assert_awaited()


async def test_a_failed_primer_uses_the_existing_cold_switch():
    prime = AsyncMock(side_effect=OSError("no extra encoder slot"))
    video = encoder()
    other = encoder()
    live = LiveVideo(video, (), lambda: other, prime, "av1")
    assert not live.ready(60, "economy", 540)
    await live.starting
    assert live.ready(60, "economy", 540)
    assert live.video is video
    assert not other.key
    await live.abandon()
    other.close.assert_awaited()
    video.detach.assert_not_called()
    assert live.next is None


async def test_disconnect_while_retiring_a_cancelled_primer_waits_for_the_cleanup():
    started, closing, finish = asyncio.Event(), asyncio.Event(), asyncio.Event()
    window = gamecast.FrameWindow()

    async def prime(*args, **kwargs):
        started.set()
        await asyncio.Future()

    async def close():
        closing.set()
        await finish.wait()

    async def sending(*args, **kwargs):
        window.request(90, "high")
        await window.submit(1, 8192, 60)
        await started.wait()
        raise gamecast.PlaybackStalled

    first, second = encoder(sending), encoder()
    second.close.side_effect = close
    live = LiveVideo(first, (), lambda: second, prime, "av1")
    task = asyncio.create_task(live.capture(Mock(), 60, window, (1280, 720), quality="high", on_tune=None))
    async with asyncio.timeout(1):
        await closing.wait()
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert live.retiring.done() and not live.retiring.cancelled()
    second.close.assert_awaited_once()
    first.close.assert_awaited()


@pytest.mark.parametrize("matches", [True, False])
async def test_congestion_can_start_a_primer_but_only_the_drained_window_selects_the_mode(matches):
    clock = 0
    window = gamecast.FrameWindow(lambda: clock)
    primed = asyncio.Event()
    ws = SimpleNamespace(closed=False, send_bytes=AsyncMock())

    async def prime(video, **settings):
        assert settings == {"fps": 60, "codec": "av1", "quality": "economy", "scaled": 360}
        assert list(window.frames) == [4, 5]
        video.key = "360p"
        primed.set()

    async def sending(*args, **kw):
        nonlocal clock
        if window.recovery.current != window.recovery.target:
            return await switched(*args, **kw)
        for seq in (1, 2, 3):
            window.offer(seq, 25_000, 120)
            clock += 0.1
            window.discard(seq)
        for seq in (4, 5):
            window.offer(seq, 25_000 if matches else 80_000, 120)
        raise gamecast.PlaybackStalled

    async def switched(*args, **kw):
        assert not window.frames
        assert kw["height"] == (360 if matches else 720)
        ws.send_bytes.assert_awaited_once()

    before, after = encoder(sending), encoder(switched)
    live = LiveVideo(before, (), Mock(return_value=after), prime, "av1")
    async with asyncio.timeout(2):
        task = asyncio.create_task(
            live.capture(ws, 120, window, (1920, 1080), quality="high", on_tune=None)
        )
        await primed.wait()
        before.close.assert_awaited_once()
        ws.send_bytes.assert_not_awaited()
        for seq in (4, 5):
            clock += 0.1
            window.discard(seq)
        await task
    assert after.send.await_count == int(matches)
    assert before.send.await_count == 1 + int(not matches)
    after.close.assert_awaited()
    assert live.starting is live.next is None


async def test_the_next_encoder_starts_while_the_stalled_one_is_still_exiting():
    clock = 0
    window = gamecast.FrameWindow(lambda: clock)
    primed, exited, resumed = asyncio.Event(), asyncio.Event(), asyncio.Event()
    ws = SimpleNamespace(closed=False, send_bytes=AsyncMock())

    async def prime(video, **settings):
        # 12 Mbps still carries 120 fps at 720p. A 60 fps guess would be wasted.
        assert settings == {"fps": 120, "codec": "av1", "quality": "economy", "scaled": 720}
        assert not exited.is_set()
        video.key = "720p"
        primed.set()

    async def sending(*args, **kw):
        nonlocal clock
        for seq in range(1, 9):
            window.offer(seq, 30_000, 120)
            clock += 0.02
            window.discard(seq)
        for seq in range(9, 14):
            window.offer(seq, 30_000, 120)
        raise gamecast.PlaybackStalled

    async def switched(*args, **kw):
        resumed.set()

    before, after = encoder(sending), encoder(switched)
    before.close.side_effect = exited.wait
    live = LiveVideo(before, (), Mock(return_value=after), prime, "av1")
    async with asyncio.timeout(2):
        task = asyncio.create_task(
            live.capture(ws, 120, window, (1920, 1080), quality="balanced", on_tune=None)
        )
        await primed.wait()
        before.detach.assert_called_once()
        for seq in range(9, 14):
            clock += 0.02
            window.discard(seq)
            await asyncio.sleep(0)
        await resumed.wait()
        assert not exited.is_set()
        exited.set()
        await task
    before.send.assert_awaited_once()


async def test_a_stall_keeps_the_encoder_already_starting_for_the_drop():
    window = gamecast.FrameWindow()
    preparing, allow = asyncio.Event(), asyncio.Event()
    ws = SimpleNamespace(closed=False, send_bytes=AsyncMock())

    async def prime(video, **settings):
        preparing.set()
        await allow.wait()
        video.key = "720p"

    async def sending(*args, **kw):
        window.recovery.choice, window.recovery.lowering = (120, "economy", 720), True
        assert not window.changing()
        await preparing.wait()
        # The old queue stalls before the next encoder is ready.
        asyncio.get_running_loop().call_soon(allow.set)
        raise gamecast.PlaybackStalled

    before, after = encoder(sending), encoder()
    make = Mock(return_value=after)
    live = LiveVideo(before, (), make, prime, "av1")
    async with asyncio.timeout(2):
        await live.capture(ws, 120, window, (1920, 1080), quality="balanced", on_tune=None)
    make.assert_called_once()
    before.detach.assert_called_once()
    before.close.assert_awaited_once()
    assert after.send.await_args.kwargs["height"] == 720
    after.close.assert_awaited()


async def test_a_reused_encoder_waits_for_its_own_exit():
    window = gamecast.FrameWindow()
    exited = asyncio.Event()
    video = encoder(gamecast.PlaybackStalled)
    video.close.side_effect = exited.wait
    live = LiveVideo(video, (), lambda: None, AsyncMock(), "av1")
    with pytest.raises(gamecast.PlaybackStalled):
        await live.send("av1", Mock(), 60, window, (1920, 1080), bitrate=18)
    video.send.side_effect = None
    again = asyncio.create_task(live.send("av1", Mock(), 60, window, (1920, 1080), bitrate=10))
    await asyncio.sleep(0.01)
    assert video.send.await_count == 1
    exited.set()
    await asyncio.wait_for(again, 1)
    assert video.send.await_count == 2
