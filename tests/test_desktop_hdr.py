"""The PQ lab generates the 10-bit values itself and never reuses SDR pixels."""

import struct
from unittest.mock import Mock

import pytest

from tools.launcher.desktop_probe import hdr


def test_reference_luminance_and_adjacent_codes_survive_p010_packing():
    assert hdr.pq(10000) == 940
    codes = [64, 77, 119, 195, 327, 509, 573, 636, 674, 723]
    assert list(map(hdr.pq, hdr.NITS)) == codes
    data = hdr.patches()
    w, h = hdr.SIZE
    assert len(data) == w * h * 3
    for row, expected in ((0, codes), (3 * h // 4, hdr.STEPS)):
        for i, code in enumerate(expected):
            pos = row * w + (2 * i + 1) * w // 20
            assert struct.unpack_from("<H", data, 2 * pos)[0] == code << 6
    assert data[2 * w * h : 2 * w * h + 4 * w * h // 5] == b"\0\x80" * (2 * w * h // 5)
    assert hdr.yuv((203, 203, 203)) == (573, 512, 512)
    for i, rgb in enumerate(hdr.COLORS):
        y, u, v = hdr.yuv(rgb)
        x = (2 * i + 1) * w // 20
        assert struct.unpack_from("<H", data, 2 * ((h - 1) * w + x))[0] == y << 6
        offset = 2 * (w * h + w * (h // 2 - 1) + x)
        assert struct.unpack_from("<HH", data, offset) == (u << 6, v << 6)
    # Check the chroma directions separately from the packing loop.
    assert hdr.yuv((203, 0, 0))[1] < 512 < hdr.yuv((203, 0, 0))[2]
    assert hdr.yuv((0, 0, 203))[2] < 512 < hdr.yuv((0, 0, 203))[1]


def test_experimental_tags_are_bound_to_the_synthetic_input_and_output(monkeypatch):
    run = Mock()
    monkeypatch.setattr(hdr.subprocess, "run", run)
    for metadata in (True, False):
        hdr.encode("ffmpeg", metadata)
        cmd = run.call_args.args[0]
        ix = cmd.index("-i")
        assert cmd[:ix].count("p010le") == cmd[ix:].count("p010le") == 1
        assert "-highbitdepth" not in cmd and "av1_nvenc" in cmd
        assert ("-mastering_display" in cmd[:ix]) == ("-content_light" in cmd[:ix]) == metadata
        for flag in ("bt2020", "smpte2084", "bt2020nc", "tv"):
            assert cmd[:ix].count(flag) == cmd[ix:].count(flag) == 1


def test_never_submit_truncated_or_multiple_pictures():
    with pytest.raises(ValueError, match="AV1"):
        hdr.inspect(b"short")
    head = struct.pack("<4sHH4sHHIIII", b"DKIF", 0, 32, b"AV01", 2560, 1440, 60, 1, 1, 0)
    for length in (0, 1, 5):
        with pytest.raises(ValueError, match="one complete"):
            hdr.inspect(head + struct.pack("<IQ", length, 0) + b"ab")


def test_positive_control_has_exactly_two_metadata_obus_before_the_frame():
    header = struct.pack("<4sHH4sHHIIII", b"DKIF", 0, 32, b"AV01", 2560, 1440, 60, 1, 1, 0)
    seq = b"\x12\0\x0a\x01s"
    frame = b"\x1a\x01f"
    clip = header + struct.pack("<IQ", len(seq + frame), 0) + seq + frame
    tagged = hdr.metadata_control(clip)
    assert tagged[44:].startswith(seq) and tagged.endswith(frame)
    assert struct.unpack_from("<I", tagged, 32)[0] == len(tagged) - 44
    payload = tagged[44 + len(seq) : -len(frame)]
    assert payload[:8] == b"\x2a\x06\x01" + struct.pack(">HH", 1000, 168) + b"\x80"
    assert payload[8:11] == b"\x2a\x1a\x02" and payload[-1:] == b"\x80"
    assert struct.unpack(">8H2I", payload[11:-1]) == (
        46399,
        19137,
        11141,
        52232,
        8585,
        3015,
        20493,
        21561,
        256000,
        82,
    )
    for data in (
        clip[:47],
        clip[:-3],
        clip + b"extra",
        clip[:6] + b"\x30" + clip[7:],
        clip[:12] + b"\xff" + clip[13:],
        tagged,
        clip[:47] + b"\x80" + clip[48:],
    ):
        with pytest.raises(ValueError):
            hdr.metadata_control(data)
