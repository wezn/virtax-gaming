"""A quality comparison must be paired by render serial, including repeats."""

import struct
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image, ImageDraw

from tools.launcher.desktop_probe import compare, host, measure


def strip(number, down=False):
    bits = number | (int(down) << 16) | (1 << 17)
    return b"".join(bytes([255 * ((bits >> i) & 1)]) * 24 for i in range(18)) * 2


def test_strip_recovers_keys_and_repeated_serials():
    data = strip(3) + strip(3) + strip(4102, True)
    assert compare.markers_from_strip(data, 3) == [(3, False), (3, False), (4102, True)]


@pytest.mark.parametrize("data", [strip(2)[:-1], bytes(864), bytes([128]) * 864, strip(4) + strip(3)])
def test_reject_unknown_or_out_of_order_serials(data):
    with pytest.raises(ValueError):
        compare.markers_from_strip(data, 1 if len(data) <= 864 else 2)


def test_match_requires_one_native_stream_and_same_key_state(monkeypatch):
    info = {"codec_name": "av1", "pix_fmt": "yuv420p10le"}
    args = SimpleNamespace(height=1440, codec="av1-10", fps=60, mbps=32, frames=2)
    report = {
        "requested": {"height": 1440},
        "target_mbps": 32,
        "streams": [{"codec": args.codec, "fps": args.fps}],
        "renders": {"12": 11, "13": 12},
        "bitstream": info,
        "bitstreams": [info],
        "frames": [[4, 2, 3, 600, 1440, 13, True, 0.5]],
        "modes": [],
    }
    monkeypatch.setattr(compare.subprocess, "check_output", Mock(return_value=strip(12) + strip(13, True)))
    assert compare.match("clip", report, args, info) == [(12, False), (13, True)]
    for change in (
        {"renders": {"13": 12}},
        {"modes": [{"kind": 10}]},
        {"streams": report["streams"] * 2},
        {"bitstreams": [info, info]},
        {"target_mbps": 20},
        {"requested": {"height": 1080}},
        {"frames": [[4, 2, 3, 600, 1440, 13, False, 0.5]]},
    ):
        with pytest.raises(ValueError):
            compare.match("clip", report | change, args, info)


def test_clip_is_private_bounded_and_preserves_packets(tmp_path):
    path = tmp_path / "sample.ivf"
    measure.save_clip(path, [b"a", b"bc"], (2560, 1440), 60)
    assert path.stat().st_mode & 0o077 == 0
    data = path.read_bytes()
    assert struct.unpack("<4sHH4sHHIIII", data[:32]) == (b"DKIF", 0, 32, b"AV01", 2560, 1440, 60, 1, 2, 0)
    assert data[32:] == struct.pack("<IQ", 1, 0) + b"a" + struct.pack("<IQ", 2, 1) + b"bc"
    with pytest.raises(FileExistsError):
        measure.save_clip(path, [b"d"], (1920, 1080), 30)
    for bad in ([], [b"a"] * 241):
        with pytest.raises(ValueError):
            measure.save_clip(tmp_path / "invalid", bad, (1920, 1080), 30)


def test_scene_fingerprint_includes_shader_and_rasterized_hud(tmp_path):
    hud = tmp_path / "hud.rgba"
    shader = tmp_path / "scene.frag"
    hud.write_bytes(b"tiny")
    shader.write_bytes(b"motion")
    initial = host.scene_id(tmp_path)
    hud.write_bytes(b"large")
    changed = host.scene_id(tmp_path)
    shader.write_bytes(b"still")
    assert len({initial, changed, host.scene_id(tmp_path)}) == 3


def test_one_pixel_contrast_is_not_whole_frame_quality():
    src = Image.new("RGB", (1920, 1080))
    draw = ImageDraw.Draw(src)
    for x in range(496, 536, 2):
        draw.line((x, 58, x, 163), fill="white")
    expected = {"text_rmse": 0, "ramp_rmse": 0, "terrain_rmse": 0, "particles_rmse": 0, "shadows_rmse": 0}
    assert compare.detail(src, src) == {**expected, "line_contrast_pct": 100}
    black = Image.new("RGB", src.size)
    assert compare.detail(src, black) == {**expected, "line_contrast_pct": 0}
    for name, level in (("terrain", 5), ("particles", 30), ("shadows", 1)):
        box = next(box for key, _, box in compare.regions(src.size) if key == name)
        black.paste((level, level, level), box)
        expected[name + "_rmse"] = level
        assert compare.detail(src, black) == {**expected, "line_contrast_pct": 0}


def test_storm_uses_the_existing_flight_variant_in_the_fingerprint(tmp_path, monkeypatch):
    monkeypatch.setattr(host.subprocess, "run", Mock())
    host.build(tmp_path)
    normal = host.scene_id(tmp_path)
    host.build(tmp_path, tempest=True)
    assert host.scene_id(tmp_path) != normal
    assert (tmp_path / "scene.frag").read_text().splitlines()[1] == "#define TEMPEST"


def test_scores_name_the_worst_picture_and_lowest_psnr_after_startup(tmp_path, monkeypatch):
    import json

    monkeypatch.setattr(compare.subprocess, "run", Mock())
    values = [
        {"neg": rank, "psnr_y": level, "psnr_cb": 40, "psnr_cr": 41, "float_ssim": 0.98}
        for rank, level in ((72, 31), (98, 42), (100, 39))
    ]
    (tmp_path / "frames.json").write_text(json.dumps({"frames": [{"metrics": item} for item in values]}))
    args = SimpleNamespace(scorer="ffmpeg", fps=60, frames=3, upscale=False)
    scores, summary = compare.score(tmp_path, args, (2560, 1440))
    assert scores == values and summary["neg"] == 90
    assert summary["worst_frame"] == 0 and summary["motion_frame"] == 2
    assert summary["p1"] == summary["worst"] == 72
    args.frames = 4
    with pytest.raises(ValueError, match="every frame"):
        compare.score(tmp_path, args, (2560, 1440))
