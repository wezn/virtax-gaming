"""A pause in delivery keeps the encoder. A slow link still replaces it at once."""

import asyncio
import time
from types import SimpleNamespace

import pytest

from tools import gamecast
from tools.launcher.quality import Recovery


async def playing(size=30_000):
    window = gamecast.FrameWindow()
    for sequence in range(1, 13):
        await window.submit(sequence, size, 120)
        await asyncio.sleep(0.004)
        window.discard(sequence)
    for sequence in range(13, 19):
        window.offer(sequence, size, 120)
    # Old enough that the window waits for a receipt before adding more.
    await asyncio.sleep(0.03)
    assert window.inflight > 96 * 1024
    return window


async def deliver(window, delay, interval):
    await asyncio.sleep(delay)
    for sequence in range(13, 19):
        window.discard(sequence)
        await asyncio.sleep(interval)


async def test_a_released_burst_continues_with_the_same_encoder():
    window = await playing()
    async with asyncio.TaskGroup() as group:
        group.create_task(deliver(window, 0.26, 0.002))
        start = time.monotonic()
        await window.submit(19, 30_000, 120)
        assert time.monotonic() - start > 0.24
        # The delayed frames no longer count as a stall.
        window.offer(20, 30_000, 120)
    assert {19, 20} <= set(window.frames)


async def test_a_burst_in_two_parts_is_not_a_slow_link():
    window = await playing()

    async def parts():
        await asyncio.sleep(0.26)
        window.discard(13)
        window.discard(14)
        await asyncio.sleep(0.022)
        for sequence in range(15, 19):
            window.discard(sequence)
            await asyncio.sleep(0.001)

    async with asyncio.TaskGroup() as group:
        group.create_task(parts())
        await window.submit(19, 30_000, 120)
    assert 19 in window.frames


@pytest.mark.parametrize("gap, kept", [(0.010, True), (0.016, False)])
async def test_a_queue_still_clearing_after_a_hold_is_not_a_slow_link(gap, kept):
    now = 100.0
    window = gamecast.FrameWindow(lambda: now)
    for sequence in range(1, 13):
        now += 1 / 60
        window.offer(sequence, 30_000, 60)
        window.discard(sequence)
    window.frames = {n: (now, 30_000) for n in range(13, 26)}
    window.inflight = 13 * 30_000
    for sequence in range(13, 22):
        now += gap
        window.discard(sequence)
    now += 0.005
    assert await window.held(60) is kept
    if kept:
        # It gets one more stall limit, counted from here.
        assert window.age(now + 0.1, now - 1) == pytest.approx(0.1)


async def test_a_queue_that_returns_slowly_is_a_stall():
    window = await playing()
    async with asyncio.TaskGroup() as group:
        group.create_task(deliver(window, 0.26, 0.05))
        with pytest.raises(gamecast.PlaybackStalled):
            await window.submit(19, 30_000, 120)


async def test_a_trickle_never_waits_for_the_hold():
    window = await playing()
    start = time.monotonic()
    async with asyncio.TaskGroup() as group:
        group.create_task(deliver(window, 0.06, 0.06))
        with pytest.raises(gamecast.PlaybackStalled):
            await window.submit(19, 30_000, 120)
        assert time.monotonic() - start < 0.4


async def test_a_dead_link_is_bounded():
    window = await playing()
    start = time.monotonic()
    with pytest.raises(gamecast.PlaybackStalled):
        await window.submit(19, 30_000, 120)
    assert time.monotonic() - start < 1.1


async def test_a_requested_mode_interrupts_the_wait():
    window = await playing()
    window.presets = frozenset({(60, "high")})
    asyncio.get_running_loop().call_later(0.25, window.request, 60, "high")
    start = time.monotonic()
    with pytest.raises(gamecast.PlaybackStalled):
        await window.submit(19, 30_000, 120)
    assert time.monotonic() - start < 0.4


