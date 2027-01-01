"""Range audio probes work entirely on generated data."""

import struct
from types import SimpleNamespace

import pytest

from .benchmark import Invalid, score, summary
from .hit_sync import Hits, onset
from .protocol import Sound
from .test_benchmark import CONFIG, trial
from .vm_benchmark import arguments


def pcm(index, left, right=0):
    data = bytearray(1920)
    struct.pack_into("<hh", data, 4 * index, left, right)
    return Sound(bytes(data), False)


def test_first_left_onset_ignores_silence_and_right_channel():
    assert onset(pcm(0, 64, 3000)) is None
    assert onset(pcm(479, -64)) is None
    assert onset(pcm(0, 65)) == 0
    assert onset(pcm(240, -65)) == 5
    assert onset(pcm(479, -32768)) == pytest.approx(479 / 48)
    for sound in (Sound(b"", False), Sound(bytes(1920), True)):
        with pytest.raises(Invalid):
            onset(sound)


def test_hit_pairs_first_sound_and_score_only_after_click():
    probe = Hits()
    level = 255

    def read(x, y):
        assert (x, y) == (690, 75)
        return 0, level, 0

    player = SimpleNamespace(rgb=read)
    probe.picture(player, 0)
    probe.audio(pcm(1, 130), 0)
    assert not probe.reset.is_set() and not probe.confirmed.is_set()
    level = 160
    probe.picture(player, 7)
    assert probe.reset.is_set()
    probe.hit = {"at": 10, "draw": None, "sound": None}
    probe.audio(pcm(0, 0), 14)
    probe.picture(player, 20)
    assert not probe.confirmed.is_set() and probe.hit["sound"] is None
    level = 161
    probe.picture(player, 30)
    probe.picture(player, 32)
    probe.audio(pcm(48, 200), 35)
    probe.audio(pcm(96, 123), 40)
    assert probe.confirmed.is_set() and probe.hit == {"at": 10, "draw": 30, "sound": 36}


def test_sync_sign_silence_and_timing_window():
    record = trial()
    timing = score(record, CONFIG)
    record["hits"] = [
        {"at": 2000, "draw": 2030, "sound": 2020},
        {"at": 2400, "draw": 2420, "sound": 2430},
        {"at": 2800, "draw": 2820, "sound": None},
    ]
    row = score(record, {**CONFIG, "hits": 3})
    samples = row["samples"]
    assert samples["click_to_score_ms"] == [30, 20, 20]
    assert samples["click_to_sound_ms"] == [20, 30]
    assert samples["sound_minus_score_ms"] == [-10, 10]
    for name, values in timing["samples"].items():
        assert samples[name] == values
    result = summary([row])["chromium"]
    assert result["click_to_score_ms"]["n"] == 3 and result["sound_minus_score_ms"]["n"] == 2
    for hit in record["hits"]:
        hit["sound"] = None
    silent = summary([score(record, {**CONFIG, "hits": 3})])["chromium"]
    assert "sound_minus_score_ms" not in silent and silent["click_to_score_ms"]["n"] == 3


@pytest.mark.parametrize("hits", [[], [dict(at=3, draw=2, sound=4)], [dict(at=3, draw=4, sound=2)]])
def test_incomplete_or_impossible_hit_timings(hits):
    with pytest.raises(Invalid):
        score({**trial(), "hits": hits}, {**CONFIG, "hits": 1})


def test_hits_only_for_range():
    base = ["--lock", "coordination", "--out", "new"]
    assert arguments(base).hits == 0
    assert arguments([*base, "--game", "range", "--hits", "32"]).hits == 32
    for game, count in (("range", "-1"), ("range", "33"), ("slipstream", "1")):
        with pytest.raises(SystemExit):
            arguments([*base, "--game", game, "--hits", count])
