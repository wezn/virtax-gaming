"""Setup checks read catalog metadata without probing hardware or exposing paths."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from tools import venus
from tools.launcher import library, requirements, windows_vm
from tools.launcher.library import Library, write


def test_first_visit_does_not_create_files_or_overwrite_a_broken_catalog(tmp_path):
    catalog = Library(tmp_path / "private.json", tmp_path / "shelf.json")
    assert catalog.describe()["apps"] == []
    assert not list(tmp_path.iterdir())
    catalog.config.write_text('{"apps":[\n"private"')
    with pytest.raises(ValueError, match=r"library.json.*line 2") as error:
        catalog.describe()
    assert str(tmp_path) not in str(error.value) and "private" not in str(error.value)
    assert catalog.config.read_text() == '{"apps":[\n"private"'
    write(catalog.config, {"apps": [{}]})
    with pytest.raises(ValueError, match="name and command"):
        catalog.describe()
    assert not catalog.state.exists()
    write(catalog.config, {"apps": []})
    for damaged in ("{", "null", '{"favorites": 123}'):
        catalog.state.write_text(damaged)
        with pytest.raises(ValueError, match=r"Check shelf.json"):
            catalog.describe()
        assert catalog.state.read_text() == damaged


def test_executable_status_is_private_and_refreshed_once_per_program(tmp_path, monkeypatch):
    catalog = Library(tmp_path / "catalog", tmp_path / "state")
    program = tmp_path / "private-executable"
    write(
        catalog.config,
        {
            "apps": [
                {"id": str(i), "name": f"Game {i}", "command": [str(program), "private-arg"]}
                for i in range(100)
            ]
        },
    )
    check = Mock(wraps=library.executable)
    monkeypatch.setattr(library, "executable", check)
    response = catalog.describe()
    check.assert_called_once_with(str(program))
    assert all(entry["needsInstall"] for entry in response["apps"])
    assert "private" not in json.dumps(response)
    program.touch(mode=0o600)
    assert catalog.describe()["apps"][0]["needsInstall"]
    program.chmod(0o700)
    assert not any("needsInstall" in entry for entry in catalog.describe()["apps"])
    assert not library.executable(tmp_path)
    assert not catalog.state.exists()


def test_portable_file_status_is_distinct_from_a_missing_host_program(tmp_path):
    catalog = Library(tmp_path / "catalog", tmp_path / "state")
    exe = tmp_path / "private.exe"
    game = {"id": "trial", "name": "Trial", "exe": str(exe), "include": ["assets"]}
    write(catalog.config, {"apps": [], "virtax_windows": [game]})
    exe.write_bytes(b"MZ")
    (entry,) = catalog.describe()["apps"]
    assert entry["vmOnly"] and entry["needsFiles"] and "needsInstall" not in entry
    assert "private" not in json.dumps(entry)
    (tmp_path / "assets").mkdir()
    assert "needsFiles" not in catalog.describe()["apps"][0]


def test_requirements_report_only_fixed_codes_and_skip_unconfigured_services(monkeypatch, tmp_path):
    which = Mock(return_value=None)
    monkeypatch.setattr(requirements.shutil, "which", which)
    assert not requirements.prerequisites(False, [])
    which.assert_not_called()
    games = ["range", "slipstream", "win-private"]
    result = requirements.prerequisites(True, games)
    assert set(result) == {"desktop", "portable", "range", "slipstream"}
    assert set(result.values()) == {"systemd-run"}
    which.side_effect = lambda item: item != "ffmpeg"
    assert set(requirements.prerequisites(True, games).values()) == {"ffmpeg"}
    which.side_effect = lambda item: item != "Xvfb"
    monkeypatch.setattr(Path, "is_char_device", lambda _: False)
    assert requirements.prerequisites(True, ["slipstream"]) == {
        "desktop": "display",
        "slipstream": "devices",
    }
    monkeypatch.setattr(Path, "is_char_device", lambda _: True)
    for key in ("ROOT", "CHECKOUT", "STAGE"):
        monkeypatch.setattr(requirements, key, tmp_path)
    assert requirements.virtual("slipstream") == "worker"
    tests = tmp_path / "worker/gpu/tests"
    tests.mkdir(parents=True)
    for script in ("mesa_vm.py", "venus_vm.py"):
        (tests / script).touch()
    assert requirements.virtual("slipstream") == "mesa"
    for staged in ("guest.tar", "manifest.json"):
        (tmp_path / staged).touch()
    assert requirements.virtual("slipstream") == "flight"
    monkeypatch.setattr(venus, "LAB", tmp_path / ".build/venus-gamecast")
    assert requirements.virtual("range") == "windows"
    build = venus.LAB / "range-arm64"
    build.mkdir(parents=True)
    (build / "runtime.tar.zst").touch()
    assert requirements.virtual("range") == "windows"
    for file in (*windows_vm.HELPERS, *windows_vm.RENDERER):
        helper = build / "host" / file
        helper.parent.mkdir(parents=True, exist_ok=True)
        helper.touch(mode=0o700)
    assert requirements.virtual("range") is None
    assert requirements.virtual("portable") == "windows"
