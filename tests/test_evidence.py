"""Cross-check the recorded measurements and example inputs without requiring the GB10."""

import hashlib
import json
import math
from statistics import median
from xml.etree import ElementTree as ET

import pytest
from PIL import Image, features

from serve import cases
from serve.game import PPM_HEADER, ROOT
from tools.tap_test import expected as pointer_frame
from tools.window_test import expected as window_frame

DOCS = ROOT / "docs"
DATA = DOCS / "evidence"


def read(name):
    return json.loads((DATA / name).read_bytes())


def test_example_files_match_their_manifests():
    for base, filename in ((DOCS, "evidence/SHA256SUMS"), (DATA / "worker", "SHA256SUMS")):
        recorded = set()
        for line in (base / filename).read_text().splitlines():
            expected, name = line.split("  ", 1)
            assert name not in recorded
            recorded.add(name)
            with (base / name).open("rb") as f:
                assert hashlib.file_digest(f, "sha256").hexdigest() == expected, name
        if base == DOCS:
            for folder in ("stream", "practice", "discovery", "windows"):
                assert {p.relative_to(DOCS).as_posix() for p in (DATA / folder).iterdir()} <= recorded


def verified_venus_fps(run):
    assert run["canvas"] == [1920, 1080] and run["raw_mouse_and_score_reset"]
    assert min(run["stereo_hit_peaks"]) > 0.01
    assert run["test_colors"]["max_channel_error"] <= 12
    steady = run["steady"]
    samples = sorted(steady["transitions_ms"])
    assert len(samples) == 144 and min(samples) > 0
    assert steady["key_to_canvas_ms"] == {
        "median": round(median(samples), 2),
        "p95": samples[math.ceil(0.95 * len(samples)) - 1],
    }
    intervals = steady["frames"] - 1
    assert steady["canvas_fps"] == pytest.approx(intervals / steady["seconds"], abs=0.01)
    fresh = (intervals - steady["repeated_frames"]) / steady["seconds"]
    assert steady["fresh_canvas_fps"] == pytest.approx(fresh, abs=0.01)
    return fresh


def test_venus_range_measurements():
    report = read("windows/venus.json")
    assert report["guest"]["d3d11_probe_pixels"] == 3 * 640 * 360
    assert set(report["runs"]) == {"60", "120"}
    for rate, run in report["runs"].items():
        assert verified_venus_fps(run) >= 0.98 * int(rate)


def test_venus_standalone_program_and_reconnect():
    report = read("windows/venus-standalone.json")
    guest = report["guest"]
    assert not guest["internet"]
    assert guest["hostmem_mib"] == 2048 and guest["memory_mib"] == 4096
    assert guest["d3d11_probe_pixels"] == 3 * 640 * 360
    assert guest["texture_pixels"] == 18 * 4096 * 4096
    assert guest["texture_mib"] * 2**20 == guest["texture_pixels"] * 4
    assert guest["dxgi_dedicated_mib"] == guest["dxgi_shared_mib"] == 4096
    assert guest["dxgi_local_budget_mib"] > guest["dxgi_dedicated_mib"]
    assert report["target_fps"] == 120
    assert set(report["runs"]) == {"initial", "reconnect"}
    for run in report["runs"].values():
        assert len(run["first_space_down_up_ms"]) == 2
        assert run["steady"]["repeated_frames"] == 0
        assert 0 < verified_venus_fps(run) <= report["target_fps"] + 1
    samples = [run["steady"] for run in report["runs"].values()]
    times = sorted(t for sample in samples for t in sample["transitions_ms"])
    intervals = sum(sample["frames"] - 1 for sample in samples)
    duration = sum(sample["seconds"] for sample in samples)
    assert report["combined_steady"] == {
        "seconds": round(duration, 3),
        "transitions": len(times),
        "median_ms": round(median(times), 2),
        "p95_ms": times[math.ceil(0.95 * len(times)) - 1],
        "fresh_canvas_fps": round(intervals / duration, 2),
        "skipped_game_frames": sum(sample["skipped_game_frames"] for sample in samples),
    }


