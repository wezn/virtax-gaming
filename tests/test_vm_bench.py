"""Keep startup, first playable response and steady input timings separate."""

import pytest

from tools.launcher.vm_bench import aggregate, arguments, summary


@pytest.fixture
def sample():
    return {
        "first": 42.5,
        "response": 78,
        "released": 107,
        "draws": [1000, 1010, 1020, 1030],
        "inputs": [20, 30, 10, 25],
        "decode": [4, 5, 6, 7],
        "sizes": [80000, 12500, 12500, 12500],
        "sockets": 1,
        "height": 1080,
        "changes": 0,
    }


def test_startup_does_not_skew_steady_input_or_bitrate(sample):
    result = summary(sample)
    assert result["first_frame_ms"] == 42.5
    assert result["play_to_response_ms"] == 78
    assert result["play_to_release_ms"] == 107
    assert result["input_ms"] == {"median": 22.5, "p95": 30}
    assert result["canvas_fps"] == 100
    assert result["video_mbps"] == 10
    assert result["reconnects"] == 0


def test_runs_pool_inputs_and_report_the_longest_gap_after_switch(sample):
    first = summary(sample)
    second = summary(sample | {"first": 52.5, "inputs": [55, 120], "sockets": 2})
    first["changes"] = [{"gap_ms": 30, "max_gap_ms": 31}, {"gap_ms": 40, "max_gap_ms": 85}]
    result = aggregate([first, second])
    assert result["medians"]["first_frame_ms"] == 47.5
    assert "resume_ms" not in result["medians"]
    assert result["input_samples"] == 6
    assert result["input_ms"] == {"median": 27.5, "p95": 120}
    assert result["reconnects"] == 1
    assert result["switch_gap_ms"] == {"median": 35, "p95": 40}
    assert result["longest_gap_ms"] == 85


@pytest.mark.parametrize("change", [{"first": -1}, {"response": 42}, {"released": 78}, {"inputs": []}])
def test_incomplete_or_out_of_order_measurements_are_rejected(sample, change):
    with pytest.raises(RuntimeError):
        summary(sample | change)


@pytest.mark.parametrize(
    "flags", [["--delay", "20"], ["--mbps", "nan"], ["--samples", "3"], ["--fps", "75"]]
)
def test_bad_trials_fail_before_claiming_a_machine(flags):
    with pytest.raises(SystemExit):
        arguments(flags)
