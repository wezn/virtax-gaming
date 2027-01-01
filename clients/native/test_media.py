"""CPU-only checks. Including an SDL window without a display, GPU or sound device."""

import pytest

from tools.launcher.audio import Opus

from .fixtures import video
from .media import DecodeError, MediaError, Player
from .protocol import Mode, Sound, Stream


@pytest.mark.parametrize("codec", ["av1", "h264"])
@pytest.mark.parametrize("flight", [True, False])
async def test_decoded_frames_reach_the_surface(codec, flight):
    mode = Mode(codec, 720, 60, "balanced")
    stream = Stream(mode, flight=flight)
    packets = await video(mode, 4, flight=flight)
    with Player(mode, headless=True) as player:
        assert player.renderer == "surface"
        for i, data in enumerate(packets):
            picture = stream.parse(data, 0)
            timing = player.decode(picture)
            player.draw(timing)
            player.present(timing)
            assert timing.packet_bytes == len(data) - picture.offset
            assert timing.downloaded_bytes == timing.uploaded_bytes == 0
            assert timing.converted_bytes == 1280 * 720 * 4
            assert (timing.lamp > 190) == bool(i % 2)
            rgb = player.rgb(426, 50)
            assert min(rgb) > 215 if i % 2 else max(rgb) < 30


async def test_mode_change_resets_references_and_bounds_video():
    mode = Mode("av1", 720, 60, "balanced")
    stream = Stream(mode)
    with Player(mode, headless=True) as player:
        old = stream.parse((await video(mode, 1))[0], 0)
        player.draw(player.decode(old))
        fallback = stream.parse(b"\x05\x68\x01", 1)
        player.configure(fallback)
        new = stream.parse((await video(fallback, 1))[0], 2)
        player.draw(player.decode(new))
        with pytest.raises(MediaError):
            player.rgb(640, 0)
        player.configure(Mode("h264", 720, 30, "balanced"))
        with pytest.raises(DecodeError):
            player.decode(new)
        player.configure(mode)
        with pytest.raises(DecodeError):
            player.decode(Stream(mode).parse(b"\x01\x01\x00\x00\x00garbage", 0))


async def test_window_audio_and_muting(monkeypatch):
    monkeypatch.setenv("SDL_VIDEODRIVER", "dummy")
    monkeypatch.setenv("SDL_AUDIODRIVER", "dummy")
    mode = Mode("h264-52", 720, 60, "balanced")
    stream = Stream(mode)
    with Player(mode, audio=True) as player:
        assert player.renderer == "software"
        for frame in await video(mode, 2, card=True):
            times = player.decode(stream.parse(frame, 0))
            player.draw(times)
            player.present(times)
            assert times.uploaded_bytes == 1280 * 720 * 3 // 2
        assert player.audio_ms == 0
        assert player.audio(Sound(bytes(1920), False))
        assert player.audio(stream.parse(Opus().compress(bytes(1920)), 0))
        assert not all(player.audio(Sound(bytes(1920), False)) for _ in range(50))
        assert 0 <= player.audio_ms <= 80
        player.silence()
        assert player.audio_ms == 0
        with pytest.raises(MediaError):
            player.audio(Sound(b"\xff", True))
        with pytest.raises(MediaError):
            player.audio(Sound(bytes(99), False))
