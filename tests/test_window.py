"""Optional Linux window profiles must not change the native SDK or guest trust boundary."""

import hashlib
import json

import pytest

from serve.bundle import Bundle
from serve.library import Archive
from tools.stage import WINDOW_REQUESTS, WINDOW_RUNTIMES, verify_windows

GAME = {"title": "Example", "challenge": "Explore", "controls": ["Left", "Right"]}


def test_window_profile_is_optional_closed_and_survives_a_save(tmp_path):
    assert "window" not in Bundle.description(tmp_path, GAME).public()
    for name in WINDOW_RUNTIMES:
        game = Bundle.description(tmp_path, GAME | {"window": name})
        assert Archive(tmp_path, {"game": game.public()}).bundle() == game
    for fields in [
        {"window": "native --other"},
        {"window": ["pygame"]},
        {"window": "pygame", "turn_limit": 1},
        {"window": "native", "replay": "variant-v1"},
    ]:
        with pytest.raises(ValueError, match=r"[Ww]indow"):
            Bundle.description(tmp_path, GAME | fields)


def test_optional_packages_require_the_same_index_dependencies_and_bytes(tmp_path):
    base = tmp_path / "manifest.json"
    base.write_text(json.dumps({"guest_sha256": "base"}))
    tar = tmp_path / "windows.tar"
    tar.write_bytes(b"optional")
    manifest = tmp_path / "windows.json"
    config = {
        "base_sha256": "base",
        "requested": WINDOW_REQUESTS,
        "sha256": hashlib.sha256(tar.read_bytes()).hexdigest(),
    }
    for bad in (None, {}, config | {"requested": []}, config | {"base_sha256": "changed"}):
        manifest.write_text(json.dumps(bad))
        with pytest.raises(RuntimeError, match="setup --windows"):
            verify_windows(tmp_path)
    manifest.write_text(json.dumps(config))
    assert verify_windows(tmp_path) == tar
    tar.write_bytes(b"modified")
    with pytest.raises(RuntimeError, match="setup --windows"):
        verify_windows(tmp_path)