def test_window_frameworks_match_the_same_independent_monitor_frames():
    report = read("windows/frameworks.json")
    assert (report["width"], report["height"]) == (1280, 720)
    assert set(report["checks"]) == set(
        "glfw godot3 godot4 godot4-web love phaser phaser-webgl pygame sdl2 three wasm web webgl".split()
    )
    assert len({sample["game_sha256"] for sample in report["checks"].values()}) == 13
    assert report["frames"] == {
        "start": window_frame(0, 0),
        "left": window_frame(-1, 0),
        "up": window_frame(0, -1),
        "right": window_frame(1, 0),
        "down": window_frame(0, 1),
        "returned": window_frame(1, 1),
        "continued": window_frame(0, 1),
    }
    for sample in report["checks"].values():
        assert len(bytes.fromhex(sample["game_sha256"])) == 32
        assert sample["preview_exact_frames"] == sample["virtax_exact_frames"] == 7
        assert sample["snapshot_replay"] and sample["continued"] and sample["source_unchanged"]


def test_drag_endpoints_survive_the_handoff_and_the_next_move():
    samples = read("windows/drag.json")
    positions = {
        "start": (240, 180),
        "button-1": (208, 180),
        "tap": (200, 40),
        "drag": (384, 216),
        "move-01": (384, 216),
        "move-02": (70, 120),
        "move-03": (38, 120),
        "move-04": (200, 40),
        "returned": (200, 40),
        "continued": (168, 40),
    }
    assert samples["probe"]["screens"] == {
        f"{name}.png": pointer_frame(False, xy) for name, xy in positions.items()
    }
    assert samples["probe"]["window_size"] == [480, 360]
    assert samples["bankshot"]["window_size"] == [1280, 720]
    assert len(samples["bankshot"]["screens"]) == 12
    for sample in samples.values():
        assert sample["passed"] and sample["visible_change"]
        assert sample["snapshot_replay"] and sample["continued"] and sample["source_unchanged"]
        frames = sample["screens"]
        assert sample["independent_probes"][-2:] == ["Tap", "Drag"]
        assert frames["move-01.png"] == frames["drag.png"] != frames["tap.png"]
        assert frames[f"move-{len(sample['moves']):02}.png"] == frames["returned.png"]
        assert frames["returned.png"] != frames["continued.png"]
        assert len(sample["moves"][0]) == 4
        assert len({frames[k] for k in frames if not k.startswith("move-") and k != "returned.png"}) == (
            len(sample["independent_probes"]) + 2
        )


def test_window_motion_reports_and_browser_fallback():
    report = read("windows/motion.json")
    for sample in report["samples"].values():
        assert sample["verified_native_and_fallback"]
        for field in ("frames", "before_bytes", "after_bytes"):
            assert sum(move[field] for move in sample["moves"]) == sample[field]
        assert sample["after_bytes"] < sample["before_bytes"]
    checks = report["scroll_browser_checks"]
    assert {name.split()[0] for name in checks} == {"chromium", "firefox", "webkit"}
    count = 0
    for run in checks.values():
        for kind in ("desktop", "mobile"):
            data = run[kind]
            assert data["png_fallback"] and data["delayed_studio_matched"]
            assert data["pan_frames"] >= data["packed_frames"] > 0
            count += data["verified_poses"]
    assert count == 159


def test_camera_references_preserve_the_original_frames_and_bound_reconnects():
    camera = read("windows/camera.json")
    chart = camera["samples"]["scroll-a"]
    previous = read("windows/motion.json")["samples"]["Star Chart"]
    assert chart["sequence_sha256"] == previous["sequence_sha256"]
    assert chart["before_bytes"] == previous["after_bytes"]
    for sample in camera["samples"].values():
        for field in ("frames", "before_bytes", "after_bytes", "promotions", "delayed_checks"):
            assert sum(move[field] for move in sample["moves"]) == sample[field]
        for move in sample["moves"]:
            assert 0 < move["promotions"] <= camera["max_references"]
            assert 1 < move["delayed_checks"] < move["frames"]
            assert move["after_bytes"] < move["before_bytes"]
    checked = 0
    for browser in camera["browsers"].values():
        for kind in ("desktop", "mobile"):
            run = browser[kind]
            assert run["camera_references"] and run["png_fallback"] and run["delayed_studio_matched"]
            checked += run["verified_poses"]
    assert checked == 119
    runs = camera["constrained"]["runs"]
    for first, last in zip(runs["before_f89a487"], runs[camera["revision"]], strict=True):
        assert first["tick"] == last["tick"] and first["full"] > last["full"] == 1
        assert last["pan"] == last["frames"] - 1 and last["painted"] > 1
        assert last["bytes"] < first["bytes"]


