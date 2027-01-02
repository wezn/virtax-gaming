"""Offline checks for the desktop timing and fidelity measurements."""

import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from tools.launcher import capacity_host
from tools.launcher.desktop_probe import host, measure


@pytest.fixture
def log():
    # Four draws, but one duplicate and one intermediate game tick not captured.
    return {
        "start": 5,
        "end": 105,
        "target": 60,
        "requested": {"height": 1440, "fps": 120},
        "clock": [[0.1, 1000], [1, 999]],
        "frames": [
            [t, i, t - 2, 900, 1440, n, False, 0.75]
            for i, (t, n) in enumerate([(10, 3), (24, 4), (40, 4), (80, 6)])
        ],
        "renders": {3: 1006, 4: 1020, 5: 1050, 6: 1070},
        "encoded": [[1007, 60, 900], [1079, 60, 900], [1102, 60, 600]],
        "traffic": [[1008, 1, 900], [1080, 4, 900]],
        "samples": [{"at": 1010, "gpu_pct": 20}, {"at": 1300, "gpu_pct": 100}],
        "received": 5,
        "videoBytes": 125000,
        "audioBytes": 12500,
        "raf": [10, 40, 40, 80],
        "callbacks": 5,
        "sound": [],
        "inputs": [[7, 3], [44, 36]],
        "missing": False,
        "sockets": 1,
        "modes": [],
    }


def test_differentiate_renders_packets_draws_and_repeats(log):
    report = measure.summary(log)
    assert report["render_fps"] == 40
    assert report["encoded_fps"] == 30
    assert report["forwarded_fps"] == 20
    assert report["canvas_ms"]["p99"] == 0.75
    assert report["packet_fps"] == 50
    assert report["draw_fps"] == 40
    assert report["distinct_fps"] == 30
    assert report["raf_callbacks_fps"] == 50
    assert report["raf_samples_fps"] == report["raf_distinct_fps"] == 30
    assert report["repeats"] == report["skipped_renders"] == 1
    assert report["missed_slots"] == 3
    assert report["requested_slots_lost"] == 9
    assert report["at_requested_size"] == 4 and report["scaled_draws"] == 0
    assert report["worst_fresh_gap"] == 56
    assert report["fresh_gap_ms"]["p99"] == 56
    assert report["worst_gap"] == 40
    assert report["video_mbps"] == 10
    assert report["audio_mbps"] == 1
    assert report["host_mean"] == {"gpu_pct": 20}
    assert report["render_to_draw_ms"]["p95"] == 20
    assert report["input_ms"]["p50"] == 19.5


@pytest.mark.parametrize("serial", [None, 2, 9])
def test_reject_bad_markers(log, serial):
    log["frames"][-1][5] = serial
    with pytest.raises(ValueError):
        measure.summary(log)


def test_host_admission_and_teardown_share_the_existing_lock(tmp_path, monkeypatch):
    lock = tmp_path / "lock"
    lock.write_text("existing")
    before = lock.stat()
    monkeypatch.setattr(host, "build", Mock())
    idle = Mock()
    monkeypatch.setattr(host.vm_demo, "check_idle", idle)
    monkeypatch.setattr(host.time, "sleep", Mock())

    def sample(*args, **kwargs):
        with pytest.raises(capacity_host.Refused, match="hardware in use"), capacity_host.exclusive(lock):
            pytest.fail("host check outside lock")
        return {}, None

    monkeypatch.setattr(host, "sample", sample)
    with pytest.raises(LookupError), host.trial(lock) as (folder, _):
        assert folder.exists()
        sample()
        raise LookupError
    assert not folder.exists()
    idle.assert_called()
    with capacity_host.exclusive(lock):
        assert os.path.samestat(before, lock.stat())
        assert lock.read_text() == "existing"
    with pytest.raises(FileNotFoundError), host.trial(tmp_path / "missing"):
        pytest.fail("must not create a coordination file")


