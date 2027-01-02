"""Drawing a Mac's decoded surface in place must match copying the same picture."""

import sys

import pytest

from .fixtures import video
from .media import MediaError, Player
from .protocol import Mode, Stream

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="Only macOS shares decoded surfaces")


async def pictures(codec, count=1, **kwargs):
    mode = Mode(codec, 720, 60, "balanced")
    stream = Stream(mode)
    return mode, [stream.parse(p, 0) for p in await video(mode, count, mbps=30, **kwargs)]


def pixels(player):
    width, height = player.size[2:]
    return player.read(0, 0, width, height)


def furthest(a, b):
    return max(abs(x - y) for x, y in zip(a, b, strict=True))


@pytest.mark.parametrize("codec", ["av1-10", "av1", "h264"])
@pytest.mark.parametrize("game_colors", [True, False])
async def test_a_shared_surface_draws_the_same_pixels(window, codec, game_colors):
    mode, [picture] = await pictures(codec, game_colors=game_colors)
    with Player(mode, presenter="direct") as player:
        times = player.decode(picture)
        player.draw(times)
        copied = pixels(player)
        assert times.uploaded_bytes and len(set(copied)) > 20
        assert player.lib.vx_surface(player.handle) == 1
        times = type(times)()
        player.draw(times)
        assert times.uploaded_bytes == times.downloaded_bytes == 0
        assert furthest(copied, pixels(player)) <= 1
        # A redraw after a panel change needs no new picture.
        panel = bytes(4)
        assert player.lib.vx_panel(player.handle, panel, 1, 1, 0, 0, 1, 1) == 0
        player.lib.vx_layers(player.handle, True, True)
        player.draw()
        assert furthest(copied, pixels(player)) <= 1
        # So does a lost device.
        player.lib.vx_lose(player.handle)
        player.draw()
        assert player.rebuilds == 1 and player.renderer == "direct"
        assert furthest(copied, pixels(player)) <= 1
        # SDL's own renderer can't share it, so this copies it after all.
        assert player.lib.vx_rebuild(player.handle, 1) == 0
        player.describe()
        player.draw()
        assert player.renderer != "direct" and len(set(pixels(player))) > 20


async def test_hardware_pictures_are_never_copied(window, monkeypatch):
    mode, frames = await pictures("h264", 12)
    try:
        player = Player(mode, presenter="direct", decoder="videotoolbox")
        player.decode(frames[0])
    except MediaError:
        pytest.skip("This Mac has no hardware decoder for H.264")
    player.close()
    seen = []
    for copy in (False, True):
        if copy:
            monkeypatch.setenv("VIRTAX_COPY_VIDEO", "1")
        with Player(mode, presenter="direct", decoder="videotoolbox") as player:
            for index, picture in enumerate(frames):
                times = player.decode(picture)
                player.draw(times)
                player.present(times)
                assert times.hardware and bool(times.downloaded_bytes) == copy
                assert bool(times.uploaded_bytes) == copy
                assert (times.lamp > 190) == bool(index % 2)
            player.draw()
            seen.append(pixels(player))
    assert furthest(*seen) <= 1
