"""Only an explicit host entry can put a file in an offline Windows VM."""

import json
import os
import tarfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from tools.launcher import portable, server, standby
from tools.launcher.library import Library, windows_apps, write
from tools.launcher.portable import Portable


@pytest.fixture
def entry(tmp_path):
    exe = tmp_path / "A trial (64).EXE"
    exe.write_bytes(b"MZexample")
    (tmp_path / "not-included.txt").write_text("host file")
    data = tmp_path / "My data"
    data.mkdir()
    (data / "level.dat").write_bytes(b"first level")
    return {"id": "trial", "name": "Trial", "exe": str(exe), "include": [data.name]}


def test_portable_files_are_explicit_and_paths_never_reach_the_browser(tmp_path, entry):
    catalog = Library(tmp_path / "cfg", tmp_path / "state")
    write(catalog.config, {"apps": [], "virtax_windows": [entry]})
    (only,) = catalog.describe()["apps"]
    assert only["id"] == "win-trial" and only["portable"] and only["vmOnly"]
    public = json.dumps(only)
    assert "include" not in public and str(tmp_path) not in public and "EXE" not in public
    (machine,) = server.configured_games(*catalog.load()[:2], config=catalog.config)
    assert machine.unit == "virtax-win-trial"
    assert not catalog.load()[1][machine.game].command
    worker = Mock(home=tmp_path)

    def inspect(vm, file, destination):
        assert (vm, destination) == ("new", "/opt/venus/portable.tar")
        with tarfile.open(file) as bundle:
            assert bundle.getnames() == ["A trial (64).EXE", "My data/level.dat"]
            assert bundle.extractfile("My data/level.dat").read() == b"first level"
            assert all(item.isfile() and item.mode == 0o644 and not item.uname for item in bundle)

    worker.write.side_effect = inspect
    machine.spec.portable.stage(worker, "new")
    assert not worker.write.call_args.args[1].exists()
    vm, script, _, executable = worker.script.call_args.args
    assert vm == "new" and executable == "A trial (64).EXE" and executable not in script


def test_portable_game_keeps_empty_folders_for_first_run(tmp_path, entry):
    (tmp_path / "My data" / "Saves" / "Player 1").mkdir(parents=True)
    (tmp_path / "Screenshots").mkdir()
    (tmp_path / "Unselected").mkdir()
    entry["include"].append("Screenshots")
    archive = tmp_path / "game.tar"
    Portable.parse(entry).pack(archive)
    with tarfile.open(archive) as bundle:
        folders = [member for member in bundle if member.isdir()]
        assert [member.name for member in folders] == ["My data/Saves/Player 1", "Screenshots"]
        assert all(member.mode == 0o755 and not member.uname and not member.mtime for member in folders)


async def test_unit_gets_only_the_registered_id_and_catalog(tmp_path, entry, monkeypatch):
    config = tmp_path / "host-library.json"
    write(config, {"virtax_windows": [entry]})
    machine = standby.Standby(game="win-trial", config=config)
    unit = AsyncMock(return_value=SimpleNamespace(wait=AsyncMock(return_value=1)))
    monkeypatch.setattr(standby.asyncio, "create_subprocess_exec", unit)
    with pytest.raises(ValueError):
        await machine.enable(codec="--not-an-option")
    args = unit.await_args.args
    assert f"--setenv=VIRTAX_GAME_CATALOG={config}" in args
    assert "--unit=virtax-win-trial.service" in args
    assert entry["exe"] not in args and "--not-an-option" not in args
    with pytest.raises(KeyError):
        standby.Standby(game="win-other", config=config)


@pytest.mark.parametrize(
    "change",
    [
        {"id": "../../game"},
        {"id": "-unit"},
        {"id": "x" * 25},
        {"exe": "relative.exe"},
        {"exe": "/tmp/login.sh"},
        {"exe": "/tmp/.dot.exe"},
        {"exe": "/tmp/bad\n.exe"},
        {"cover": "../private.png"},
        {"include": "all"},
        {"include": ["."]},
        {"include": ["../secrets"]},
        {"include": ["~/.config"]},
        {"include": ["/tmp"]},
        {"shader_cache": "yes"},
        {"shader_cache": 1},
    ],
)
def test_reject_unintended_game_paths(entry, change):
    with pytest.raises(ValueError):
        windows_apps({"virtax_windows": [entry | change]})


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "fifo", "hidden", "duplicate", "size", "count"])
def test_no_link_or_unbounded_archive(tmp_path, entry, kind, monkeypatch):
    extra = tmp_path / "My data" / "extra"
    original = tmp_path / "not-included.txt"
    if kind == "symlink":
        extra.symlink_to(original)
    elif kind == "hardlink":
        extra.hardlink_to(original)
    elif kind == "fifo":
        os.mkfifo(extra)
    elif kind == "hidden":
        extra.with_name(".unrelated").touch()
    elif kind == "duplicate":
        extra.with_name("Level.DAT").touch()
    elif kind == "size":
        monkeypatch.setattr(portable, "MAX_BYTES", 10)
    else:
        monkeypatch.setattr(portable, "MAX_FILES", 2)
    host = Mock(home=tmp_path)
    with pytest.raises(ValueError):
        Portable.parse(entry).stage(host, "copy")
    host.write.assert_not_called()
    host.script.assert_not_called()