def test_scaled_video_and_sound_do_not_inflate_source_counts(log):
    log["frames"][2][4] = 1080
    log["sound"] = [[8, 2.01, 2, 0.01, 0.05], [18, 2.025, 2.01, 0.01, 0.2]]
    report = measure.summary(log)
    assert report["at_requested_size"] == 3
    assert report["scaled_draws"] == report["sound_matches"] == 1
    assert report["sound_gaps_ms"] == 5
    assert report["scheduled_audio_minus_draw_ms"]["p50"] == 23


def test_bad_clock_or_empty_interval_cannot_report_a_success(log):
    log["renders"][3] = 1050
    with pytest.raises(ValueError, match="precedes"):
        measure.summary(log)
    log["end"] = log["start"]
    with pytest.raises(ValueError):
        measure.summary(log)


@pytest.mark.parametrize(
    "height, display, dpr, expected",
    [
        (1440, None, 1, (2560, 1440)),
        (1440, 2160, 2, (1920, 1080)),
        (2160, 1080, 1.25, (1536, 864)),
    ],
)
def test_display_pixels_independent_of_stream(height, display, dpr, expected):
    args = SimpleNamespace(height=height, display_height=display, dpr=dpr)
    assert measure.viewport(args) == {"width": expected[0], "height": expected[1]}


async def test_resize_between_compositor_ticks_but_allow_layout_to_finish(monkeypatch):
    desktop = SimpleNamespace(
        compositor=asyncio.Lock(), args=SimpleNamespace(height=2160, display_height=None, dpr=2)
    )
    sizes = []

    async def resize(size):
        assert desktop.compositor.locked()
        sizes.append(size)

    async def layout(*args):
        assert not desktop.compositor.locked()

    page = Mock(set_viewport_size=resize)
    monkeypatch.setattr(measure, "point", AsyncMock(return_value=[2880, 540]))
    monkeypatch.setattr(measure, "expect", lambda el: SimpleNamespace(to_have_js_property=layout))
    monkeypatch.setattr(measure, "fullscreen", layout)
    monkeypatch.setattr(measure, "exit_fullscreen", layout)
    assert await measure.controls(page, desktop) == [[2880, 540], [2880, 540]]
    assert sizes == [{"width": 1024, "height": 768}, {"width": 1920, "height": 1080}]


def test_callbacks_count_the_key_state_that_survived_until_refresh(log):
    log["sampledAt"] = [12, 42, 62, 81]
    report = measure.summary(log)
    assert report["raf_inputs"] == 2 and report["raf_unsampled_inputs"] == 0
    assert report["raf_input_ms"]["p50"] == 21
    assert report["raf_fresh_gap_ms"]["p50"] == 34.5
    assert report["native_distinct_fps"] == 30
    # A press and release both happened between two refreshes.
    log["raf"] = [80, 80]
    log["sampledAt"] = [81, 98]
    log["frames"][-1][4] = 720
    report = measure.summary(log)
    assert report["native_distinct_fps"] == 20
    assert report["raf_native_distinct_fps"] == 0
    assert report["raf_inputs"] == report["raf_unsampled_inputs"] == 1
    assert report["raf_input_ms"]["p50"] == 37
    assert report["raf_fresh_gap_ms"] is None


@pytest.mark.parametrize("ticks", [[12], [9, 42, 62, 81], [12, 57, 50, 82]])
def test_bad_callback_times_cannot_hide_a_missed_draw(log, ticks):
    log["sampledAt"] = ticks
    with pytest.raises(ValueError):
        measure.summary(log)


def test_resumed_picture_can_be_one_tick_old_but_must_not_predate_the_pause():
    from tools.launcher.desktop_probe.resume import relative_times

    markers = [(5, False), (7, False)]
    renders = {5: 99, 6: 201, 7: 250, 8: 350, 9: 450}
    windows = [(95, 103, 119), (265, 451, 466)]
    assert relative_times(markers, renders, windows) == [(-4, 16, False), (-201, 15, True)]
    with pytest.raises(ValueError, match="did not move"):
        relative_times(markers[:1], renders, [(102, 150, 160)])
    with pytest.raises(ValueError):
        relative_times(markers, renders, windows[:1])


