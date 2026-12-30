import json

import pytest

from tools.window_report import compare
from tools.window_test import references


def pair(root):
    frames = references()
    report = {
        "format": "moment.certification/v1",
        "framework": "love",
        "window": "love",
        "game_sha256": "a" * 64,
        "setup": [],
        "moves": [3, 4],
        "start": frames["start"],
        "buttons": [
            {"button": i, "control": key.title(), "sha": frames[key]}
            for i, key in enumerate(("left", "up", "right", "down"), 1)
        ],
        "returned": frames["returned"],
        "continued_sha": frames["continued"],
        "exact_frames": 7,
        "passed": True,
        "snapshot_replay": True,
        "source_unchanged": True,
        "continued": True,
        "boot_ms": 1000,
        "takeover_ms": 200,
    }
    preview, gpu = root / "local", root / "gpu"
    for folder, engine, renderer in ((preview, "Software replay", "mesa"), (gpu, "Virtax GPU", "virgl")):
        folder.mkdir()
        report.update(engine=engine, renderer=renderer)
        (folder / "love.json").write_text(json.dumps(report))
    return preview, gpu, report


def test_same_build_and_exact_pictures_required(tmp_path):
    preview, gpu, report = pair(tmp_path)
    result = compare(preview, gpu)
    assert result["checks"]["love"]["virtax_takeover_ms"] == 200
    assert result["preview_renderer"] == "mesa" and result["virtax_renderer"] == "virgl"
    report["buttons"][2]["sha"] = "0" * 64
    (gpu / "love.json").write_text(json.dumps(report))
    with pytest.raises(RuntimeError, match="pixels at right"):
        compare(preview, gpu)
    (gpu / "love.json").unlink()
    with pytest.raises(RuntimeError, match="same nonempty"):
        compare(preview, gpu)


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"game_sha256": "b" * 64}, "game_sha256"),
        ({"engine": "Software replay"}, "Wrong"),
        ({"moves": [4, 3]}, "route"),
        ({"snapshot_replay": False}, "snapshot_replay"),
        ({"source_unchanged": False}, "source_unchanged"),
        ({"continued_sha": "0" * 64}, "pixels at continued"),
    ],
)
def test_stale_or_inconsistent_evidence_is_not_published(tmp_path, changes, reason):
    preview, gpu, report = pair(tmp_path)
    (gpu / "love.json").write_text(json.dumps(report | changes))
    with pytest.raises(RuntimeError, match=reason):
        compare(preview, gpu)
