"""The compatibility harness must not mistake a running process for a playable game."""

import array
import struct
import zlib

import pytest

from tools.launcher import compat


def nv12(cells):
    """Paint the top row of blocks the way libyuv's ARGBToNV12 does."""
    frame = bytearray(
        b"\x10" * (compat.WIDTH * compat.HEIGHT) + b"\x80" * (compat.WIDTH * compat.HEIGHT // 2)
    )
    for i, (r, g, b) in enumerate(cells):
        y = round(16 + (65.738 * r + 129.057 * g + 25.064 * b) / 256)
        u = round(128 + (-37.945 * r - 74.494 * g + 112.439 * b) / 256)
        v = round(128 + (112.439 * r - 94.154 * g - 18.285 * b) / 256)
        x = i * compat.BLOCK
        for row in range(compat.BLOCK):
            start = row * compat.WIDTH + x
            frame[start : start + compat.BLOCK] = bytes([y]) * compat.BLOCK
        for row in range(compat.BLOCK // 2):
            start = compat.WIDTH * compat.HEIGHT + row * compat.WIDTH + x
            frame[start : start + compat.BLOCK] = bytes([u, v]) * (compat.BLOCK // 2)
    return bytes(frame)


BLACK, WHITE = (0, 0, 0), (255, 255, 255)


def test_picture_state_is_read_from_pixels():
    state = [WHITE, BLACK, WHITE, BLACK]
    counter = [WHITE if 0b10100110 >> i & 1 else BLACK for i in range(8)]
    cells = compat.blocks(nv12([*state, *counter, *compat.COLORS]))
    assert compat.colors_match(cells)
    assert compat.lamps(cells) == (True, False, True, False)
    assert compat.serial(cells) == 0b10100110


@pytest.mark.parametrize("wrong", [4, 8, 9])
def test_one_wrong_color_or_shader_patch_fails_the_picture(wrong):
    colors = list(compat.COLORS)
    colors[wrong] = BLACK if wrong != 4 else (0, 225, 0)
    assert not compat.colors_match(compat.blocks(nv12([BLACK] * 12 + colors)))
    assert not compat.colors_match(compat.blocks(bytes(compat.FRAME)))


@pytest.mark.parametrize(
    ("logs", "reason"),
    [
        (
            "STAGE audio\r\nFAIL device: Direct3DCreate9 (0x00000000)\r\n",
            "device: Direct3DCreate9 (0x00000000)",
        ),
        (
            "wine: Call from 00006FFF to unimplemented function dxgi.dll.DXGID3D10CreateDevice, aborting",
            "Wine does not implement dxgi.dll.DXGID3D10CreateDevice",
        ),
        (
            'err:module:import_dll Library D3DX9_43.dll (which is needed by L"Z:\\\\Game.exe") not found',
            "Missing Windows library D3DX9_43.dll",
        ),
        ("STAGE process x\nSTAGE window\n", "timed out (last game stage window)"),
        ("", "timed out"),
    ],
)
def test_diagnosis_names_the_actionable_cause(logs, reason):
    assert compat.diagnose(logs, "trace\ntimed out") == reason


def test_failed_frame_becomes_a_small_picture():
    data = compat.png(nv12([WHITE, (255, 0, 0)]))
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    size = struct.unpack(">II", data[16:24])
    assert size == (480, 270)
    start = data.index(b"IDAT")
    rows = zlib.decompress(data[start + 4 : start + 4 + struct.unpack(">I", data[start - 4 : start])[0]])
    assert len(rows) == 270 * (1 + 480 * 3)
    assert rows[1:4] == b"\xff\xff\xff" and rows[1 + 9 * 3] > 250 and rows[2 + 9 * 3] < 5


def test_only_a_complete_run_or_the_expected_stop_is_ok():
    game = compat.CASES["d3d11-x64"]
    assert not compat.Result(game, passed=["import", "boot", "window"], failed="picture").ok
    assert not compat.Result(game, passed=["import", "boot", "window"]).ok
    assert compat.Result(game, passed=list(compat.STAGES)).ok
    absent = compat.CASES["missing-assets"]
    assert compat.Result(absent, failed="window", detail="assets: Assets\\course.dat is missing").ok
    assert not compat.Result(absent, failed="window", detail="Missing Windows library X.dll").ok
    assert not compat.Result(absent, passed=list(compat.STAGES)).ok


def test_negative_controls_change_only_a_private_copy(tmp_path):
    fixtures = tmp_path / "fixtures"
    fixtures.mkdir()
    source = b"MZ..PE\0\0\x64\x86..DSOUND.dll.."
    (fixtures / "d3d11-x64.exe").write_bytes(source)
    for name, expected in (
        ("missing-library", source.replace(b"DSOUND", b"ABSENT")),
        ("wrong-machine", source.replace(b"\x64\x86", b"\x64\xaa")),
        ("missing-assets", source),
    ):
        folder = tmp_path / name
        folder.mkdir()
        program = compat.stage_files(compat.CASES[name], folder, fixtures)
        assert program.executable.read_bytes() == expected
        assert program.include == compat.CASES[name].include
    assert (fixtures / "d3d11-x64.exe").read_bytes() == source


def test_course_data_matches_the_fixture_header():
    total = 0
    for value in compat.COURSE:
        total = (total * 31 + value) % 2**32
    header = compat.venus.ROOT / "tools/windows/fixtures/course.h"
    assert f"#define EXPECTED_COURSE {total}u" in header.read_text()


def test_frame_summary_reports_the_slow_tail():
    summary = compat.frame_summary([8.0] * 198 + [40.0, 60.0])
    assert summary["median_ms"] == 8 and summary["p99_ms"] == 40 and summary["max_ms"] == 60
    assert summary["low_1_fps"] == 20.0 and summary["over_25_ms"] == 2
    assert compat.frame_summary([]) == {}


async def test_speaker_joins_samples_split_between_reads():
    class Stream:
        def __init__(self, data):
            self.parts = [data[:3], data[3:7], data[7:], b""]

        async def read(self, _):
            return self.parts.pop(0)

    speaker = compat.Speaker(Stream(array.array("h", [1, -2, -9000, 30, 5]).tobytes()))
    await speaker.listen()
    assert speaker.peak == 9000
