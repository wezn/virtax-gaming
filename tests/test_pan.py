"""Moving a camera must preserve every stationary overlay, uncovered edge and isolated pixel."""

import io
import random
import zlib

import pytest
from PIL import Image, ImageChops

from serve import game
from serve.bundle import MONITOR
from serve.stream import Channel


@pytest.fixture(scope="module")
def chart():
    return Image.frombytes("RGB", MONITOR, random.Random(72).randbytes(1280 * 720 * 3))


def verify(frame, base, page):
    # Mirror the two independent browser draws, without the server's predictors
    # or crop packing. Always start from the original, never the previous pose.
    r = frame.region
    for payload in (frame.lossless, frame.png_patch):
        view = base.copy()
        if r.pan:
            view.paste(base, r.pan)
        with Image.open(io.BytesIO(payload)) as patch:
            rgba = patch.convert("RGBA")
        if r.gap:
            axis, at, skip = r.gap
            assert r.scale == 1
            left = [0, 0, *rgba.size]
            right = left.copy()
            left[axis + 2] = right[axis] = at
            start = [r.x, r.y]
            end = start.copy()
            end[axis] += at + skip
            for box, where in ((left, start), (right, end)):
                part = rgba.crop(box)
                view.paste(part, where, part)
        else:
            if r.scale == 2:
                rgba = rgba.resize((rgba.width * 2, rgba.height * 2), Image.Resampling.NEAREST)
            view.paste(rgba, (r.x, r.y), rgba)
        assert view.tobytes() == page.tobytes()


@pytest.mark.parametrize("dx,dy", [(-1, 0), (31, 0), (0, -9), (0, 19), (-35, 20), (192, -128)])
@pytest.mark.parametrize("webp", [False, True])
def test_pan_keeps_stationary_overlay_and_reveals_new_edges(chart, monkeypatch, dx, dy, webp):
    if webp and not game.WEBP:
        pytest.skip("Optional WebP encoder unavailable")
    monkeypatch.setattr(game, "WEBP", webp)
    base = chart.copy()
    page = ImageChops.offset(chart, dx, dy)
    for im in (base, page):
        im.paste((28, 57, 38), (596, 339, 653, 374))
    page.putpixel((613, 352), (28, 57, 39))
    frame, _ = game.encode(game.PPM_HEADER + page.tobytes(), "after", ("before", base))
    assert frame.region.pan == (dx, dy)
    if not dx or not dy:
        assert frame.region.gap and frame.region.gap[0] == int(dx == 0)
        assert len(frame.lossless) < 180000
    verify(frame, base, page)


def test_pan_can_need_no_correction_at_all(chart):
    page = chart.copy()
    page.paste(chart, (1, -1))
    frame, _ = game.encode(game.PPM_HEADER + page.tobytes(), "after", ("before", chart))
    assert frame.region.pan == (1, -1) and frame.region.gap is None
    verify(frame, chart, page)


def test_no_spurious_scroll_on_a_scene_cut_or_a_widely_scattered_change(chart):
    page = ImageChops.invert(chart)
    for attempt in range(2):
        frame, _ = game.encode(game.PPM_HEADER + page.tobytes(), "after", ("before", chart))
        assert frame.region.pan is None and frame.region.gap is None
        verify(frame, chart, page)
        if not attempt:
            page = chart.copy()
            page.putpixel((0, 0), (3, 2, 1))
            page.putpixel((1279, 719), (8, 9, 10))


async def test_camera_references_are_bounded_and_never_carried_to_the_next_move(kit, chart, monkeypatch):
    board = kit.source
    page = chart

    async def read(_):
        return game.PPM_HEADER + page.tobytes()

    async def settle():
        await board.refresh(final={"display_crc32": zlib.crc32(page.tobytes())})

    monkeypatch.setattr(kit.engine, "screen", read)
    await settle()
    start = board.frame.sha
    reference, pixels = start, page
    for step in range(game.MAX_PAN_BASES + 3):
        page = ImageChops.offset(chart, -24 * (step + 1), 0)
        await board.refresh()
        assert board._still[0] == board.frame.region.turn == start
        assert board.frame.region.base == reference
        verify(board.frame, pixels, page)
        if step < game.MAX_PAN_BASES:
            reference, pixels = board.frame.sha, page

    await settle()
    landing = board.frame.sha
    assert board._camera is None and board._pan_bases == 0
    page = ImageChops.offset(page, 0, -3)
    await board.refresh()
    assert board.frame.region.base == board.frame.region.turn == landing
    assert board.frame.region.pan == (0, -3)


async def test_a_socket_that_skips_a_camera_reference_uses_its_own_pixels(chart):
    regular, delayed = Channel(), Channel()
    start, _ = game.encode(game.PPM_HEADER + chart.tobytes(), "start", None)
    for channel in (regular, delayed):
        await channel.picture(start, pan=True, webp=False)
    first = ImageChops.offset(chart, 4, 0)
    frame = game.delta_frame(first, "first", ("start", chart))
    for channel in (regular, delayed):
        await channel.picture(frame, pan=True, webp=False)
    pivot = ImageChops.offset(chart, 25, 0)
    await regular.picture(game.delta_frame(pivot, "pivot", ("start", chart)), pan=True, webp=False)
    for x in (27, 31, 35):
        page = ImageChops.offset(chart, x, 0)
        frame = game.delta_frame(page, str(x), ("pivot", pivot), origin="start")
        for client, base, at in ((regular, pivot, 25), (delayed, first, 4)):
            data, info = await client.picture(frame, pan=True, webp=False)
            assert info["previous"] == (x == 27)
            assert info["pan"] == (x - at, 0)
            view = base.copy()
            view.paste(base, info["pan"])
            with Image.open(io.BytesIO(data)) as patch:
                assert patch.size == (x - at, 720)
                view.paste(patch, (info["x"], info["y"]))
            assert view.tobytes() == page.tobytes()
