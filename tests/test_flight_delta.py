"""Changed-page archives on synthetic files. No worker or guest."""

import os
from random import Random
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from serve.library import StorageFull
from tools.launcher import flight_delta
from tools.launcher import vm_hibernate_test as trial

LIMITS = {"maximum": 32 << 20, "reserve": 0}


@pytest.fixture
def folders(tmp_path):
    """An opening, a played copy with changed, longer and shorter files, and a worker."""
    random = Random(23)
    opening, played = tmp_path / "opening", tmp_path / "played"
    for folder in (opening, played):
        folder.mkdir()
    for n, name in enumerate(flight_delta.FILES):
        data = random.randbytes(1 + n * 999 + flight_delta.STRIPE * (1 + n // 2))
        (opening / name).write_bytes(data)
        data = bytearray(data)
        if name not in ("boot.ext4", "ram.raw"):
            data = data[:-5000] if n % 2 else data + bytes(9000)
        for _ in range(4 + n):
            data[random.randrange(len(data))] ^= 0xA5
        (played / name).write_bytes(data)
    return opening, played


def worker(opening, tmp_path):
    folder = tmp_path / f"worker-{len(list(tmp_path.iterdir()))}"
    folder.mkdir()
    for name in flight_delta.FILES:
        (folder / name).write_bytes((opening / name).read_bytes())
    return folder


def test_rebuild_every_component_from_changed_pages(folders, tmp_path):
    opening, played = folders
    path = tmp_path / "pages"
    changed = flight_delta.write(played, opening, path, **LIMITS)
    assert path.stat().st_mode & 0o777 == 0o600
    assert 0 < changed["ram.raw"] <= 6 * flight_delta.PAGE
    assert path.stat().st_size < sum((played / n).stat().st_size for n in flight_delta.FILES) / 20
    copy = worker(opening, tmp_path)
    flight_delta.apply(path, copy)
    for name in flight_delta.FILES:
        assert (copy / name).read_bytes() == (played / name).read_bytes()


@pytest.mark.parametrize("damage", ["short", "header", "extra", "empty", "page", "digest"])
def test_refuse_damaged_archives(folders, tmp_path, damage):
    opening, played = folders
    path = tmp_path / "pages"
    flight_delta.write(played, opening, path, **LIMITS)
    data = bytearray(path.read_bytes())
    if damage == "short":
        del data[-1]
    elif damage == "header":
        data[0] ^= 1
    elif damage == "extra":
        data += b"x"
    elif damage == "empty":
        data.clear()
    else:
        data[len(data) // 2 if damage == "page" else -1] ^= 1
    path.write_bytes(data)
    with pytest.raises(ValueError):
        flight_delta.apply(path, worker(opening, tmp_path))


def test_refuse_a_different_opening(folders, tmp_path):
    opening, played = folders
    path = tmp_path / "pages"
    flight_delta.write(played, opening, path, **LIMITS)
    other = worker(opening, tmp_path)
    data, new = bytearray((other / "boot.ext4").read_bytes()), (played / "boot.ext4").read_bytes()
    # Change a page the archive does not replace.
    size = flight_delta.PAGE
    offset = next(i for i in range(0, len(data), size) if data[i : i + size] == new[i : i + size])
    data[offset] ^= 1
    (other / "boot.ext4").write_bytes(data)
    with pytest.raises(ValueError, match="does not match"):
        flight_delta.apply(path, other)


@pytest.mark.parametrize("link", ["symlink", "hardlink"])
def test_never_write_through_a_link(folders, tmp_path, link):
    opening, played = folders
    path = tmp_path / "pages"
    flight_delta.write(played, opening, path, **LIMITS)
    copy = worker(opening, tmp_path)
    (copy / "ram.raw").unlink()
    before = (opening / "ram.raw").read_bytes()
    if link == "symlink":
        (copy / "ram.raw").symlink_to(opening / "ram.raw")
    else:
        os.link(opening / "ram.raw", copy / "ram.raw")
    with pytest.raises((OSError, ValueError)):
        flight_delta.apply(path, copy)
    assert (opening / "ram.raw").read_bytes() == before


def test_stop_at_the_limit_or_without_free_space(folders, tmp_path, monkeypatch):
    opening, played = folders
    with pytest.raises(StorageFull):
        flight_delta.write(played, opening, tmp_path / "small", maximum=4096, reserve=0)
    assert (tmp_path / "small").stat().st_size <= 4096
    monkeypatch.setattr(flight_delta.shutil, "disk_usage", lambda path: SimpleNamespace(free=5000))
    with pytest.raises(StorageFull):
        flight_delta.write(played, opening, tmp_path / "none", maximum=4096, reserve=1000)
    assert not (tmp_path / "none").exists()


async def test_a_page_archive_hits_the_limit_and_keeps_the_source(folders, tmp_path, monkeypatch):
    opening, played = folders
    engine = AsyncMock()
    engine.home = tmp_path
    engine.record.return_value = {"phase": "paused"}
    engine.renderer.return_value = b'{"checkpointable":true,"journal_bytes":112}'
    engine.capture.return_value = ("point", {})
    (tmp_path / "points").mkdir()
    played.rename(tmp_path / "points/point")
    source = SimpleNamespace(
        vm="test", engine=engine, save_build="b" * 64, resume=AsyncMock(), close=AsyncMock()
    )
    opening.chmod(0o700)
    monkeypatch.setattr(trial.flight_cache, "ROOT", opening)
    monkeypatch.setattr(trial.flight_cache, "validate", Mock())
    monkeypatch.setattr(trial.flight_cache, "inspect", lambda: "opening")
    monkeypatch.setattr(flight_delta.shutil, "disk_usage", lambda path: SimpleNamespace(free=1 << 40))
    monkeypatch.setattr(trial, "verify", verified := AsyncMock())
    report = {}
    assert await trial.handoff(source, tmp_path / "test.pages", "proof", report, "limit", True) is None
    assert report["source_regained_control"] and report["write_limit_bytes"] == 4096
    engine.write_archive.assert_not_called()
    engine.discard.assert_awaited_once_with("point")
    source.resume.assert_awaited_once()
    verified.assert_awaited_once_with(source, "proof")
    source.close.assert_not_called()


async def test_a_replaced_opening_refuses_the_restore(tmp_path, monkeypatch):
    monkeypatch.setattr(trial.flight_cache, "ROOT", tmp_path)
    tmp_path.chmod(0o700)
    monkeypatch.setattr(trial.flight_cache, "inspect", lambda: "another opening")
    pages = trial.Pages("digest", "opening", "point")
    with pytest.raises(ValueError, match="opening changed"):
        trial.Rebuilt(tmp_path / "archive", pages).stage(tmp_path / "home")
    assert not (tmp_path / "home").exists()
