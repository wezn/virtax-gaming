"""Deterministic checks for benchmark accounting. No Chromium or VM required."""

import math

import pytest

from .benchmark import (
    Invalid,
    arguments,
    average,
    distribution,
    errors,
    rgb,
    score,
    summary,
    timeline,
    validate,
)
from .protocol import Mode


def submitted(*ids):
    return [
        {
            "id": index,
            "bytes": 12500,
            "received": 1000 * index / 60,
            "submit": 1000 * index / 60 + 0.5,
            "decoded": 1000 * index / 60 + 2,
            "draw": 1000 * index / 60 + 3,
            "queued": 0,
        }
        for index in ids
    ]


CONFIG = dict(client="chromium", height=720, codec="av1", frames=120, samples=0, fps=60, replay=True)


def trial():
    return {
        "codec": "av1",
        "width": 1280,
        "height": 720,
        "changes": 0,
        "sockets": 1,
        "queueMax": 1,
        "backend": "WebCodecs",
        "renderer": "canvas",
        "chromium": "test",
        "frames": submitted(*range(1, 121)),
        "pictures": 120,
        "inputs": [],
        "usage": {"cores": 1, "pss_mib": 150},
        "audio": [{"index": 101, "start": 1040, "queued": 20}],
        "audioPackets": 200,
    }


def test_rank_and_pooling():
    assert distribution([]) is None
    ranks = distribution(list(reversed(range(1, 101))))
    assert ranks == dict(n=100, p50=50, p95=95, p99=99)
    with pytest.raises(Invalid):
        distribution([math.nan])
    first = score(trial(), CONFIG)
    other = score(trial(), CONFIG)
    result = summary([first, other])["chromium"]
    assert result["fps"]["p50"] == 60 and result["mbps"]["p50"] == 6
    assert result["packet_ms"]["n"] == 120 and result["packet_ms"]["p99"] == 3
    assert result["interval_ms"]["n"] == 118 and result["long_gaps"] == 0
    assert result["submit_to_output_ms"]["p50"] == 1.5
    assert result["draw_call_ms"]["p50"] == 1
    assert result["audio_minus_draw_ms"]["p50"] == 20.333


def test_gpu_counters_cover_only_the_measured_window():
    usage = {"at": 10, "seconds": 2}
    samples = [(t, {"gpu_pct": t, "decoder_pct": 0, "watts": None}) for t in (9.9, 10, 11, 12)]
    average(samples, usage)
    assert usage["gpu_pct"] == 10.5 and usage["decoder_pct"] == 0 and "watts" not in usage
    empty = {"at": 50, "seconds": 2}
    average(samples, empty)
    assert "gpu_pct" not in empty


def test_gpu_completion_is_reported_beside_the_draw_call():
    record = trial()
    record["frames"] = [{**row, "done": row["draw"] + 1} for row in record["frames"]]
    result = summary([score(record, CONFIG)])["chromium"]
    assert result["packet_ms"]["p50"] == 3 and result["packet_to_done_ms"]["p50"] == 4


@pytest.mark.parametrize(
    "options", [["--gpu"], ["--lock", "x"], ["--finish"], ["--gpu", "--lock", "x", "--wait", "901"]]
)
def test_hardware_needs_the_lock(options, monkeypatch):
    monkeypatch.setattr("sys.argv", ["benchmark", "--out", "unused", *options])
    with pytest.raises(SystemExit):
        arguments()


def test_same_replay_window_counts_missing_first_middle_and_last_draws():
    record = trial()
    record["frames"] = [r for r in record["frames"] if r["id"] not in (15, 61, 80, 120)]
    result = score(record, CONFIG)
    assert result["frames"] == 57 and result["missing"] == 3
    assert result["long_gaps"] == 1
    assert result["samples"]["audio_minus_draw_ms"] == []


def test_live_distributions_exclude_warmup_and_drain():
    config = {**CONFIG, "replay": False, "samples": 2}
    record = {**trial(), "frames": submitted(1, 2, 4, 5, 6), "begin": 1, "end": 4, "inputs": [20, 30]}
    result = score(record, config)
    assert result["frames"] == 3 and result["missing"] == 1 and result["long_gaps"] == 1
    assert result["samples"]["input_ms"] == [20, 30]
    with pytest.raises(Invalid):
        score(record, {**config, "samples": 3})


@pytest.mark.parametrize(
    "change",
    [
        dict(sockets=2),
        dict(width=1279),
        dict(height=1080),
        dict(codec="h264"),
        dict(audioPackets=199),
        dict(pictures=119),
        dict(changes=1),
        dict(frames=submitted(61, 61)),
        dict(frames=submitted(62, 61)),
        dict(frames=submitted(61, 121)),
        dict(frames=submitted(61)),
    ],
)
def test_reject_mismatches(change):
    with pytest.raises(Invalid):
        score({**trial(), **change}, CONFIG)


def test_validate_server_selection():
    selected = dict(codec="av1", quality="balanced", fps=60)
    validate([selected], CONFIG)
    for connections in [
        [],
        [selected, selected],
        [{**selected, "fps": 30}],
        [{**selected, "quality": "high"}],
    ]:
        with pytest.raises(Invalid):
            validate(connections, CONFIG)


@pytest.mark.parametrize("fps", [60, 120])
def test_impulses_line_up_with_pictures(fps):
    packets = [bytes((1, i)) for i in range(fps)]
    events = timeline(Mode("av1", 720, fps, "balanced"), packets)
    assert len(events) == fps + 100
    assert [data for t, data in events if data[0] == 1] == packets
    for when in (0, 0.5):
        frame, audio = (data for t, data in events if t == when)
        assert frame == packets[int(when * fps)]
        assert len(audio) == 1922 and audio[:6] == b"\x02\x00\x00\x40\x00\x40"


def test_limited_range_and_sample_errors():
    assert rgb(16, 128, 128) == [0, 0, 0]
    assert rgb(235, 128, 128) == [255, 255, 255]
    assert rgb(63, 102, 240) == [255, 1, 0]
    assert errors([1, 2, 3], [1, 2, 3])["psnr_db"] == "identical"
    assert errors([1, 2, 3], [2, 3, 4])["psnr_db"] == 48.13
    with pytest.raises(Invalid):
        errors([1], [])
