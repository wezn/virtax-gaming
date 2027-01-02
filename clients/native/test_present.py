"""Exact drawn pixels from both window presenters. Software OpenGL on a virtual display."""

import subprocess
import sys

import pytest

from .conftest import small_screen
from .fixtures import video
from .media import MediaError, Player
from .protocol import Mode, Stream

pytestmark = pytest.mark.skipif(small_screen(), reason="Needs a screen wider than 1440")
DEEP = Mode("av1-10", 720, 60, "balanced")
W, H = DEEP.width, DEEP.height
RAMP = f"color=black:size={W}x{H}:rate=60,format=yuv420p10le,geq=lum='{{}}':cb=512:cr=512"


def planes(packet, offset, codec):
    """FFmpeg's own 10-bit decode of the same packet, as the reference."""
    raw = subprocess.run(
        f"ffmpeg -nostdin -loglevel error -f {codec} -i pipe:0 -pix_fmt yuv420p10le -f rawvideo pipe:1".split(),
        input=packet[offset:],
        capture_output=True,
        check=True,
        timeout=30,
    ).stdout
    words = memoryview(raw).cast("H")
    return words[: W * H]


async def deep(source, **kwargs):
    return Stream(DEEP).parse((await video(DEEP, 1, source=source, mbps=60, **kwargs))[0], 0)


def show(player, picture):
    player.draw(player.decode(picture))


def grey(player, x, y, w=8, h=8):
    """The mean red, green and blue of one block."""
    raw = player.read(x, y, w, h)
    return [sum(raw[i::4]) / (w * h) for i in range(3)]


def level(code):
    return min(255, max(0, (code - 64) * 255 / 876))


@pytest.mark.parametrize("presenter", ["direct", "sdl"])
async def test_ten_bit_ramp_keeps_levels_between_eight_bit_steps(window, presenter):
    # 1280 columns cover 320 codes. Each 8-bit output step spans 3.4 of them.
    picture = await deep(RAMP.format("200+X/4"))
    luma = planes(picture.data, picture.offset, "obu")
    with Player(DEEP, presenter=presenter) as player:
        assert player.renderer == ("direct" if presenter == "direct" else player.renderer)
        show(player, picture)
        seen, worst = set(), 0
        for x in range(0, W, 8):
            values = [luma[y * W + i] for y in range(360, 368) for i in range(x, x + 8)]
            expected = level(sum(values) / 64)
            measured = grey(player, x, 360)
            worst = max(worst, *(abs(v - expected) for v in measured))
            seen.add(round(measured[1], 1))
        # A plain conversion to 8 bits leaves only 93 steps and errors of half a level.
        assert len(seen) > 140
        assert worst < (0.2 if presenter == "direct" else 1.3)


async def test_black_white_and_out_of_range_levels(window):
    # Codes 0, 64, 512, 940 and 1023 in five wide bars.
    code = "if(lt(X,256),0,if(lt(X,512),64,if(lt(X,768),512,if(lt(X,1024),940,1023))))"
    picture = await deep(RAMP.format(code))
    with Player(DEEP, presenter="direct") as player:
        show(player, picture)
        bars = [grey(player, 120 + 256 * i, 300) for i in range(5)]
    for bar, expected in zip(bars, (0, 0, level(512), 255, 255), strict=True):
        assert all(abs(v - expected) < 0.3 for v in bar), (bar, expected)


