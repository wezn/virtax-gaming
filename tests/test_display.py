"""The simulation reply may arrive one page ahead of the host's virtual monitor."""

import hashlib
import zlib

import pytest

from serve import game


async def test_neon_waits_for_the_last_dash_frame(studio, monkeypatch):
    await check_delayed_frame(studio, monkeypatch, "dash", 85)


async def test_sdk_waits_for_the_last_move_frame(kit, monkeypatch):
    await check_delayed_frame(kit, monkeypatch, "move", 3)


async def check_delayed_frame(host, monkeypatch, op, value):
    source = host.source
    screen = host.engine.screen
    previous = await screen(source.name)
    assert source.state["display_crc32"] == zlib.crc32(previous[len(game.PPM_HEADER) :])
    reads = 0

    async def late(name):
        nonlocal reads
        reads += 1
        return previous if reads <= 2 else await screen(name)

    monkeypatch.setattr(host.engine, "screen", late)
    await source.act(op, value, stream=False)
    final = await screen(source.name)
    assert reads == 3 and final != previous
    assert source.frame.sha == hashlib.sha256(final).hexdigest()
    point = await source.capture()
    assert point.first == source.frame
    restored = await host.engine.restore(point)
    assert restored.frame == source.frame
    await restored.close()
    await host.engine.discard(point)


async def test_a_stuck_display_cannot_be_saved_with_new_state(studio, monkeypatch):
    source = studio.source
    previous = await studio.engine.screen(source.name)

    async def stale(_):
        return previous

    monkeypatch.setattr(studio.engine, "screen", stale)
    monkeypatch.setattr(game, "DISPLAY_WAIT", 0)
    with pytest.raises(RuntimeError, match="final game frame"):
        await source.act("dash", 85, stream=False)
    assert source.broken and not source.busy
    with pytest.raises(RuntimeError, match="No live frame"):
        await source.capture()


async def test_a_missing_or_malformed_marker_does_not_silently_downgrade(studio):
    for result in ({}, {"display_crc32": True}, {"display_crc32": -1}, {"display_crc32": 2**32}):
        with pytest.raises(RuntimeError, match="checksum"):
            await studio.source.final_screen(result)


async def test_earlier_hardware_runners_require_two_equal_reads(studio, monkeypatch):
    source = game.Game(studio.engine, studio.source.name)
    first = await studio.engine.screen(source.name)
    last = first[:-1] + bytes([first[-1] ^ 1])
    pages = iter([first, last, last])

    async def screen(_):
        return next(pages)

    monkeypatch.setattr(studio.engine, "hardware", True)
    monkeypatch.setattr(studio.engine, "screen", screen)
    assert await source.final_screen({}) == last
    assert next(pages, None) is None
