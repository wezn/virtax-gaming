"""The simulation reply may arrive one page ahead of the host's virtual monitor."""

import hashlib
import io
import zlib

import pytest
from PIL import Image

from serve import game


@pytest.mark.parametrize("webp", [False, True])
def test_sparse_puck_motion_preserves_the_texture_between_sprites(monkeypatch, webp):
    if webp and not game.WEBP:
        pytest.skip("Optional WebP encoder unavailable")
    monkeypatch.setattr(game, "WEBP", webp)
    base = Image.linear_gradient("L").resize((1280, 720)).convert("RGB")
    page = base.copy()
    page.paste((23, 41, 90), (35, 105, 86, 156))
    page.paste((242, 235, 166), (301, 135, 352, 186))
    page.putpixel((153, 133), (47, 48, 47))
    raw = game.PPM_HEADER + page.tobytes()
    frame, _ = game.encode(raw, hashlib.sha256(raw).hexdigest(), ("start", base))
    assert frame.lossless.startswith(b"RIFF") == webp
    for payload in (frame.lossless, frame.png_patch):
        with Image.open(io.BytesIO(payload)) as patch:
            assert patch.mode == "RGBA" and patch.getpixel((100, 15))[3] == 0
            decoded = base.copy()
            decoded.paste(patch, (frame.region.x, frame.region.y), patch)
            assert decoded.tobytes() == page.tobytes()


@pytest.mark.parametrize("webp", [False, True])
def test_motion_encoders_keep_every_colour_and_defer_legacy_work(monkeypatch, webp):
    if webp and not game.WEBP:
        pytest.skip("Optional WebP encoder unavailable")
    monkeypatch.setattr(game, "WEBP", webp)
    image = Image.new("RGB", (1280, 720))
    baseline = image.copy()
    colour = Image.linear_gradient("L").resize((47, 67))
    crop = Image.merge("RGB", (colour, colour.transpose(Image.Transpose.FLIP_TOP_BOTTOM), colour))
    image.paste(crop, (101, 137))
    raw = game.PPM_HEADER + image.tobytes()
    frame, _ = game.encode(raw, hashlib.sha256(raw).hexdigest(), ("start", baseline))
    assert frame.region.scale == 1 and (frame.region.x, frame.region.y) == (101, 137)
    assert not frame.poster and "jpeg" not in vars(frame)
    if webp:
        assert frame.lossless[8:16] == b"WEBPVP8L"
    else:
        assert frame.lossless is frame.png_patch
    for data in (frame.lossless, frame.png_patch):
        with Image.open(io.BytesIO(data)) as result:
            assert result.tobytes() == crop.tobytes()
    assert frame.png_patch.startswith(b"\x89PNG")
    assert "jpeg" not in vars(frame)
    assert frame.jpeg == frame.complete.jpeg == game.thumbnail(image)
    assert frame.complete.lossless.startswith(b"\x89PNG")


@pytest.mark.parametrize("detail", ["sparse", "red", "green", "blue", "dense"])
def test_native_patch_preserves_single_pixels_even_inside_a_large_region(detail):
    base = Image.new("RGB", (1280, 720), (65, 129, 189))
    page = base.copy()
    # A crop spanning the monitor with widely separated changes exercises
    # both transparent holes and exact 2x packing.
    page.paste((16, 16, 16), (0, 0, 2, 2))
    page.paste((253, 239, 249), (1278, 718, 1280, 720))
    if detail == "dense":
        page.paste((5, 6, 7), (0, 0, 1280, 720))
    elif detail != "sparse":
        # Opaque pixels with different RGB values must not collapse to a
        # single texel just because their alpha bytes are identical.
        pixel = [16, 16, 16]
        pixel[("red", "green", "blue").index(detail)] += 1
        page.putpixel((0, 1), tuple(pixel))
    raw = game.PPM_HEADER + page.tobytes()
    frame, _ = game.encode(raw, hashlib.sha256(raw).hexdigest(), ("base", base))
    area = frame.region
    assert area.scale == (2 if detail in ("sparse", "dense") else 1)
    decoded = base.copy()
    with Image.open(io.BytesIO(frame.lossless)) as patch:
        assert patch.mode == ("RGB" if detail == "dense" else "RGBA")
        full = patch.resize(page.size, Image.Resampling.NEAREST)
        decoded.paste(full, (area.x, area.y), full if full.mode == "RGBA" else None)
    assert decoded.tobytes() == page.tobytes()
    assert frame.complete.region is None
    with Image.open(io.BytesIO(frame.complete.lossless)) as restored:
        assert restored.tobytes() == page.tobytes()


async def test_neon_waits_for_the_last_dash_frame(studio, monkeypatch):
    await check_delayed_frame(studio, monkeypatch, "dash", 85)


async def test_sdk_waits_for_the_last_move_frame(kit, monkeypatch):
    await check_delayed_frame(kit, monkeypatch, "move", 3)


async def test_only_a_matching_sample_from_this_move_can_avoid_an_extra_read(kit, monkeypatch):
    source = kit.source
    prior = await kit.engine.screen(source.name)
    await source.act("move", 3, stream=False)
    landed = await kit.engine.screen(source.name)
    assert prior != landed
    reads = 0

    async def monitor(_):
        nonlocal reads
        reads += 1
        return landed

    monkeypatch.setattr(kit.engine, "screen", monitor)
    assert await source.final_screen(source.state, landed) is landed
    assert reads == 0
    assert await source.final_screen(source.state, prior) == landed
    assert reads == 1
    assert await source.final_screen(source.state) == landed
    assert reads == 2
    assert await source.final_screen(source.state, b"?" + landed[1:]) == landed
    assert reads == 3
    with pytest.raises(RuntimeError, match="checksum"):
        await source.final_screen({}, landed)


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
    assert await source.final_screen({}, first) == last
    assert next(pages, None) is None