async def replacing(interval, *, lowering=True):
    """Queue old video while the encoder for a smaller stream never gets ready."""
    window = await playing()
    window.recovery = SimpleNamespace(
        choice=(120, "economy", 720),
        lowering=lowering,
        receipt=lambda *args: None,
        observe=lambda *args: None,
        falling=lambda *args: None,
    )
    window.switch_ready = lambda *choice: False
    start = time.monotonic()

    async def trickle():
        while window.frames:
            await asyncio.sleep(interval)
            # Keep the oldest frame waiting, as a queue that never recovers would.
            window.history.append((time.monotonic(), 30_000))
            window.confirmed.set()

    task = asyncio.create_task(trickle())
    try:
        with pytest.raises(gamecast.PlaybackStalled):
            await window.submit(19, 30_000, 120)
    finally:
        task.cancel()
    return time.monotonic() - start


async def test_arriving_video_plays_until_the_smaller_stream_is_ready():
    # Without the pending change this queue stalls about 0.14 s from here.
    assert 0.4 < await replacing(0.02) < 0.65


async def test_only_a_smaller_stream_extends_the_deadline():
    assert await replacing(0.02, lowering=False) < 0.3


async def test_the_limit_can_pass_between_two_parts_of_a_burst():
    window = await playing()

    async def parts():
        await asyncio.sleep(0.11)
        for sequence in range(13, 17):
            window.discard(sequence)
        # The remaining frames are too old by now but follow shortly.
        await asyncio.sleep(0.07)
        window.discard(17)
        window.discard(18)

    for sequence in range(19, 23):
        window.offer(sequence, 30_000, 120)
    async with asyncio.TaskGroup() as group:
        group.create_task(parts())
        late = asyncio.create_task(asyncio.sleep(0.2))
        late.add_done_callback(lambda _: [window.discard(n) for n in range(19, 23)])
        await window.submit(23, 30_000, 120)
        await late
    assert 23 in window.frames


@pytest.mark.parametrize("fps", [60, 90, 120])
@pytest.mark.parametrize("delivery", ["burst", "trickle", "timeout", "selection"])
async def test_a_quiet_desktop_link_may_release_pictures_and_receipts_in_two_groups(fps, delivery):
    now = 0
    window = gamecast.FrameWindow(lambda: now, desktop=True)
    window.recovery = Recovery(1080, fps, "balanced")
    for seq in range(1, 25):
        window.offer(seq, 100_000, fps)
        now += 1 / fps
        window.discard(seq)
    for seq in range(25, 29):
        window.offer(seq, 100_000, fps)
        now += 1 / fps
    now += 0.14
    start = now
    waits = iter([0.01, 0.18, 0.001, 0.001] if delivery == "burst" else [0.01, 0.08, 0.08])

    async def wait(seconds):
        nonlocal now
        assert now + seconds == pytest.approx(start + window.HOLD_SECONDS)
        # Suppressing a resolution change during a hold must not suppress PCM.
        assert not window.starved()
        if delivery == "timeout":
            now += seconds
            return False
        if delivery == "selection":
            window.selection = 30, "balanced"
        now += next(waits)
        window.discard(next(iter(window.frames)))
        return True

    window.receipt = wait
    assert await window.held(fps) == (delivery == "burst")
    assert not window.waiting_for_burst
    assert bool(window.frames) == (delivery != "burst")
    assert bool(window.recovery.choice) == (delivery == "trickle")
    if delivery == "burst":
        assert window.resumed == now
    if delivery == "timeout":
        assert now == pytest.approx(start + window.HOLD_SECONDS)


@pytest.mark.parametrize("desktop,fps", [(False, 120), (True, 30)])
async def test_a_guest_or_30_fps_desktop_still_checks_for_a_trickle_after_one_receipt(desktop, fps):
    now = 0.0
    window = gamecast.FrameWindow(lambda: now, desktop=desktop)
    window.recovery = Recovery(1080, fps, "balanced")
    for seq in range(1, 25):
        window.offer(seq, 150_000, fps)
        now += 1 / fps
        window.discard(seq)
    for seq in range(25, 28):
        window.offer(seq, 150_000, fps)
    now += 0.18
    waits = []

    async def wait(seconds):
        nonlocal now
        waits.append(seconds)
        if len(waits) == 1:
            now += 0.01
            window.discard(25)
            return True
        return False

    window.receipt = wait
    assert not await window.held(fps)
    assert waits == pytest.approx([window.HOLD_SECONDS, max(0.03, 2.5 / fps)])
    assert list(window.frames) == [26, 27]
