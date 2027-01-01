"""FFmpeg counters for one disposable VM. This module never receives guest pixels."""

import os
import struct
import tempfile
import time
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from threading import Thread

from .timing import Invalid, finite

ENCODERS = {"av1_nvenc", "h264_nvenc", "libx264", "libaom-av1"}
CREDITS = "VIRTAX_FIELD_CREDITS"
MAX_FRAMES = 120 * 800
# FFmpeg counts an AV1 packet before the IVF muxer drops its temporal delimiter
# and rewrites OBU sizes. NVENC packets of 46 to 467,876 bytes lost 1 to 3.
OVERHEAD = {"av1_nvenc": 8, "libaom-av1": 8}


def now():
    return time.monotonic_ns() / 1e6


class Counters:
    """Stamp FFmpeg's own per-picture boundaries as its pipe becomes readable.

    Index the encoder output from zero, including discarded primers. The
    actual packet parser must confirm each index and payload size. Never
    infer a relationship between FFmpeg PTS and the network sequence.
    """

    def __init__(self, encoder):
        if encoder not in ENCODERS:
            raise Invalid("unrecognized encoder")
        self.encoder = encoder
        self.parsed = 0
        self.before = {}
        self.after = {}
        self.damaged = False

    def line(self, raw, stamp):
        try:
            # One raw input per output, no frame reordering or B frames.
            tag, number, pts, size = raw.split(b"_")
            index = int(number)
            if not 0 <= index < MAX_FRAMES or int(pts) != index:
                raise ValueError
            if tag == b"A" and size == b"0" and index == len(self.before):
                self.before[index] = stamp
            elif tag == b"B" and index == len(self.after) and index in self.before:
                self.after[index] = stamp, int(size)
            else:
                raise ValueError
        except ValueError:
            # Keep draining so a diagnostic failure cannot stall the encoder.
            self.damaged = True

    def drain(self, fd):
        previous = b""
        while True:
            buf = os.read(fd, 8192)
            stamp = now()
            if not buf:
                return
            *lines, previous = (previous + buf).split(b"\n")
            for raw in lines:
                if raw == b".":
                    return
                self.line(raw, stamp)
            if len(previous) > 256:
                self.damaged = True
                previous = b""

    @contextmanager
    def observe(self, directory):
        # Keep a reader on this private FIFO before FFmpeg opens either
        # writer. A dedicated reader avoids scheduling behind the VM loop.
        with tempfile.TemporaryDirectory(dir=directory) as tmp:
            fifo = str(Path(tmp) / "stats")
            os.mkfifo(fifo, 0o600)
            fd = os.open(fifo, os.O_RDWR | os.O_CLOEXEC)
            reader = Thread(target=self.drain, args=(fd,), daemon=True)
            reader.start()
            try:
                yield [
                    "-stats_enc_pre",
                    fifo,
                    "-stats_enc_pre_fmt",
                    "A_{n}_{pts}_0",
                    "-stats_enc_post",
                    fifo,
                    "-stats_enc_post_fmt",
                    "B_{n}_{pts}_{size}",
                ]
            finally:
                try:
                    os.write(fd, b".\n")
                    reader.join(timeout=1)
                    self.damaged |= reader.is_alive()
                finally:
                    os.close(fd)

    def check(self, ordinal, size):
        """One wrong size means the indexes may be shifted. Then trust none of them."""
        if ordinal in self.after:
            extra = self.after[ordinal][1] - size
            self.damaged |= not 0 <= extra <= OVERHEAD.get(self.encoder, 0)

    def stages(self, ordinal, parsed):
        if self.damaged or ordinal not in self.after:
            return None
        before = self.before[ordinal]
        after, _ = self.after[ordinal]
        # Coalesced observations cannot measure the encoder independently.
        if not before < after or before > parsed:
            return None
        # A completion notice can reach the observer after the packet
        # parser. In that case only the combined interval is available.
        return before, after if after <= parsed else None


