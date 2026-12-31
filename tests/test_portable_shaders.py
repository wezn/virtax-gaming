"""The shader-only cache is populated before the first available session."""

import zipfile
from pathlib import Path
from unittest.mock import Mock

import pytest

from tools.launcher import portable_shaders as cache
from tools.launcher.portable import Portable
from tools.launcher.windows_vm import WindowsMachine

ID = "1234567890abcdef"
BIN = ID + ".dxvk.bin"
LUT = ID + ".dxvk.lut"
DATA = {BIN: b"compiled graphics", LUT: b"DXVK\x05\x003.2.1index"}
SIZES = {k: len(v) for k, v in DATA.items()}


def guest(tmp_path):
    worker = Mock(home=tmp_path)
    worker.script.return_value = "".join(f"{k} {v}\n" for k, v in SIZES.items())
    worker.read.side_effect = lambda vm, path: DATA[Path(path).name]
    return worker


@pytest.mark.parametrize(
    "listing",
    [
        {},
        {BIN: 4},
        {**SIZES, BIN: 0},
        {**SIZES, LUT: 11},
        {**SIZES, BIN: cache.MAX_PAIR},
        {**SIZES, "save.dat": 14},
        {BIN: 5, "../" + LUT: 70},
        {BIN: 5, "b" * 16 + ".dxvk.lut": 80},
    ],
)
def test_ignore_incomplete_mismatched_or_extra_files(tmp_path, listing):
    worker = guest(tmp_path)
    worker.script.return_value = "".join(f"{k} {v}\n" for k, v in listing.items())
    assert cache.Shaders.collect(worker, "builder") is None
    worker.read.assert_not_called()


def test_shader_cache_round_trip_and_invalidation(tmp_path):
    worker = guest(tmp_path)
    compiled = cache.Shaders.collect(worker, "builder")
    assert compiled.files == DATA
    compiled.stage(worker, "fresh")
    for call in worker.write.call_args_list:
        assert call.args[0] == "fresh"
        assert call.args[2] == cache.GUEST + "/" + call.args[1].name
        assert not call.args[1].exists()
    archive = tmp_path / "game.tar"
    archive.write_bytes(b"first version")
    game = Portable(tmp_path / "game.exe", (), True)

    def store(driver=42):
        return cache.ShaderCache(tmp_path / "shaders", game, archive, {"driver": driver})

    saved = store()
    assert saved.load() is None
    saved.save(compiled)
    assert saved.path.stat().st_mode & 0o077 == 0
    assert store().load() == compiled
    assert store(43).load() is None
    archive.write_bytes(b"newer version")
    assert store().load() is None
    with zipfile.ZipFile(saved.path, "a") as f:
        f.writestr("unrelated.log", "unexpected file")
    assert saved.load() is None
    saved.save(compiled)
    saved.path.write_bytes(saved.path.read_bytes().replace(b"compiled", b"corrupted"[:8]))
    assert saved.load() is None
    saved.path.write_bytes(b"incomplete")
    assert saved.load() is None


def test_builder_disk_never_supplies_a_player_or_another_game(tmp_path, monkeypatch):
    game = Portable(tmp_path / "game.exe", (), True)
    game.executable.write_bytes(b"MZour title")
    machine = WindowsMachine(program=game)
    machine.worker = guest(tmp_path)
    machine.cached = True
    machine.template = Mock(version={"build": 2})
    machine.disk = "os"
    monkeypatch.setattr("tools.launcher.windows_vm.venus.LAB", tmp_path)
    calls = []

    def mount(*, build=False):
        assert build and machine.shaders is None
        machine.vm = "unattended"
        calls.append("boot")

    def discard():
        assert machine.vm == "unattended" and machine.shaders.files == DATA
        calls.append("discard")
        machine.vm = None

    machine.start_copy, machine.discard = mount, discard
    machine.prepare()
    assert machine.vm is None and machine.disk == "os"
    assert machine.worker.read.call_count == 2
    assert calls == ["boot", "discard"]
    machine.shaders = None
    machine.prepare()
    assert machine.shaders.files == DATA and calls == ["boot", "discard"]
    game.executable.write_bytes(b"MZupdated title")
    machine.prepare()
    assert calls == ["boot", "discard"] * 2
    assert machine.vm is None
    assert machine.worker.read.call_count == 4


def test_cache_is_optional_and_empty_lookup_tables_are_ignored(tmp_path):
    program = Portable.parse({"exe": str(tmp_path / "game.exe")})
    assert not program.shader_cache
    worker = guest(tmp_path)
    worker.read.side_effect = lambda *_: b"partial"
    assert cache.Shaders.collect(worker, "builder") is None
    worker.read.side_effect = lambda vm, path: b"x" * SIZES[Path(path).name]
    assert cache.Shaders.collect(worker, "builder") is None
