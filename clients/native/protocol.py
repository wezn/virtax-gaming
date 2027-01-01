"""The VM subset of the launcher WebSocket, one binary message at a time."""

import struct
from dataclasses import dataclass

MAX_PACKET = 16 << 20
HUD = struct.Struct("<IIIBBBB")
HEIGHTS = (360, 540, 720, 900, 1080, 1440, 2160)
RATES = (30, 60, 90, 120)
TIERS = ("economy", "balanced", "high", "ultra")
CODECS = ("av1-10", "av1", "h264-52", "h264")


class ProtocolError(ValueError):
    """Safe to report. Never include peer data in exceptions."""


@dataclass(frozen=True, slots=True)
class Mode:
    codec: str
    height: int
    fps: int
    quality: str

    def __post_init__(self):
        if self.codec not in CODECS or self.quality not in TIERS:
            raise ProtocolError("Unsupported video format")
        if self.height not in HEIGHTS or self.fps not in RATES:
            raise ProtocolError("Unsupported video size or rate")

    @property
    def width(self):
        return self.height * 16 // 9


@dataclass(frozen=True, slots=True)
class Flight:
    ack: int
    hits: int
    milliseconds: int
    gates: int
    speed: int
    controls: int
    flash: int


@dataclass(frozen=True, slots=True)
class Picture:
    data: bytes
    offset: int
    sequence: int
    flight: Flight | None
    delivery_us: int | None

    def ack(self):
        result = ["ack", self.sequence]
        if self.delivery_us is not None:
            result.append(self.delivery_us)
        return result


@dataclass(frozen=True, slots=True)
class Sound:
    data: bytes
    opus: bool


@dataclass(frozen=True, slots=True)
class Cursor:
    hidden: bool


class Stream:
    """Sequence numbers belong to one encoder. Reset only on a mode message."""

    def __init__(self, target, *, flight=False):
        self.target = self.mode = target
        self.flight = flight
        self.last = 0
        self.marker = None

    def parse(self, data, now_ns):
        if not isinstance(data, bytes) or not 0 < len(data) <= MAX_PACKET:
            raise ProtocolError("Invalid binary message")
        kind = data[0]
        if kind == (8 if self.flight else 1):
            offset = 5 + (HUD.size if self.flight else 0)
            if len(data) <= offset:
                raise ProtocolError("Missing video payload")
            sequence = struct.unpack_from("<I", data, 1)[0]
            # A fast handoff may skip the old encoder's outstanding IDs
            # immediately after the keyframe. They are not lost pictures.
            if (not self.last and sequence != 1) or sequence <= self.last:
                raise ProtocolError("Expected a keyframe or increasing sequence")
            hud = Flight(*HUD.unpack_from(data, 5)) if self.flight else None
            micros = None if self.marker is None else max(0, (now_ns - self.marker + 500) // 1000)
            self.last, self.marker = sequence, None
            return Picture(data, offset, sequence, hud, micros)
        if kind in (5, 7, 10, 11):
            self.mode = self._new_mode(data)
            self.last, self.marker = 0, None
            return self.mode
        if data == b"\x0c":
            self.marker = now_ns
            return None
        if data == b"\x06" or (kind == 13 and len(data) == 4):
            return None  # pong, guest usage
        if kind == 14 and len(data) == 2 and data[1] in (0, 1):
            return Cursor(bool(data[1]))
        if not self.flight:
            if data.startswith(b"\x02\x00") and len(data) == 1922:
                return Sound(data[2:], False)
            if kind == 9 and 1 < len(data) <= 1277:
                return Sound(data[1:], True)
        raise ProtocolError("Malformed or unexpected VM message")

    def _new_mode(self, data):
        target = self.target
        if data[0] in (7, 11) and 2 < len(data) <= 10 and data[2:].isascii():
            return Mode(target.codec, target.height, data[1], data[2:].decode("ascii"))
        if data[0] == 5 and len(data) in (1, 3):
            height = target.height if len(data) == 1 else int.from_bytes(data[1:], "little")
            if height <= target.height:
                return Mode("h264", height, 30, self.mode.quality)
        if data[0] == 10 and len(data) in (4, 5):
            height = int.from_bytes(data[1:3], "little")
            if height < target.height and data[3]:
                return Mode(target.codec, height, data[4] if len(data) == 5 else 30, "economy")
        raise ProtocolError("Invalid video change")
