import os
import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tools.launcher import game_volume, portable
from tools.launcher.game_volume import Games, Volume, archive_identity
from tools.launcher.portable import Portable
from tools.launcher.windows_vm import WindowsMachine

pytestmark = pytest.mark.skipif(not game_volume.available(), reason="needs e2fsprogs")


@pytest.fixture
def game(tmp_path, monkeypatch):
    monkeypatch.setattr(game_volume, "RESERVE", 0)
    source = tmp_path / "source"
    (source / "data/levels").mkdir(parents=True)
    (source / "data/empty").mkdir()
    (source / "game.exe").write_bytes(b"MZ original title")
    (source / "data/levels/one.bin").write_bytes(bytes(range(256)) * 300)
    (source / "private.txt").write_text("not selected")
    return Portable(source / "game.exe", ("data",))


def dump(image, path):
    return subprocess.check_output(
        ["/usr/sbin/debugfs", "-R", f"cat {path}", image], stderr=subprocess.DEVNULL
    )


def test_volume_holds_only_the_selected_files_and_is_reused(tmp_path, game):
    games = Games(tmp_path / "games")
    first = games.prepare(game)
    assert first.image.stat().st_mode & 0o777 == 0o400
    assert dump(first.image, "/game/game.exe") == b"MZ original title"
    assert dump(first.image, "/game/data/levels/one.bin") == bytes(range(256)) * 300
    listing = subprocess.check_output(["/usr/sbin/debugfs", "-R", "ls -p /game", first.image], text=True)
    assert "private.txt" not in listing
    second = games.prepare(game)
    assert second.image == first.image and not list(games.directory.glob("build-*"))
    archive = tmp_path / "game.tar"
    game.pack(archive)
    assert archive_identity(archive, "game.exe") == first.identity


def test_build_id_follows_contents_and_not_places_or_times(tmp_path, game):
    games = Games(tmp_path / "games")
    first = games.prepare(game).identity
    copy = tmp_path / "copy"
    shutil.copytree(game.executable.parent, copy)
    os.utime(copy / "game.exe", (1, 1))
    assert games.prepare(Portable(copy / "game.exe", ("data",))).identity == first
    (copy / "data/levels/one.bin").write_bytes(b"patched")
    assert games.prepare(Portable(copy / "game.exe", ("data",))).identity != first


def test_damaged_or_changed_volume_is_rebuilt(tmp_path, game):
    games = Games(tmp_path / "games")
    first = games.prepare(game)
    first.image.chmod(0o600)
    first.image.write_bytes(b"damaged")
    first.image.chmod(0o400)
    assert not Volume.valid(first.folder)
    first.close()
    assert dump(games.prepare(game).image, "/game/game.exe") == b"MZ original title"


def test_failures_leave_nothing_behind(tmp_path, game, monkeypatch):
    games = Games(tmp_path / "games")
    (game.executable.parent / "data/link").symlink_to("/etc/passwd")
    with pytest.raises((ValueError, OSError)):
        games.prepare(game)
    (game.executable.parent / "data/link").unlink()
    monkeypatch.setattr(game_volume, "FSCK", "/bin/false")
    with pytest.raises(subprocess.CalledProcessError):
        games.prepare(game)
    monkeypatch.undo()
    monkeypatch.setattr(game_volume, "RESERVE", 1 << 60)
    with pytest.raises(OSError, match="free disk space"):
        games.prepare(game)
    assert [f.name for f in games.directory.iterdir()] == ["build.lock"]


def test_file_changed_while_preparing_is_refused(tmp_path, game):
    sources = game_volume.scan(game)
    (game.executable.parent / "data/levels/one.bin").write_bytes(b"other")
    with pytest.raises(ValueError, match="changed"):
        Games(tmp_path).copy(game, sources, tmp_path / "copy")


def test_eviction_never_removes_an_open_game(tmp_path, game, monkeypatch):
    games = Games(tmp_path / "games")
    first = games.prepare(game)
    monkeypatch.setattr(game_volume, "KEEP", 0)
    games.evict()
    assert first.image.exists()
    first.close()
    games.evict()
    assert not first.folder.exists()


def test_small_games_fall_back_to_an_archive(tmp_path, game, monkeypatch):
    monkeypatch.setattr("tools.launcher.windows_vm.venus.LAB", tmp_path)
    monkeypatch.setattr(Games, "prepare", Mock(side_effect=OSError("disk is full")))
    vm = WindowsMachine(program=game)
    vm.cached = True
    vm.worker = SimpleNamespace(home=tmp_path)
    vm.template = SimpleNamespace(game_volumes=True)
    vm.prepare_game()
    assert vm.archive.exists() and vm.data is None and len(vm.build_id) == 64
    monkeypatch.setattr(portable, "MAX_BYTES", 10)
    with pytest.raises(OSError, match="full"):
        vm.prepare_game()