def test_returned_camera_is_distinct_from_source_and_can_continue():
    run = read("windows/journal.json")
    assert run["engine"] == "Virtax GPU" and run["source_unchanged"]
    moves = run["moves"]
    assert len(moves) == 16 and sum(m["frames"] for m in moves) == 1318
    assert [m["button"] for m in moves] == [3, 4, 1, 2] * 3 + [3, 4, 1, 4]
    stops = [m["sha"] for m in moves]
    assert stops[:4] * 3 == stops[:12] and stops[3] == run["start"]
    assert len(set(stops)) == 5 and run["handoff"] == stops[-1] != run["start"]
    assert run["continued"]["button"] == 2 and run["continued"]["sha"] == stops[2]
    assert all(0 < m["journal_bytes"] < 4 << 20 for m in [*moves, run["continued"]])
    assert 0 < run["handoff_gpu_bytes"] < 4 << 20


@pytest.mark.skipif(not features.check("webp"), reason="Optional WebP decoder unavailable")
def test_beacon_recording_matches_the_original_monitor_sequence():
    clip = read("windows/motion.json")["recording"]
    sequence = hashlib.sha256()
    with Image.open(DATA / "windows/beacon-bay.webp") as recording:
        assert recording.size == (1280, 720) and recording.n_frames == clip["frames"] == 53
        for i in range(recording.n_frames):
            recording.seek(i)
            digest = hashlib.sha256(PPM_HEADER + recording.convert("RGB").tobytes())
            if i == 0 or i == recording.n_frames - 1:
                assert digest.hexdigest() == clip["first"] == clip["last"]
            sequence.update(digest.digest())
    assert sequence.hexdigest() == clip["sequence_sha256"]


def test_opening_playtest_preserves_the_source_and_stops_before_the_solution():
    clip = read("discovery/recording.json")
    assert clip["independent_players"] == len(clip["player_frames"]) == 3
    assert len({clip["initial"], *clip["player_frames"]}) == 4
    assert clip["initial"] == clip["source_after"] != clip["closing_board"]
    assert clip["return"] in clip["player_frames"]
    assert clip["return"] == clip["restored"] != clip["continued"]
    assert clip["outcome"] == "ready" and clip["private_note_hidden"] and not clip["errors"]
    assert clip["wall_images_checked"] > 0 and clip["undecoded_images"] == 0
    browsers = read("discovery/browsers.json")
    assert set(browsers) == {"chromium", "firefox", "webkit"}
    for engine, results in browsers.items():
        assert {"board", "puzzle", "puzzle-expanded", "puzzle-resumed"} <= set(
            results["practice"]["checked"]
        )
        for group, count in (("general", 51), ("practice", 19)):
            report = results[group]
            assert report["browser"] == engine and len(set(report["checked"])) == count
            assert report["axe"] and not report["errors"] and not report["violations"]


def test_recorded_gate_cases_match_the_returns_and_control():
    browser = read("neon/walkthrough.json")
    proof = read("worker/proof.json")
    for record, path in ((browser, "neon/download.json"), (proof, "worker/gate.json")):
        fixture = cases.read(DATA / path)
        assert fixture["game_sha256"] == proof["game_sha256"]
        assert fixture["pixels"] == {"start": record["start"]["sha"], "observed": record["handoff"]["sha"]}
        assert fixture["start"]["field"] == record["start"]["field"]
        original, patched = (record["regression"][rule] for rule in ("original", "patched"))
        assert cases.fixture(original) == fixture["observed"]
        assert original["frame"] == record["handoff"]["sha"]
        assert not original["passed"] and patched["passed"]
        assert patched["blocked"] == patched["tested"] == 19
        cleared = record["regression"]["cleared"] if record is browser else record["cleared_field"]["after"]
        assert cleared["power"] == original["power"] and cleared["rule"] == original["rule"]
        assert cleared["wind"] != original["wind"] and cleared["outcome"] != original["outcome"]
    assert browser["source_independent"] and browser["promotion_verified"]
    assert len({row["field"] for row in browser["results"]}) == 3
    replay = browser["cli_replay"]
    assert replay["same_build"] and replay["initial_frame_equal"] and replay["original"]["frame_equal"]
    assert all(row["initial"] == proof["source"] for row in proof["players"])
    assert proof["remaining"] == dict.fromkeys(("networks", "machines", "disks", "points"), 0)


