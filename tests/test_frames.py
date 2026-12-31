"""The benchmark must attribute slow frames and keep pictures comparable."""

import pytest

from tools.launcher import compat, frames


def record(interval, work=2.0, present=0.1, materials=0, loads=0):
    row = (round(interval * 1000), round(work * 1000), round(present * 1000), materials, loads)
    return frames.RECORD.pack(*row)


def test_slow_frames_are_attributed_to_what_happened_in_them():
    rows = [record(150)] + [record(8.33)] * 200
    rows += [record(20, materials=1), record(30, loads=2), record(16, materials=1, loads=1), record(14)]
    # A frame that read the picture back has no interval and never counts.
    rows += [record(0)]
    found = frames.summary(frames.parse(b"".join(rows)))
    assert found["frames"] == 204 and found["median_ms"] == 8.33 and found["max_ms"] == 30
    assert found["slow_frames"] == {
        "new material": [20],
        "texture load": [30],
        "both": [16],
        "neither": [14],
    }
    assert found["over_25_ms"] == 1


def test_picture_difference_reports_mean_and_worst_channel():
    assert frames.difference(b"\x10\x20", b"\x10\x20") == (0, 0)
    assert frames.difference(b"\x10\x20\x30\x40", b"\x10\x24\x30\x40") == (1, 4)


def test_staged_tour_is_repeatable_and_selects_only_its_assets(tmp_path, monkeypatch):
    monkeypatch.setattr(compat, "FIXTURES", tmp_path)
    (tmp_path / "tour-x64.exe").write_bytes(b"MZ")
    monkeypatch.setattr(frames, "TEXTURES", 2)
    copies = []
    for name in "ab":
        folder = tmp_path / name
        folder.mkdir()
        program = frames.stage("tour-x64", folder)
        assert [entry[1] for entry in program.entries()] == ["Tour.exe", "Assets/tour.dat"]
        copies.append((folder / "Assets/tour.dat").read_bytes())
    assert copies[0] == copies[1] and len(copies[0]) == 2 * frames.TEXTURE
    with pytest.raises(SystemExit):
        frames.stage("absent", tmp_path)
