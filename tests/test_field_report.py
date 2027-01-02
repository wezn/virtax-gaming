"""Reports must keep failures, refuse unlike runs and never invent an interval."""

import json

import pytest

from tools.field import report
from tools.field.timing import Invalid

JOB = {
    "device": None,
    "network": "loopback",
    "game": "range",
    "fps": 60,
    "codec": "av1",
    "seconds": 20,
    "hits": 0,
    "decoder": "cpu",
    "stages": True,
    "simulate": False,
}


def result(total, **change):
    event = {"up": 1, "encode_to_packet": 2, "send_queue": 0, "down": 1, "packet_to_draw": 4}
    events = [
        {**event, "to_encoder": total + i - 8, "input_to_draw": total + i, "at": 123.456} for i in range(20)
    ]
    return {
        "status": "ok",
        "app": "a" * 40,
        "worker": "b" * 40,
        "decoder": "cpu",
        "hardware_decode": False,
        "renderer": "software",
        "pixel_format": "I420",
        "output": [0, 0],
        "distinct": {"fps": 60},
        "pacing": {"long_gaps": 1, "freezes": 0, "max_gap_ms": 30},
        "received_without_draw": 0,
        "missing_within_stream": 0,
        "video_mbps": 18,
        "cores": None,
        "events": events,
        **change,
    }


def record(tmp_path, *pairs, name="a", **job):
    lines = [{"schema": 1, "sessions": 2 * len(pairs)}]
    number = 0
    for i, pair in enumerate(pairs):
        for viewer, outcome in zip(report.VIEWERS, pair, strict=True):
            number += 1
            lines.append({"session": number, "job": {**JOB, **job, "viewer": viewer, "pair": i + 1}})
            if outcome is not None:
                lines.append({"session": number, **outcome})
    path = tmp_path / name
    path.write_text("".join(json.dumps(line) + "\n" for line in lines))
    return path


def test_report_compares_complete_pairs_and_counts_every_failure(tmp_path):
    good = [(result(20), result(26))] * 4
    path = record(tmp_path, *good, (result(20), {"status": "refused"}), (result(20), None))
    (row,) = report.summarize(report.load([path]))
    assert row["status"] == {"ok": 10, "refused": 1, "incomplete": 1}
    assert row["complete_pairs"] == 4
    assert row["native_p95_gain_ms"] == 6 and row["native_p95_gain_interval_ms"] == [6, 6]
    assert row["viewers"]["native"]["sessions"] == 6
    stages = row["viewers"]["native"]["stages_ms"]
    assert sum(stages["all"].values()) == pytest.approx(29.5)
    assert stages["slowest"]["to_encoder"] > stages["all"]["to_encoder"]


def test_too_few_pairs_have_no_interval(tmp_path):
    (row,) = report.summarize(report.load([record(tmp_path, *[(result(20), result(26))] * 3)]))
    assert row["native_p95_gain_ms"] == 6
    assert row["native_p95_gain_interval_ms"] is None
    assert row["viewers"]["native"]["p95_interval_ms"] is None


def test_interval_follows_differences_between_sessions(tmp_path):
    pairs = [(result(20), result(20 + 4 * i)) for i in range(5)]
    (row,) = report.summarize(report.load([record(tmp_path, *pairs)]))
    low, high = row["native_p95_gain_interval_ms"]
    assert low < row["native_p95_gain_ms"] <= high
    assert report.summarize(report.load([tmp_path / "a"])) == [row]


@pytest.mark.parametrize("change", [{"app": "c" * 40}, {"decoder": "videotoolbox"}, {"renderer": "metal"}])
def test_unlike_builds_or_viewers_are_never_pooled(tmp_path, change):
    path = record(tmp_path, (result(20), result(26)), (result(20, **change), result(26)))
    with pytest.raises(Invalid):
        report.summarize(report.load([path]))


def test_conditions_stay_separate_and_output_has_no_events(tmp_path, capsys):
    paths = [
        record(tmp_path, (result(20), result(26)), name="traced"),
        record(tmp_path, (result(20), result(26)), name="plain", stages=False),
        record(tmp_path, ({"status": "refused"}, None), name="busy", fps=120),
    ]
    assert report.main(["--json", *map(str, paths)]) == 0
    raw = capsys.readouterr().out
    assert len(json.loads(raw)) == 3
    assert "123.456" not in raw and '"events"' not in raw
    assert report.main([*map(str, paths)]) == 0
    assert "20" in capsys.readouterr().out


def test_damaged_record_is_refused_without_echoing_it(tmp_path, capsys):
    path = tmp_path / "bad"
    path.write_text('{"schema": 1, "sessions": 1}\nsecret-value\n')
    assert report.main([str(path)]) == 1
    assert "secret" not in capsys.readouterr().err