@pytest.mark.parametrize("codec", ["av1-10", "av1", "h264"])
@pytest.mark.parametrize("game_colors", [True, False])
async def test_both_matrices_match_the_cpu_reference(window, codec, game_colors):
    mode = Mode(codec, 720, 60, "balanced")
    packet = (await video(mode, 1, mbps=30, game_colors=game_colors))[0]
    picture = Stream(mode).parse(packet, 0)
    spots = [(W * (2 * i + 1) // 12, H // 2) for i in range(6)]
    with Player(mode, headless=True) as cpu:
        show(cpu, picture)
        reference = [cpu.rgb(*spot) for spot in spots]
    for presenter in ("direct", "sdl"):
        with Player(mode, presenter=presenter) as player:
            show(player, picture)
            for spot, expected in zip(spots, reference, strict=True):
                actual = player.read(*spot, 1, 1)[:3]
                assert all(abs(a - b) <= 3 for a, b in zip(actual, expected, strict=True)), (
                    actual,
                    expected,
                )


@pytest.mark.parametrize("presenter", ["direct", "sdl"])
@pytest.mark.parametrize("codec", ["av1-10", "av1", "h264"])
async def test_color_edges_stay_centered(window, codec, presenter):
    # The server averages two by two pixels. An edge between two such blocks must
    # blend equally to both sides, or colors sit half a pixel beside their shapes.
    mode = Mode(codec, 720, 60, "balanced")
    edge = f"color=black:size={W}x{H}:rate=60,format=yuv420p10le,geq=lum='500':cb='if(lt(X,320),400,624)':cr=512"
    picture = Stream(mode).parse((await video(mode, 1, source=edge, mbps=60))[0], 0)
    with Player(mode, presenter=presenter) as player:
        show(player, picture)
        far, left, right, other = (grey(player, x, 300, 1, 64)[2] for x in (600, 639, 640, 680))
    assert other - far > 50
    assert abs((left - far) - (other - right)) < 4


@pytest.mark.parametrize("presenter", ["direct", "sdl"])
async def test_fine_text_is_exact_at_the_same_size_and_boxed_after_a_resize(window, presenter):
    # Single-pixel strokes, like small text. Any filter or offset would blur them.
    picture = await deep(RAMP.format("if(eq(mod(X,3),0)*lt(mod(Y,16),12),940,64)"))
    luma = planes(picture.data, picture.offset, "obu")
    with Player(DEEP, presenter=presenter) as player:
        show(player, picture)
        raw = player.read(300, 320, 48, 48)
        for y in range(48):
            for x in range(48):
                assert abs(raw[(y * 48 + x) * 4 + 1] - level(luma[(320 + y) * W + 300 + x])) <= 2
        # Wider than the picture. SDL reports the new size through its event queue.
        player.lib.vx_resize(player.handle, 1600, 720)
        pump(player)
        assert player.size == (1600, 720, 1600, 720)
        # Mesa only replaces its buffers once the first resized frame is shown.
        player.draw()
        player.present()
        player.draw()
        assert max(player.read(0, 304, 159, 1)[1::4]) == 0
        assert max(player.read(1441, 304, 159, 1)[1::4]) == 0
        assert player.read(300 + 160, 320, 48, 48) == raw
        # Scaled up by half. Strokes stay bright and the gaps stay dark.
        player.lib.vx_resize(player.handle, 1920, 1080)
        pump(player)
        if sys.platform == "darwin" and player.size[1] != 1080:
            return  # The menu bar takes part of the screen there.
        player.draw()
        row = player.read(450, 481, 90, 1)[1::4]
        assert max(row) > 200 and min(row) < 12


def pump(player):
    import ctypes as ct
    import time

    for _ in range(20):
        while player.lib.vx_poll(player.handle, (ct.c_int * 6)()):
            pass
        time.sleep(0.005)


@pytest.mark.parametrize("presenter", ["direct", "sdl"])
async def test_lost_device_restores_the_picture_and_panel_without_a_keyframe(window, presenter):
    packets = await video(DEEP, 3)
    stream = Stream(DEEP)
    pictures = [stream.parse(p, 0) for p in packets]
    with Player(DEEP, presenter=presenter) as player:
        show(player, pictures[0])
        panel = bytes([255, 0, 0, 255]) * 16
        assert player.lib.vx_panel(player.handle, panel, 4, 4, 0, 0, 4, 4) == 0
        player.lib.vx_layers(player.handle, True, True)
        player.draw()
        assert player.read(10, 10, 1, 1) == bytes([255, 0, 0, 255])
        player.lib.vx_lose(player.handle)
        player.draw()
        assert player.rebuilds == 1
        assert player.read(10, 10, 1, 1) == bytes([255, 0, 0, 255])
        # The decoder kept its references. The next delta frame still decodes.
        player.lib.vx_layers(player.handle, True, False)
        show(player, pictures[1])
        assert grey(player, 424, 48, 4, 4)[1] > 215
        # A second loss with no usable OpenGL falls back to SDL's renderer.
        show(player, pictures[2])
        # A flat area. SDL's software renderer doesn't blend colors at an edge.
        before = grey(player, 300, 200)
        player.lib.vx_rebuild(player.handle, 1)
        player.describe()
        player.draw()
        assert player.renderer != "direct"
        assert all(abs(a - b) < 3 for a, b in zip(before, grey(player, 300, 200), strict=True))


async def test_panel_updates_and_translucency(window):
    picture = await deep(RAMP.format("940"))
    for presenter in ("direct", "sdl"):
        with Player(DEEP, presenter=presenter) as player:
            update = player.lib.vx_panel
            half = bytes([0, 0, 0, 128]) * 64
            assert update(player.handle, half, 8, 8, 0, 0, 4, 4) == -1  # No first full panel.
            assert update(player.handle, half, 8, 8, 0, 0, 8, 8) == 0
            assert update(player.handle, half, 8, 8, 6, 6, 4, 4) == -1
            green = bytes([0, 255, 0, 255]) * 4
            assert update(player.handle, green, 8, 8, 0, 0, 2, 2) == 0
            player.lib.vx_layers(player.handle, True, True)
            show(player, picture)
            assert player.read(40, 40, 1, 1)[:3] == bytes([0, 255, 0])
            assert abs(player.read(900, 500, 1, 1)[0] - 127) <= 2
            player.lib.vx_layers(player.handle, False, True)
            player.draw()
            assert player.read(900, 500, 1, 1)[0] == 0


async def test_hdr_is_refused_until_it_is_negotiated():
    source = RAMP.format("600") + ",setparams=color_trc=smpte2084:color_primaries=bt2020:colorspace=bt709"
    packet = (await video(DEEP, 1, source=source, trc="smpte2084"))[0]
    with Player(DEEP, headless=True) as player, pytest.raises(MediaError):
        player.decode(Stream(DEEP).parse(packet, 0))