def test_saved_board_trace_matches_the_reopened_playtest():
    run, trace = read("kit/walkthrough.json"), read("kit/inputs.json")
    assert run["verified_after_restart"] and run["test_archive_removed"]
    assert trace["steps"] == [
        {"at": i, "button": n} for i, n in enumerate(run["buttons"], start=run["start"]["tick"])
    ]
    assert run["replay"]["tested"] == len(trace["steps"])
    assert trace["pixels"]["start"] == run["start"]["sha"]
    assert trace["pixels"]["observed"] == run["handoff"]["sha"] == run["replay"]["frame"]
    assert trace["observed"]["field"] == run["handoff"]["field"] != run["advanced"]


def test_full_room_starts_on_the_worker_frame_and_revokes_every_ticket():
    room = read("capacity.json")
    assert room["initial"] == read("worker/proof.json")["source"]
    assert room["active"] + room["waiting"] == room["revoked"] == 15
    assert room["slot_reused"] and [r["reports"] for r in room["rounds"]] == [3, 6]
    assert (room["extra_join_status"], room["full_status"], room["closed_join_status"]) == (429, 409, 410)


def test_reconnected_player_returned_the_same_hardware_frame_once():
    link = read("reconnect.json")
    assert link["sockets"] == ["wss", "wss"] and link["private_routes_absent"]
    assert link["same_pixels"] and link["draft_preserved"]
    assert link["joined"] == link["runs"] == 1
    assert link["handoff"] == read("worker/proof.json")["handoff"]["sha"]


def test_repeated_gpu_rooms_finish_cleanly():
    log = read("soak.json")
    assert log["hardware"] and log["clean_shutdown"] and not any(log["remaining"].values())
    assert len(log["completed"]) == log["clean_rounds"] == 12
    assert log["verified_viewers"] == 2 * log["verified_handbacks"] == 72
    assert [r["round"] for r in log["completed"]] == list(range(1, 13))
    assert all(0 < r["report_to_refill_ms"] < r["ms"] for r in log["completed"])


def test_backup_drill_verified_three_distinct_screens_and_a_fresh_boot():
    report = read("backup.json")
    assert report["hardware"] and report["verified"] and report["retry_skipped"] and report["dry_run"]
    assert report["regression_passed"] and report["saved_junit_identical"] and report["bytes"] > 0
    assert report["selected_report"] and report["selected_batch"] and report["results_only_bytes"] > 0
    assert report["selected_run_bytes"] + report["results_only_bytes"] == report["bytes"]
    assert set(report["matched_frames"]) == {"start", "returned", "continued"}
    assert len(set(report["matched_frames"].values())) == 3
    assert all(len(bytes.fromhex(value)) == 32 for value in report["matched_frames"].values())
    assert 0 < report["backup_ms"] + report["restore_ms"] < report["total_ms"]


def test_successive_rooms_keep_source_and_return_separate():
    session = read("rounds/rounds.json")
    case = read("rounds/relay.json")
    assert session["hardware"] and session["undo_independent"] and session["replay_verified"]
    assert len({session[k] for k in ("start", "return", "takeover")}) == 3
    assert session["round_two_start"] == session["takeover"] == case["pixels"]["start"]
    assert session["restored_round_start"] == session["return"]
    assert case["setup"] == [3, 2, 3] and session["setup_moves"] == 3
    assert case["steps"] == [{"at": 3, "button": 4}]


