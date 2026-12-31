"""A pause in delivery keeps the encoder. A slow link still replaces it at once."""

import asyncio
import time

import pytest

from tools import gamecast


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