class Trace:
    def __init__(self, directory, game):
        self.directory = directory
        self.flight = game == "slipstream"
        self.readers = {}
        self.latest = self.capture = None
        self.rows = []
        self.generation = 0

    def process(self, original):
        @asynccontextmanager
        async def observed(*args, **kwargs):
            if args[0] != "ffmpeg" or "rawvideo" not in args or args[-1] != "pipe:1":
                async with original(*args, **kwargs) as proc:
                    yield proc
                return
            counters = Counters(args[args.index("-c:v") + 1])
            with counters.observe(self.directory) as flags:
                async with original(*args[:-1], *flags, args[-1], **kwargs) as proc:
                    self.readers[proc.stdout] = counters
                    try:
                        yield proc
                    finally:
                        self.readers.pop(proc.stdout, None)

        return observed

    def parser(self, original):
        async def observed(reader):
            async for packet in original(reader):
                counters = self.readers[reader]
                self.latest = counters, counters.parsed, len(packet), now(), self.capture
                counters.parsed += 1
                self.capture = None
                yield packet

        return observed

    def hud(self, original):
        async def observed(state, serial):
            hud = await original(state, serial)
            if hud is not None:
                self.capture = (serial, now())
            return hud

        return observed

    def submit(self, original):
        async def observed(window, sequence, size, fps):
            if sequence == 1:
                self.generation += 1
            if self.latest is not None:
                counters, ordinal, length, parsed, capture = self.latest
                self.latest = None
                if size == length + (struct.calcsize("<IIIBBBB") if self.flight else 0):
                    self.rows.append(
                        (self.generation, sequence, counters, ordinal, length, parsed, capture)
                    )
            return await original(window, sequence, size, fps)

        return observed

    def snapshot(self):
        for _, _, counters, ordinal, length, _, _ in self.rows:
            counters.check(ordinal, length)
        result = []
        for generation, seq, counters, ordinal, length, parsed, capture in self.rows:
            result.append(
                [
                    generation,
                    seq,
                    counters.encoder,
                    ordinal,
                    length,
                    parsed,
                    capture,
                    counters.stages(ordinal, parsed),
                ]
            )
        return result


def attach(frames, rows):
    """Cross-check each packet ID, byte count and clock before attribution."""
    samples = {}
    for generation, seq, encoder, ordinal, length, parsed, capture, stamps in rows:
        key = generation, seq
        if key in samples or encoder not in ENCODERS or type(ordinal) is not int or ordinal < 0:
            raise Invalid("ambiguous encoder frame")
        samples[key] = encoder, ordinal, length, parsed, capture, stamps
    encoders = set()
    covered = split = held = 0
    last = None
    for frame in frames:
        key = frame["generation"], frame["id"]
        if key not in samples:
            raise Invalid("no encoder record")
        encoder, ordinal, length, parsed, capture, stamps = samples[key]
        encoders.add(encoder)
        finite(length, parsed, frame["sent"])
        if frame["bytes"] != length or parsed > frame["sent"]:
            raise Invalid("encoder packet mismatch")
        if last is not None and frame["generation"] == last[0] and ordinal != last[1] + 1:
            raise Invalid("encoder sequence gap")
        last = frame["generation"], ordinal
        frame.update(parsed=parsed, ordinal=ordinal)
        # Includes any wait for the viewer's receipts before the next credit.
        held += frame["sent"] - parsed > 2
        if capture is not None:
            serial, captured = capture
            finite(captured)
            if type(serial) is not int or serial < 0 or captured > parsed:
                raise Invalid("invalid guest scanout")
            frame.update(serial=serial, captured=captured)
        if stamps is not None:
            ready, encoded = stamps
            finite(ready)
            if ready > parsed or (capture is not None and captured > ready):
                raise Invalid("invalid encoder order")
            frame.update(ready=ready)
            if encoded is not None:
                finite(encoded)
                if not ready < encoded <= parsed:
                    raise Invalid("invalid packet timestamp")
                frame.update(encoded=encoded)
                split += 1
            covered += 1
    if len(encoders) != 1:
        raise Invalid("ambiguous encoder")
    return {
        "encoder": encoders.pop(),
        "measured": covered,
        "split": split,
        "packets": len(frames),
        "held": held,
    }