@pytest.mark.parametrize(("file", "rounds"), [("rounds", 32), ("hour", 64), ("candidate", 12)])
def test_stream_repeated_the_same_six_moves_across_every_batch(file, rounds):
    run = read(f"stream/{file}.json")
    samples = run["completed"]
    assert run["hardware"] and run["clean_shutdown"] and not any(run["remaining"].values())
    assert run["clean_rounds"] == len(samples) == run["verified_result_sets"] == rounds
    assert [row["round"] for row in samples] == list(range(1, rounds + 1))
    assert [row["handbacks"] for row in samples] == [6, 5] * (rounds // 2)
    assert run["full_batches"] == run["final_batches"] == rounds // 2
    assert run["verified_viewers"] == rounds * 6 and run["accepted_turn_offers"] == rounds * 3
    assert run["verified_handbacks"] == sum(row["handbacks"] for row in samples) == rounds * 11 // 2
    assert run["distinct_tests"] == 6
    if file == "candidate":
        assert [row["one_step_listing"] for row in samples] == [False, True] * 6
        assert run["matched_broadcasts"] == 12
        assert run["broadcast_updates"] >= 48 and run["broadcast_frames"] >= 48
    if file == "hour":
        assert run["think_seconds"] == 35 and run["elapsed_ms"] >= 3600000
        assert all(row["ms"] >= 35000 and row["studio_rss_bytes"] and row["open_files"] for row in samples)
        assert run["matched_broadcasts"] == rounds
        assert run["broadcast_updates"] >= rounds * 4 and run["broadcast_frames"] >= rounds * 4


def test_waiting_on_one_link_does_not_reserve_a_seat_or_relist_after_restart():
    lobby = read("stream/lobby.json")
    assert lobby["hardware"] and lobby["rounds"] == lobby["visitors"] == 2
    assert lobby["automatic_admissions"] == 0 and lobby["one_step_listing"]
    assert lobby["retry_after_observed"] and lobby["joined_without_preview"]
    assert lobby["resume_after_hide"] and lobby["revoked"]
    restart = read("stream/lobby-restart.json")
    assert restart["hardware"] and restart["launches"] == 3
    assert restart["same_waiting_link"] and not restart["listed_on_restart"]
    assert restart["fresh_private_links"] and restart["played_after_restart"]
    assert restart["reset_verified"] and restart["offline_revocation"] and not restart["browser_errors"]


def test_full_capacity_and_timed_turns():
    load = read("stream/load.json")
    assert load["engine"] == "Virtax GPU"
    assert load["active"] == load["promoted"] == len(load["move_ms"]) == 8
    assert load["waiting"] == 64 and load["excess_status"] == 429
    assert load["active"] + load["waiting"] == load["revoked"] == len(load["join_ms"]) == 72
    assert load["lobby"]["polls"] == 600 and load["lobby"]["limited_polls"] == 100
    assert load["lobby"]["posters"] == 120 and load["lobby"]["limited_posters"] == 20
    assert load["lobby"]["admitted"] == load["revoked"] and load["lobby"]["elapsed_ms"] > 0
    assert load["batch_sizes"] == [6, 2] and load["retried"] == 2
    handoff = read("stream/turns.json")
    assert handoff["hardware"] and handoff["clean_shutdown"] and handoff["same_start"]
    assert handoff["expired"] == handoff["passed"] == handoff["accepted"] == 1
    assert handoff["unchanged_guest"] and handoff["reconnect_preserved_deadline"]


def test_combined_suites_and_deliberate_score_change():
    run = read("stream/batches.json")
    assert run["hardware"] and run["clean_shutdown"] and run["matching_junit"]
    assert run["selected_batches"] == 3 and run["reports"] == run["linked_reports"] == 8
    assert run["distinct_tests"] == 2 and run["save_end"] and run["consent_reset"]
    campaign = ET.parse(DATA / "stream/combined.xml")
    observations = [json.loads(row.text) for row in campaign.findall("testcase/system-out")]
    assert len(observations) == run["distinct_tests"]
    assert all(row["original"]["frame_equal"] and row["patched"]["blocked"] == 19 for row in observations)
    selection = read("stream/selection.json")
    assert not selection["hardware"] and selection["strict_passes"] == 64
    assert selection["stop_verified"] and selection["reloaded_while_running"]
    assert selection["verified_first_and_last_reports"] and selection["unchanged_source"]
    assert selection["retained_junit_identical"] and selection["unchanged_after_rerun"] == 64
    feedback = read("stream/feedback.json")
    assert not feedback["hardware"] and feedback["distinct_boards"] == 64
    assert feedback["simulated_reports"] == 1536 and feedback["batches"] == 256
    assert feedback["verified_note"] and feedback["search_requests"] == 0
    assert feedback["full_warning"] and feedback["slots_after_removal"] == 1
    assert feedback["single_fixture_identical"] and feedback["strict_replay"]
    assert not feedback["browser_errors"]
    original = ET.parse(DATA / "stream/compatible.xml")
    broken = ET.parse(DATA / "stream/expected-failure.xml")
    assert len(original.findall("testcase")) == len(broken.findall("testcase")) == 2
    assert not original.findall("testcase/failure") and not original.findall("testcase/error")
    assert not broken.findall("testcase/error")
    (failure,) = broken.findall("testcase/failure")
    assert "score" in failure.text
    changed = [json.loads(item.text) for item in broken.findall("testcase/system-out")]
    assert len(changed) == 2 and all(row["frame_equal"] and row["initial_frame_equal"] for row in changed)
    (mismatch,) = [item for item in changed if not item["passed"]]
    assert mismatch["mismatches"] == ["score"]
    assert mismatch["expected"]["score"] == 1 and mismatch["observed"]["score"] == 2
    comparison = read("stream/comparison.json")
    current, reference = comparison["current"], comparison["baseline"]
    assert current["recorded"] == reference["recorded"] and current["build"] != reference["build"]
    assert current["engine"] == reference["engine"] == "Virtax GPU"
    assert current["strict_pixels"] is reference["strict_pixels"] is False
    assert reference["passed"] == current["total"] == 2 and current["failed"] == 1
    assert comparison["tests"] == [
        {
            "name": case.get("name"),
            "before": "passed",
            "after": "failed" if case.find("failure") is not None else "passed",
        }
        for case in broken.findall("testcase")
    ]


def test_incomplete_saves_and_restarts_preserved_submissions():
    expiry = read("stream/expiry.json")
    assert (
        expiry["hardware"] and expiry["expired"] and expiry["held_for_retry"] and expiry["clean_shutdown"]
    )
    recovery = read("stream/recovery.json")
    assert recovery["verified_returns"] == recovery["returns_before_crash"] == 2
    assert recovery["offline_results_verified"] and recovery["rotated"] and recovery["suspended"]
    assert recovery["batch_survived_restart"] and recovery["after_dismissal"] == 1
    assert recovery["staged_build_recovered"] and recovery["source_folder_removed"]
    assert recovery["protected_removal_blocked"] and recovery["auto_collection_preserved"]
    assert recovery["next_return_recovered"] and recovery["final_batch_verified"]
    assert recovery["remaining_resources"] == 0
    held = read("stream/final-save.json")
    assert held["hardware"] and held["expired"] and held["recovered_after_crash"]
    assert held["offline_results_verified"]
    assert held["stale_credentials_rejected"] and held["blocked_stop"] and held["protected_suspend"]
    assert held["recovered_seats"] == held["remaining_resources"] == 0
    assert held["verified_final_batches"] == 1 and held["verified_return"]
    assert len(held["startup_ms"]) == 3 and all(t > 0 for t in held["startup_ms"])


def test_stream_viewer_and_compatibility_rehearsals():
    link = read("stream/proxy.json")
    assert link["engine"] == "Virtax GPU" and link["sockets"] == ["wss", "wss"]
    assert link["runs"] == 1 and link["one_way_delay_ms"] == 40
    assert link["mbps_per_direction_per_connection"] == 10
    assert link["viewer_check"]["transport"] == "https" and link["viewer_check"]["websocket"]
    assert link["viewer_check"]["matching_assets"] == 16
    assert link["viewer_check"]["device_check_page"]
    assert set(link["device_checks"]) == {"chromium", "firefox", "webkit"}
    for check in link["device_checks"].values():
        assert check["anonymous"] and check["preserved_tab"] and check["wss"]
        assert check["reserved_seats"] == 0
    assert all(
        link["viewer_check"][key]
        for key in ("ready", "same_studio", "viewer_page", "lobby_page", "private_routes_hidden")
    )
    assert link["studio_viewer_check"] and link["stream_views_at_check"] == 1
    assert link["lobby_scan_reserved_seats"] == 0
    assert link["h264"]["encoder"] == "libx264" and link["h264"]["crf"] == 28
    assert link["h264"]["pixel_format"] == "yuv420p"
    for kind in ("waiting_qr", "listed_qr", "qr"):
        assert link[f"{kind}_widths"] == [1920, 1280, 854]
        assert link["h264"][f"{kind}_heights"] == [1080, 720, 480]
    assert link["private_routes_absent"] and link["draft_preserved"] and link["same_pixels"]
    assert link["address_limit"] == 429 and link["joined"] == 1
    web = read("stream/browsers.json")
    assert len(set(web["views"])) == len(web["views"]) == 49
    assert {
        "device-check",
        "device-check-unavailable",
        "device-check-offline",
        "device-check-passed",
        "device-check-blocked",
    } <= set(web["views"])
    assert {
        "lobby-controls",
        "keep-lobby",
        "kept-lobby",
        "share-to-lobby",
        "stream-idle",
        "stream-connected",
    } <= set(web["views"])
    assert {"test-feedback", "history", "compare-reports", "feedback-group", "feedback-search"} <= set(
        web["views"]
    )
    assert {r["browser"] for r in web["browsers"]} == {"chromium", "firefox", "webkit"}
    assert all(r["axe"] and not r["violations"] and not r["errors"] for r in web["browsers"])


def test_practice_returns_the_same_frame_and_keeps_the_next_step_available():
    data = read("practice/browsers.json")
    hardware = read("practice/gpu.json")
    proxy = read("practice/https.json")
    engines = {"chromium", "firefox", "webkit"}
    assert set(data) == engines
    assert hardware["hardware"] and proxy["engine"] == "Virtax GPU"
    assert hardware["takeover_frame"] == proxy["handoff"]
    assert proxy["pinned_link_copied"] and proxy["share_sheet_simulated"]
    assert proxy["private_routes_absent"] and proxy["draft_preserved"] and proxy["same_pixels"]
    assert len(set(hardware["checked"])) == 12
    assert (hardware["returned_tick"], hardware["continued_tick"]) == (39, 56)
    for engine, scenarios in data.items():
        assert len(set(scenarios["general"]["checked"])) == 51
        assert {"stream-setup", "turn-offer", "back-in-lobby"} <= set(scenarios["general"]["checked"])
        assert scenarios["practice"]["checked"] == hardware["checked"]
        assert not scenarios["practice"]["hardware"]
        for report in scenarios.values():
            assert report["browser"] == engine
            assert report["axe"] and not report["errors"] and not report["violations"]
    for trial in [hardware, *(r["practice"] for r in data.values())]:
        assert trial["axe"] and not trial["errors"] and not trial["violations"]
        assert trial["returned_in_same_tab"] and trial["reloaded"] and trial["expired_pass_recovered"]
        assert trial["blocked_storage_fallback"] and trial["private_clipboard_fallback"]
        assert trial["native_fullscreen"] and trial["expanded_kit_submission"]
        assert trial["takeover"] and trial["continued_tick"] > trial["returned_tick"]
        assert trial["patch_verified"]


def test_signal_cove_kit_reproduces_the_visitor_and_the_creator_wins():
    report = read("stream/starter.json")
    exported = read("stream/signal-cove.json")
    assert report["hardware"] and report["engine"] == "Virtax GPU"
    assert report["axe"] and not report["browser_errors"] and report["independent_staging"]
    assert report["width_checks"] == [320, 390, 768, 1280] and report["views"] == ["studio", "phone", "won"]
    assert report["private_note_verified"] and report["outcome"] == "won"
    assert len({report["source"], report["returned"], report["takeover"]}) == 3
    assert exported["format"] == "moment.replay/v1" and exported["game_sha256"] == report["build"]
    assert exported["pixels"] == {"start": report["source"], "observed": report["returned"]}
    assert exported["steps"] == [
        {"at": n, "button": button} for n, button in enumerate(report["solution"][:-1])
    ]
    assert "note" not in exported and "author" not in exported
    replay = report["rebuild"]
    assert replay["engine"] == report["engine"] and replay["game"] == exported["title"] == "Signal Cove"
    assert replay["tested"] == len(exported["steps"]) and replay["strict_pixels"]
    assert replay["expected"] == exported["expect"] and replay["observed"] == exported["observed"]
    assert (
        replay["same_build"]
        and replay["passed"]
        and replay["initial_frame_equal"]
        and replay["frame_equal"]
    )
    assert not replay["mismatches"]


def test_saved_starts_reopened_independently_of_original_library():
    run = read("stream/starts.json")
    assert run["hardware"] and run["clean_shutdown"] and run["original_process"]
    assert run["starts"] == 3 and run["backup_bytes"] == 4_285_127_261
    assert run["first"] != run["second"] == run["restored_player"]
    assert run["independent_source"] and run["undo_verified"] and run["axe"]