def test_count_outputs_before_canvas_draw_and_report_the_worst_delays(log):
    log["decoded"] = 5  # One output is still waiting at the end.
    for row in log["frames"]:
        row.append(row[2] + 1)
    report = measure.summary(log)
    assert report["decoded_fps"] == 50
    assert report["draw_fps"] == 40
    assert report["packet_to_output_ms"]["p50"] == 1
    assert report["output_to_canvas_ms"]["p50"] == 0.25
    assert report["canvas_ms"]["p50"] == 0.75
    assert report["worst_input_ms"] == 36
    assert report["worst_render_to_draw_ms"] == 20
    assert report["unmatched_sound_intervals"] == 1
    assert report["worst_sound_gap_ms"] == 0
    del log["decoded"]
    assert "decoded_fps" not in measure.summary(log)


@pytest.mark.parametrize("wrong", [None, 7.9, 9.26])
def test_decoder_callback_must_fall_between_receipt_and_canvas_start(log, wrong):
    log["decoded"] = 4
    log["frames"][0].append(wrong)
    with pytest.raises(ValueError, match="decoder output"):
        measure.summary(log)


def test_scheduled_sound_excludes_reversed_or_ambiguous_changes(log):
    def markers(*levels):
        # Schedule 5 ms after receipt, with a 10 ms buffer duration.
        log["sound"] = [[at, at / 1000 + 0.005, at / 1000, 0.01, level] for at, level in levels]
        return measure.summary(log)

    report = markers((0, 0), (11, 0.2), (35, 0.2), (45, 0))
    assert report["sound_matches"] == 1
    assert report["unmatched_sound_intervals"] == 0
    assert report["scheduled_audio_minus_draw_ms"]["p50"] == 6
    assert report["sound_gaps_ms"] == 15 and report["worst_sound_gap_ms"] == 14
    assert markers((0, 0.2), (11, 0))["sound_matches"] == 0
    assert markers((0, 0), (11, 0.2), (33, 0))["sound_matches"] == 0


@pytest.mark.parametrize("interrupted", [False, True])
async def test_delay_bursts_restore_the_private_link(monkeypatch, interrupted):
    link = measure.Link(160, 10)
    seen = []
    page = Mock(evaluate=AsyncMock(side_effect=range(6)))

    async def pause(seconds):
        seen.append((seconds, link.delay_ms))
        if interrupted and len(seen) == 2:
            raise TimeoutError

    monkeypatch.setattr(measure, "asyncio", SimpleNamespace(sleep=pause))
    if interrupted:
        with pytest.raises(TimeoutError):
            await measure.delay_bursts(page, link)
    else:
        bursts = await measure.delay_bursts(page, link)
        assert [row["extra_ms"] for row in bursts] == [160, 245, 180]
        assert seen == [(4, 10), (0.21, 170), (4, 10), (0.295, 255), (4, 10), (0.23, 190)]
    assert link.mbps == 160 and link.delay_ms == 10


@pytest.mark.parametrize(
    "extra,reason",
    [
        ("--delay-bursts --seconds 14", "at least 15 seconds"),
        ("--delay-bursts --seconds 16 --dip 8", "not allowed with argument"),
        ("--simulate-decode-ms 14 --seconds 5", "at least six seconds"),
        ("--simulate-decode-ms 14 --clip frame.ivf", "without --clip"),
        ("--reject-fast", "fast AV1 rate"),
        ("--height 1440 --reject-fast --cpu", "fast AV1 rate"),
        ("--height 1440 --reject-fast --codec h264", "fast AV1 rate"),
        ("--height 1440 --reject-fast --clip frame.ivf", "fast AV1 rate"),
        ("--height 2160", "rate available at this height"),
    ],
)
def test_invalid_pressure_trials_stop_before_host_admission(extra, reason, tmp_path, monkeypatch, capsys):
    args = [
        "probe",
        "--lock",
        "unused",
        "--out",
        str(tmp_path / "frame.json"),
        "--height",
        "1080",
        "--fps",
        "120",
    ]
    monkeypatch.setattr("sys.argv", args + extra.split())
    monkeypatch.setattr(host, "trial", Mock(side_effect=AssertionError("host admission")))
    with pytest.raises(SystemExit) as error:
        measure.cli()
    assert error.value.code == 2 and reason in capsys.readouterr().err
