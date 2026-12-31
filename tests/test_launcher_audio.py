import random
from unittest.mock import Mock

import pytest

from tools.launcher import audio

SAMPLE = audio.PCM_HEADER + random.Random(34).randbytes(1920)


def test_quiet_frames_drain_then_stop_until_the_next_sound():
    track = audio.Audio()
    assert track.frame(SAMPLE) == SAMPLE
    for _ in range(4):
        assert track.frame(audio.SILENCE) == audio.SILENCE
    assert track.frame(audio.SILENCE) is None
    assert track.frame(SAMPLE) == SAMPLE
    assert track.frame(audio.SILENCE) == audio.SILENCE
    track.select("mute")
    assert track.frame(SAMPLE) is None
    for other in (b"\1picture", b"\5", b"\6", b"\7", b"\x08flight", b"\2header"):
        assert track.frame(other) == other
    track.select("bogus")
    assert track.frame(SAMPLE) is None
    track.select("pcm")
    assert track.frame(SAMPLE) == SAMPLE


def test_only_willing_clients_use_opus_and_missing_library_keeps_sound(monkeypatch):
    codec = Mock(side_effect=OSError)
    monkeypatch.setattr(audio, "Opus", codec)
    track = audio.Audio()
    assert track.frame(SAMPLE) == SAMPLE
    codec.assert_not_called()
    track.select("opus")
    for _ in range(5):
        assert track.frame(SAMPLE) == SAMPLE
    codec.assert_called_once()


def test_opus_reset_on_mute_and_fallback(monkeypatch):
    factory = Mock()
    factory.return_value.compress.return_value = b"\x09encoded"
    monkeypatch.setattr(audio, "Opus", factory)
    track = audio.Audio()
    track.select("opus")
    for _ in range(2):
        assert track.frame(SAMPLE) == b"\x09encoded"
    factory.assert_called_once()
    factory.return_value.compress.assert_called_with(SAMPLE[2:])
    track.select("mute")
    assert track.encoder is None
    track.select("opus")
    factory.return_value.compress.side_effect = ValueError()
    assert track.frame(SAMPLE) == SAMPLE
    assert factory.call_count == 2 and track.encoder is None


def test_optional_codec_bounds_and_byte_layout():
    try:
        opus = audio.Opus()
    except OSError:
        pytest.skip("libopus not installed")
    with pytest.raises(ValueError):
        opus.compress(b"")
    for _ in range(8):
        packet = opus.compress(SAMPLE[2:])
        assert packet.startswith(b"\x09") and 2 <= len(packet) <= 1277
