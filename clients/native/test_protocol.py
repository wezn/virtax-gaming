"""Offline packet fixtures including the two wire layouts and a fast handoff."""

import struct

import pytest

from .protocol import MAX_PACKET, Cursor, Flight, Mode, Picture, ProtocolError, Sound, Stream

MODE = Mode("av1", 1080, 120, "balanced")
KEY = bytes.fromhex("01 01000000 12 00")
DELTA = bytes.fromhex("01 35000000 12 00")
FLIGHT = bytes.fromhex("08 01000000 29000000 01000000 2a000000 01 32 50 01 12 00")


def test_metadata_and_receipts_do_not_outlive_the_encoder():
    stream = Stream(MODE)
    assert stream.parse(b"\x0c", 0) is None
    assert stream.parse(b"\x06", 1) is None
    assert stream.parse(b"\x0d\x32\x00\x04", 2) is None
    assert stream.parse(b"\x0e\x01", 3) == Cursor(True)
    picture = stream.parse(KEY, 1_234_600)
    assert picture == Picture(KEY, 5, 1, None, 1235)
    assert picture.ack() == ["ack", 1, 1235]
    assert stream.parse(DELTA, 2_000_000).ack() == ["ack", 53]
    stream.parse(b"\x0c", 2_100_000)
    assert stream.parse(b"\x07\x3chigh", 2_200_000) == Mode("av1", 1080, 60, "high")
    assert stream.parse(KEY, 2_300_000).ack() == ["ack", 1]
    assert stream.parse(b"\x0a\x68\x01\x01", 0) == Mode("av1", 360, 30, "economy")
    assert stream.parse(b"\x0a\xd0\x02\x08\x78", 0) == Mode("av1", 720, 120, "economy")
    assert stream.parse(b"\x0b\x78balanced", 0) == MODE
    assert stream.parse(b"\x05\xd0\x02", 0) == Mode("h264", 720, 30, "balanced")
    assert stream.parse(b"\x05", 0) == Mode("h264", 1080, 30, "balanced")


def test_flight_header_and_audio():
    stream = Stream(MODE, flight=True)
    assert stream.parse(FLIGHT, 0) == Picture(FLIGHT, 21, 1, Flight(41, 1, 42, 1, 50, 80, 1), None)
    pcm = b"\x02\x00" + bytes(1920)
    with pytest.raises(ProtocolError):
        stream.parse(pcm, 1)
    normal = Stream(MODE)
    assert normal.parse(pcm, 0) == Sound(bytes(1920), False)
    assert normal.parse(b"\x09Opus", 0) == Sound(b"Opus", True)


@pytest.mark.parametrize(
    "packet",
    [
        b"",
        None,
        "token",
        b"\xff",
        FLIGHT,
        KEY[:-2],
        DELTA,
        b"\x01" + bytes(5),
        b"\x02\x00" + bytes(1918),
        b"\x02\x01" + bytes(1920),
        b"\x02\x00" + bytes(1921),
        b"\x09",
        b"\x09" + bytes(1277),
        b"\x0e",
        b"\x0e\x02",
        b"\x06\x00",
        b"\x0c\x00",
        b"\x05\x00",
        b"\x05\x00\x00",
        b"\x05\xa0\x05",
        b"\x07\x3cunknown",
        b"\x0b\x3c\xff",
        b"\x07\x3c",
        b"\x07\x01economy",
        b"\x0a",
        b"\x0a\x68\x01\x00",
        b"\x0a\x68\x01\x03\x00",
        b"\x0a\x68\x01\x03\x1e\x00",
        b"\x0a\x38\x04\x06",
        b"\x0d",
        b"\x0d\x00\x00",
        b"\x0d\x00\x00\x00\x00",
    ],
)
def test_invalid_or_wrong_channel(packet):
    with pytest.raises(ProtocolError):
        Stream(MODE).parse(packet, 0)


def test_truncated_and_oversized_video():
    for flight, fixture, header in ((False, KEY, 5), (True, FLIGHT, 21)):
        for length in range(header + 1):
            with pytest.raises(ProtocolError):
                Stream(MODE, flight=flight).parse(fixture[:length], 1)
    with pytest.raises(ProtocolError):
        Stream(MODE).parse(KEY + bytes(MAX_PACKET), 1)
    stream = Stream(MODE)
    stream.parse(KEY, 1)
    stream.parse(DELTA, 2)
    for sequence in (0, 1, 52, 53):
        with pytest.raises(ProtocolError):
            stream.parse(struct.pack("<BI", 1, sequence) + b"\x12", 3)
