"""Cross-check the recorded measurements and example inputs without requiring the GB10."""

import hashlib
import json

from serve import cases
from serve.game import ROOT

DOCS = ROOT / "docs"
DATA = DOCS / "evidence"


def read(name):
    return json.loads((DATA / name).read_bytes())


def test_example_files_match_their_manifests():
    for base, filename in ((DOCS, "evidence/SHA256SUMS"), (DATA / "worker", "SHA256SUMS")):
        for line in (base / filename).read_text().splitlines():
            expected, name = line.split("  ", 1)
            with (base / name).open("rb") as f:
                assert hashlib.file_digest(f, "sha256").hexdigest() == expected, name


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
    assert report["regression_passed"] and report["bytes"] > 0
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
