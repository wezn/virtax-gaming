"""Serve a Virtax flight VM, the Windows range or an existing private game display."""

import argparse
import asyncio
import ctypes as ct
import fcntl
import os
import re
import secrets
import select
import socket
import stat
import struct
import time
from collections import deque
from itertools import pairwise
from pathlib import Path

from aiohttp import web

from serve.gamecast import application
from serve.virtax import Virtax
from tools import slipstream
from tools.slipstream import process

SCREEN_SIZES = ((1600, 900), (1920, 1080), (2560, 1440), (3840, 2160))

KEYS = {f"Key{k}": k.lower() for k in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"}
KEYS.update({f"Digit{i}": str(i) for i in range(10)})
KEYS.update({f"F{i}": f"F{i}" for i in range(1, 13)})
KEYS.update({f"Arrow{k}": k for k in ("Up", "Down", "Left", "Right")})
KEYS.update(
    Enter="Return",
    AltLeft="Alt_L",
    AltRight="Alt_R",
    Backquote="grave",
    Delete="Delete",
    Insert="Insert",
    Home="Home",
    End="End",
    PageUp="Page_Up",
    PageDown="Page_Down",
    CapsLock="Caps_Lock",
    NumpadEnter="KP_Enter",
    Tab="Tab",
    Backspace="BackSpace",
    Escape="Escape",
    Period="period",
    Minus="minus",
    Equal="equal",
    Slash="slash",
    Comma="comma",
    Semicolon="semicolon",
    Quote="apostrophe",
    Backslash="backslash",
    BracketLeft="bracketleft",
    BracketRight="bracketright",
    ShiftRight="Shift_R",
    ControlRight="Control_R",
    Space="space",
    ShiftLeft="Shift_L",
    ControlLeft="Control_L",
)


class Input:
    """Validate browser input and remember held keys for both Windows transports."""

    size = (1920, 1080)

    def cursor_hidden(self):
        # Transports without a local cursor can still position the menu.
        return False

    def event(self, data):
        match data:
            case ["point", int(x), int(y), *delta] if 0 <= x < self.size[0] and 0 <= y < self.size[1]:
                # Automatic mode supplies both menu coordinates and a small local
                # delta. Choose exactly one, even if the game recenters every frame.
                if delta and (len(delta) != 2 or not all(type(v) is int and abs(v) <= 256 for v in delta)):
                    return
                if delta and self.cursor_hidden():
                    if not any(delta):
                        return
                    self.motion(True, *delta)
                else:
                    self.motion(False, x, y)
            case ["wheel", step] if step in (-1, 1):
                code = 4 if step < 0 else 5
                self.toggle("button", code, True)
                self.toggle("button", code, False)
            case ["move", int(dx), int(dy)] if max(abs(dx), abs(dy)) <= 4096:
                self.motion(True, dx, dy)
            case ["key", str(key), bool(down)] if key in self.keys:
                self.toggle("key", self.keys[key], down)
            case ["button", int(button), bool(down)] if 0 <= button <= 2:
                self.toggle("button", button + 1, down)
            case ["release"]:
                for kind, code in self.held.copy():
                    self.toggle(kind, code, False)
            case _:
                return
        self.flush()

    def toggle(self, kind, code, down):
        item = kind, code
        if (item in self.held) == down:
            return
        self.switch(kind, code, down)
        (self.held.add if down else self.held.remove)(item)


class CursorImage(ct.Structure):
    """XFixesCursorImage through the ARGB pixel pointer."""

    _fields_ = [
        ("x", ct.c_short),
        ("y", ct.c_short),
        ("width", ct.c_ushort),
        ("height", ct.c_ushort),
        ("xhot", ct.c_ushort),
        ("yhot", ct.c_ushort),
        ("serial", ct.c_ulong),
        ("pixels", ct.POINTER(ct.c_ulong)),
    ]


class Controls(Input):
    def __init__(self):
        self.x = ct.CDLL("libX11.so.6")
        self.test = ct.CDLL("libXtst.so.6")
        self.x.XOpenDisplay.restype = ct.c_void_p
        self.display = ct.c_void_p(self.x.XOpenDisplay(None))
        if not self.display:
            raise RuntimeError("Cannot connect to lab display")
        self.x.XDefaultRootWindow.restype = ct.c_ulong
        self.root = ct.c_ulong(self.x.XDefaultRootWindow(self.display))
        try:
            self.fixes = ct.CDLL("libXfixes.so.3")
            self.fixes.XFixesGetCursorImage.restype = ct.POINTER(CursorImage)
        except OSError:
            self.fixes = None
        self.cursor_serial = None
        self.size = self.x.XDisplayWidth(self.display, 0), self.x.XDisplayHeight(self.display, 0)
        self.keys = {
            name: code
            for name, sym in KEYS.items()
            if (code := self.x.XKeysymToKeycode(self.display, self.x.XStringToKeysym(sym.encode())))
        }
        # The extra ISO key beside left Shift shares a keysym with Shift+Comma
        # on US keyboards. Address its distinct evdev position (<LSGT>) directly.
        self.keys["IntlBackslash"] = 94
        self.held = set()

    def cursor_hidden(self):
        # GLFW, SDL and Wine install a transparent cursor during mouse look.
        if not self.fixes or not (image := self.fixes.XFixesGetCursorImage(self.display)):
            return False
        try:
            cursor = image.contents
            if cursor.serial != self.cursor_serial:
                self.cursor_serial = cursor.serial
                self.hidden = not any(
                    cursor.pixels[i] & 0xFF000000 for i in range(cursor.width * cursor.height)
                )
            return self.hidden
        finally:
            self.x.XFree(image)

    def motion(self, relative, x, y):
        if relative:
            self.test.XTestFakeRelativeMotionEvent(self.display, x, y, 0)
        else:
            # Absolute XTest events also deliver the full screen coordinates as
            # XI_RawMotion. A pointer warp moves the menu cursor without raw input.
            self.x.XWarpPointer(self.display, 0, self.root, 0, 0, 0, 0, x, y)

    def flush(self):
        self.x.XFlush(self.display)

    def switch(self, kind, code, down):
        fn = self.test.XTestFakeKeyEvent if kind == "key" else self.test.XTestFakeButtonEvent
        fn(self.display, code, down, 0)

    def close(self):
        self.event(["release"])
        self.x.XCloseDisplay(self.display)


def capture_args(fps, size):
    width, height = size
    # NVENC's BGR0 conversion uses the limited-range BT.601 matrix. Mark
    # desktop primaries and transfer separately so HD clients don't infer 709.
    # Above about 70 fps, FFmpeg takes x11grab's microsecond clock for the frame
    # rate. NVENC then spreads the bitrate over a million frames a second.
    # Stating the rate makes it count pictures instead. Put the real times back,
    # so the encoder drops what piled up while it started, as it does at 60 fps.
    # Bound the number already grabbed when a standby encoder is paused.
    rate = f"-r {fps} -thread_queue_size 1" if fps > 60 else ""
    times = "-vf setpts=(RTCTIME-RTCSTART)/(TB*1000000)" if fps > 60 else ""
    args = f"""ffmpeg -nostdin -loglevel error -f x11grab -draw_mouse 0
        -video_size {width}x{height} -framerate {fps} {rate} -probesize 32 -analyzeduration 0
        -i {os.environ["DISPLAY"]} {times} -colorspace smpte170m -color_range tv
        -color_primaries bt709 -color_trc iec61966-2-1"""
    return args.split()


async def video(ws, fps, pending, size, *, bitrate=None, height=None, deep=False):
    args = av1(fps, "bgr0", size=size, bitrate=bitrate, height=height, deep=deep)
    async with process(*capture_args(fps, size), *args) as proc:
        await send_ivf(ws, fps, pending, proc.stdout)


# Every connection and video change starts a new encoder with a keyframe, and
# the ordered link never loses a reference. A periodic keyframe would only
# take bits from the frames around it and arrive late on a slow link.
ONE_KEYFRAME = str(1 << 30)


def nvenc(fps, pixel_format, size, codec, bitrate):
    if bitrate is None:
        # Retain the command-line and piped game sources' existing timing.
        mode, preset = "passthrough", "p2"
        bitrate, peak, buffer = {1440: (32, 40, 1100), 2160: (52, 64, 1750)}.get(size[1], (18, 22, 600))
    else:
        # X11 can burst duplicate timestamps while NVENC starts. Discard them
        # before encoding so clients don't have to decode a backlog of references.
        # A slower preset keeps more texture in motion. Each step takes up to
        # half a millisecond, so the modes that favor input stop at p4.
        mode, preset = "vfr", "p5" if codec == "av1" and fps <= 60 else "p4"
        peak, buffer = round(bitrate * 1.23), round(bitrate * 2000 / fps)
    return f"""-fps_mode {mode} -pix_fmt {pixel_format} -c:v {codec}_nvenc -preset {preset}
        -tune ull -zerolatency 1 -delay 0 -bf 0 -rc-lookahead 0 -g {ONE_KEYFRAME}
        -b:v {bitrate}M -maxrate {peak}M -bufsize {buffer}k""".split()


def scale(size, height, *, threads=3):
    if height is None or height == size[1]:
        return []
    # Small VM streams lose thin sights and text with nearest-line sampling.
    # Keep the cheaper path for a large desktop's CPU recovery.
    method = "bicubic" if size[1] <= 1080 else "fast_bilinear"
    return ["-filter_threads", str(threads), "-s:v", f"{height * 16 // 9}x{height}", "-sws_flags", method]


def av1(fps, pixel_format, *, size=Input.size, bitrate=None, fast=False, height=None, deep=False):
    args = nvenc(fps, pixel_format, size, "av1", bitrate)
    if deep:
        # The game still draws 8 bits per channel. Predicting with 10 avoids
        # rounding errors that add up to bands in skies and dark scenes.
        args += ["-highbitdepth", "1"]
    if (
        pixel_format == "bgr0"
        and (size[1], fps) in ((1440, 120), (2160, 60))
        and bitrate is not None
        and not height
    ):
        # Both exceed level 5.0's luma rate. Keep high-rate AV1 within
        # the browser's 5.1 High probe even on the most detailed tier.
        args += ["-level", "5.1", "-tier", "1"]
        fast = True
    if fast:
        # At 1080p90/120 a software decoder has 8-11 ms per frame.
        args += ["-tile-rows", "2", "-tile-columns", "4"]
    elif bitrate is not None or size[1] >= 1440:
        # Four independent tiles let software decoders work on each frame in parallel.
        args += ["-tile-rows", "2", "-tile-columns", "2"]
    # Resizing a 1440p desktop 120 times per second can itself fall
    # behind and trigger a second network reduction. Limit the extra
    # filter workers to this fallback. Unscaled frames bypass the filter.
    threads = 6 if pixel_format == "bgr0" and size[1] == 1440 and fps == 120 else 3
    return [*args, *scale(size, height, threads=threads), "-flush_packets", "1", "-f", "ivf", "pipe:1"]


class EncoderUnavailable(ConnectionError):
    """The encoder exited before it could write a stream header."""


async def encoder_header(reader, length):
    try:
        return await reader.readexactly(length)
    except asyncio.IncompleteReadError as exc:
        raise EncoderUnavailable("Encoder did not start") from exc


async def ivf_frames(reader):
    read = reader.readexactly
    if (await encoder_header(reader, 32))[:4] != b"DKIF":
        raise ValueError("Expected IVF")
    while True:
        size, _ = struct.unpack("<IQ", await read(12))
        yield await read(size)


async def send_ivf(ws, fps, pending, reader, credits=None):
    await send_frames(ws, fps, pending, ivf_frames(reader), credits)


class PlaybackStalled(Exception):
    """Retire the encoder before adding another dependent frame to a slow stream."""


class FrameWindow:
    """Track only the unacknowledged frames and a short history of actual draws."""

    DRAIN_SECONDS = 2
    HOLD_SECONDS = 0.7
    REPLACE_SECONDS = 0.5
    FLOW_SECONDS = 0.06
    # A single 130 kB picture on an 8 Mbps link can take 130 ms plus jitter.
    LARGE_FLOW_SECONDS = 0.16
    # A long break with no receipts can be a pause in both directions.
    QUIET_SECONDS = 0.105

    def __init__(self, clock=time.monotonic, *, desktop=False):
        self.clock = clock
        self.desktop = desktop
        self.waiting_for_burst = False
        self.frames = {}
        self.history = deque(maxlen=48)
        self.idle = deque(maxlen=48)
        self.round_trips = deque(maxlen=24)
        self.drained = asyncio.Event()
        self.drained.set()
        self.confirmed = asyncio.Event()
        self.inflight = 0
        self.best = 1
        self.presets = frozenset()
        self.selection = None
        self.recovery = None
        self.switch_ready = None
        self.large_frames = False
        self.during_drain = None
        self.first_delta = 2
        self.resumed = float("-inf")
        self.draining = False

    def changing(self):
        choice = self.selection or (self.recovery and self.recovery.choice)
        return bool(choice and (self.switch_ready is None or self.switch_ready(*choice)))

    def request(self, fps, quality):
        if (fps, quality) in self.presets:
            self.selection = fps, quality
            self.confirmed.set()

    async def submit(self, sequence, size, fps):
        # Leave room for a stable long round trip, but stop adding bytes
        # early if receipts suddenly dry up. At 48 Mbps, waiting the whole
        # stall threshold can leave seconds of old video on a 2 Mbps link.
        while self.frames and not self.changing():
            now = self.clock()
            oldest, _ = next(iter(self.frames.values()))
            if self.large_frames and (
                self.replacing(now)
                or (self.history and self.selection and self.selection[0] < fps and len(self.frames) >= 2)
            ):
                # While a smaller stream warms up, allow one picture on
                # a congested link. A viewer asking for fewer frames can
                # still decode one while receiving the next. Avoid filling
                # its queue with more pictures at the old rate.
                left = min(
                    self.history[-1][0] + self.LARGE_FLOW_SECONDS - now,
                    self.REPLACE_SECONDS - self.age(now, oldest),
                )
                if left <= 0 or not await self.receipt(left):
                    raise PlaybackStalled
                continue
            if not self.round_trips:
                # Three frames give us two measured arrival intervals.
                if len(self.frames) < 3 or self.inflight < 160 * 1024:
                    break
            else:
                # The baseline includes the network, decoder and draw. If
                # receipts resume at a trickle, a single late ACK cannot
                # authorize a burst of new full-size frames.
                slack = max(0.010, 1.5 / fps)
                if self.inflight < 96 * 1024 or self.age(now, oldest) < self.best + slack:
                    break
            remaining = self.deadline() - self.age(now, oldest)
            if self.replacing(now):
                # The longer deadline lasts only while receipts keep coming.
                remaining = min(remaining, self.history[-1][0] + self.FLOW_SECONDS - now)
            if remaining > 0:
                await self.receipt(remaining)
            elif not await self.held(fps):
                # A second slow receipt during held() can start a replacement.
                # Only its single-picture wait above can safely extend this hold.
                if not self.large_frames or not self.replacing(self.clock()):
                    raise PlaybackStalled
        self.offer(sequence, size, fps)

    def age(self, now, sent):
        # After a hold, judge the frames it delayed from when they resumed.
        return now - max(sent, self.resumed)

    async def receipt(self, seconds):
        self.confirmed.clear()
        try:
            async with asyncio.timeout(seconds):
                await self.confirmed.wait()
        except TimeoutError:
            return False
        return True

    async def held(self, fps):
        """Tell a pause in delivery from a link that has become too slow.

        Wi-Fi can hold every packet for a few hundred milliseconds and then
        release them together. Nothing is sent meanwhile, so the same encoder
        can carry on if the queue returns faster than the game produces it.
        A slow link instead trickles and needs a smaller stream at once.
        """
        start = self.clock()
        if len(self.history) < 8:
            return False
        # At 30 fps two large frames on a constrained link can already
        # take this long. Keep the earlier test for a trickle there.
        if (
            self.desktop
            and fps >= 60
            and self.recovery
            and not self.recovery.choice
            and not self.selection
            and start - self.history[-1][0] >= self.QUIET_SECONDS
        ):
            return await self.burst(fps, start + self.HOLD_SECONDS)
        needed = sum(size for _, size in self.history) / len(self.history) * fps
        if start - self.history[-1][0] < self.FLOW_SECONDS:
            # Frames still arrive. On a slow link they come one at a time. Several
            # at once are the first part of a burst, and the rest may follow.
            (first, _), (_, one), (last, two) = list(self.history)[-3:]
            if one + two < 2 * needed * (last - first):
                # A queue left by a hold can also take a while to clear. Carry
                # on if it has shrunk steadily. A slow link only makes it grow.
                recent = list(self.history)[-8:]
                if sum(size for _, size in recent[1:]) < 1.25 * needed * (last - recent[0][0]):
                    return False
                self.resumed = start
                return True
        end = start + self.HOLD_SECONDS
        while not self.changing():
            fresh = [draw for draw in self.history if draw[0] > start]
            if len(fresh) >= 3 or (fresh and not self.frames):
                seconds = fresh[-1][0] - fresh[0][0]
                if sum(size for _, size in fresh[1:]) >= 0.9 * needed * seconds:
                    break
                # The burst itself can come in two parts. Look a little longer.
                if not self.frames or seconds > 0.04:
                    return False
            # The first receipt ends the hold. The next must follow closely.
            wait = max(0.030, 2.5 / fps) if fresh else end - self.clock()
            if wait <= 0 or not await self.receipt(wait):
                return False
        self.resumed = self.clock()
        return True

    async def burst(self, fps, end):
        # A pause can hold acknowledgements already returning and then
        # the pictures on the way out. The two groups look like two slow
        # receipts. Wait only for pictures already sent, within the same
        # hold deadline. Three slow intervals indicate a real trickle.
        self.waiting_for_burst = True
        try:
            while self.frames:
                left = end - self.clock()
                if self.selection or left <= 0 or not await self.receipt(left):
                    return False
                if self.selection or self.recovery.choice:
                    return False
                recent = list(self.history)[-4:]
                if all(b - a > 2.5 / fps for (a, _), (b, _) in pairwise(recent)):
                    self.recovery.falling(self.history, self.round_trips, self.idle)
                    return False
        finally:
            self.waiting_for_burst = False
        self.resumed = self.clock()
        return True

    def replacing(self, now):
        """Whether old video still arrives while a smaller stream's encoder starts."""
        recovery = self.recovery
        if self.selection or not self.switch_ready or not recovery:
            return False
        if not recovery.choice or not recovery.lowering or len(self.history) < 4:
            return False
        flow = self.LARGE_FLOW_SECONDS if self.large_frames else self.FLOW_SECONDS
        return now - self.history[-1][0] < flow

    def deadline(self):
        if self.replacing(self.clock()):
            # Stopping now would leave nothing to show until the encoder is
            # ready. Late frames are better than a frozen picture.
            return self.REPLACE_SECONDS
        return 0.26 if len(self.history) < 4 else max(0.17, min(0.32, self.best + 0.09))

    def offer(self, sequence, size, fps):
        # Every new encoder starts with a keyframe. Never splice reference frames.
        if self.changing():
            raise PlaybackStalled
        now = self.clock()
        if self.frames:
            oldest, _ = next(iter(self.frames.values()))
            # Allow a little extra time for the first keyframe and decoder
            # startup. A longer, steady round trip is not itself congestion.
            if len(self.frames) >= fps // 2 or self.age(now, oldest) >= self.deadline():
                raise PlaybackStalled
        self.frames[sequence] = now, size
        self.inflight += size
        self.drained.clear()

    def discard(self, sequence, micros=0):
        item = self.frames.pop(sequence, None)
        if item is None:
            return
        sent, size = item
        now = self.clock()
        self.inflight -= size
        self.confirmed.set()
        # A change of route can permanently increase the round trip
        # without reducing capacity. Age out the old minimum only after
        # a window of real draws. A few slow receipts should still close
        # the window quickly when the link starts to drain.
        self.round_trips.append(now - sent)
        self.best = min(self.round_trips)
        # A frame sent after a pause arrives late however fast the link is.
        # Remember how much of the gap before it was the sender's own.
        earlier = self.history[-1][0] if self.history else now
        self.idle.append(max(0, min(now, sent + self.best) - earlier))
        self.history.append((now, size))
        if self.recovery:
            self.recovery.receipt(sequence, size, micros, now - sent - self.best)
            self.recovery.observe(sequence, self.history, self.round_trips)
            if not self.draining and not self.waiting_for_burst:
                self.recovery.falling(self.history, self.round_trips, self.idle)
        if not self.frames:
            self.drained.set()

    def handoff(self):
        """Switch a healthy VM stream without a round trip for the last receipts."""
        if not self.switch_ready or not self.recovery:
            return False
        if not self.selection and not (self.recovery.choice and not self.recovery.lowering):
            return False
        if len(self.history) < 8 or 1 in self.frames:
            return False
        if self.frames:
            oldest, _ = next(iter(self.frames.values()))
            if self.clock() - oldest > self.best + 0.015:
                return False
        # The ordered mode message resets the decoder. Reuse only the
        # acknowledged keyframe ID. Skip every outstanding delta ID so
        # delayed receipts cannot acknowledge a new frame. Keep the RTT
        # estimate but never mix different encoders' delivery rates.
        self.first_delta = max(self.frames, default=1) + 1
        self.frames.clear()
        self.history.clear()
        self.idle.clear()
        self.inflight = 0
        self.drained.set()
        return True

    def starved(self):
        """Whether uncompressed sound would take most of what is left of the link."""
        if not self.draining or len(self.history) < 2:
            return False
        (before, _), (last, size) = self.history[-2], self.history[-1]
        return self.clock() - last > 0.12 or size * 8e-6 < 4 * (last - before)

    async def goodput(self):
        """Finish a video mode. Drain and measure Mbps when the link is congested."""
        self.draining = True
        try:
            return await self.drain()
        finally:
            self.draining = False

    async def drain(self):
        observe, self.during_drain = self.during_drain, None
        if self.handoff():
            return None
        # At high RTT a healthy 120 fps stream can already have a dozen
        # frames in flight when bandwidth drops. Give an actively draining
        # viewer a little more time, while bounding a dead viewer's wait.
        before = self.inflight
        for attempt in range(2):
            try:
                async with asyncio.timeout(self.DRAIN_SECONDS):
                    # A VM encoder can use receipts that would otherwise
                    # just delay a mode change. Keep the same timeout and
                    # never start a new sequence until the old one drains.
                    while observe and self.frames:
                        if observe():
                            observe = None
                            break
                        self.confirmed.clear()
                        await self.confirmed.wait()
                    await self.drained.wait()
                break
            except TimeoutError:
                if attempt or self.inflight == before:
                    return None
        # Exclude the first frame's bytes. Its arrival starts the clock.
        draws, idle = list(self.history), list(self.idle)
        self.history.clear()
        self.idle.clear()
        self.round_trips.clear()
        self.best = 1
        self.first_delta = 2
        if len(draws) < 3 or (duration := draws[-1][0] - draws[0][0]) < 0.08:
            return None
        measured = sum(size for _, size in draws[1:]) * 8e-6 / duration
        # Following a bandwidth drop, most of the history can still be
        # from the faster link. Also measure the tail of the drained queue.
        # Count only the time its frames were on the way.
        recent = busy = 0
        for i in range(len(draws) - 1, 0, -1):
            recent += draws[i][1]
            busy += draws[i][0] - draws[i - 1][0] - idle[i]
            if busy >= 0.12 and i < len(draws) - 1:
                return min(measured, recent * 8e-6 / busy)
        return measured


async def send_frames(ws, fps, pending, frames, credits=None, *, kind=1):
    sequence = 0
    async for frame in frames:
        if isinstance(pending, FrameWindow):
            sequence = pending.first_delta if sequence == 1 else sequence + 1
            await pending.submit(sequence, len(frame), fps)
        elif len(pending) >= (fps // 2 if sequence < fps else fps // 6):
            # The standalone player needs to reconnect for a fresh keyframe.
            await ws.close(code=1013, message=b"Playback stalled")
            return
        else:
            sequence += 1
            pending.add(sequence)
        if credits:
            credits.write(b"f")
            await credits.drain()
        if (
            isinstance(pending, FrameWindow)
            and pending.recovery
            and pending.recovery.sample(sequence, len(frame), pending.clock())
        ):
            await ws.send_bytes(b"\x0c")
        await ws.send_bytes(struct.pack("<BI", kind, sequence) + frame)


async def audio(ws):
    async with process(
        "parec",
        "--device=lab.monitor",
        "--raw",
        "--rate=48000",
        "--channels=2",
        "--format=s16le",
        "--latency-msec=10",
    ) as proc:
        await send_pcm(ws, proc.stdout)


async def send_pcm(ws, reader, pending=None):
    while True:
        packet = b"\x02\x00" + await reader.readexactly(1920)
        # PCM needs 1.5 Mbps. On a link which has collapsed it can keep the
        # last video frames from arriving at all. The player asks for Opus
        # as soon as the smaller picture starts.
        if pending and pending.starved():
            continue
        await ws.send_bytes(packet)


async def receive(ws, controls, pending, *, on_usage=None):
    async for msg in ws:
        if msg.type != web.WSMsgType.TEXT:
            break
        data = msg.json()
        match data:
            case ["ack", int(seq)]:
                pending.discard(seq)
            case ["ack", int(seq), int(micros)] if isinstance(pending, FrameWindow):
                pending.discard(seq, micros)
            case ["video", int(fps), str(tier)] if isinstance(pending, FrameWindow):
                pending.request(fps, tier)
            case ["usage", bool(enabled)] if on_usage:
                on_usage(enabled)
            case _:
                controls.event(data)


async def cursor(ws, controls):
    """Tell the launcher when the game takes or frees the mouse."""
    sent = last = None
    while True:
        hidden = controls.cursor_hidden()
        # Two equal samples skip the blank frame some toolkits show between cursors.
        if hidden == last and hidden != sent:
            await ws.send_bytes(bytes([14, hidden]))
            sent = hidden
        last = hidden
        await asyncio.sleep(0.02)


async def windows(ws, fps, *, size=None, sound=True, capture=None):
    controls = Controls()
    if controls.size not in SCREEN_SIZES or (size and controls.size != size):
        controls.close()
        await ws.close(code=1011, message=b"Unexpected display size")
        return
    pending = FrameWindow(desktop=True) if capture else set()
    sources = [receive(ws, controls, pending), (capture or video)(ws, fps, pending, controls.size)]
    if sound:
        sources.append(audio(ws))
    # Only the launcher's player understands cursor updates.
    if capture and controls.fixes:
        sources.append(cursor(ws, controls))
    await stream(controls, *sources)


async def stream(controls, *sources, on_detach=None):
    tasks = [asyncio.create_task(source) for source in sources]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        try:
            controls.close()
        finally:
            for task in tasks:
                task.cancel()
            # No more input or frame requests. The VM can pause while
            # FFmpeg and the GPU driver release their host-side resources.
            if on_detach:
                on_detach()
            await asyncio.gather(*tasks, return_exceptions=True)


def app(port, token, fps):
    return application(port, token, "windows", lambda ws: windows(ws, fps))


def xvfb_target(pid):
    """Only accept the single-screen, cookie-protected Xvfb used by our game launchers."""
    proc = Path(f"/proc/{pid}")
    if proc.stat().st_uid != os.getuid() or not (proc / "exe").samefile("/usr/bin/Xvfb"):
        raise ValueError("Expected your own Xvfb process")
    args = (proc / "cmdline").read_bytes().decode().rstrip("\0").split("\0")
    return private_screen(pid, args, Path("/tmp"))


def private_screen(pid, args, lock_dir):
    match args:
        case [_, display, "-screen", "0", mode, "-nolisten", "tcp", "-auth", auth, "-noreset"]:
            pass
        case [_, display, "-screen", "0", mode, "-auth", auth, "-nolisten", "tcp", "-noreset"]:
            pass
        case _:
            raise ValueError("Expected a private Xvfb with -auth, -nolisten tcp and -noreset")
    modes = {f"{w}x{h}x24": (w, h) for w, h in SCREEN_SIZES}
    if not re.fullmatch(r":[1-9][0-9]*", display) or mode not in modes:
        raise ValueError("Expected a dedicated 900p, 1080p, 1440p or 2160p game display")
    if int((lock_dir / f".X{display[1:]}-lock").read_text()) != pid:
        raise ValueError("X display has changed")
    cookie = Path(auth)
    info = cookie.lstat()
    if not (
        cookie.is_absolute()
        and stat.S_ISREG(info.st_mode)
        and info.st_uid == os.getuid()
        and not info.st_mode & 0o077
        and info.st_size
    ):
        raise ValueError("Expected a private Xauthority file")
    return display, auth, modes[mode]


def attached_app(port, token, fps, pid):
    # Pin the process before inspecting it. Never follow a reused X display number.
    fd = os.pidfd_open(pid)
    try:
        display, auth, size = xvfb_target(pid)
    except BaseException:
        os.close(fd)
        raise
    os.environ.update(DISPLAY=display, XAUTHORITY=auth)

    async def play(ws):
        if not select.select([fd], [], [], 0)[0]:
            await windows(ws, fps, size=size, sound=False)

    async def lifetime(server):
        loop = asyncio.get_running_loop()

        def expired():
            loop.remove_reader(fd)
            raise web.GracefulExit()

        loop.add_reader(fd, expired)
        try:
            yield
        finally:
            loop.remove_reader(fd)
            os.close(fd)

    server = application(port, token, "desktop", play)
    server.cleanup_ctx.append(lifetime)
    return server


def flight_app(port, token):
    async def start(server):
        nonlocal engine, vm
        async with Virtax() as engine:
            vm = await slipstream.boot(engine)
            yield

    async def play(ws):
        await slipstream.relay(engine, vm, ws)

    engine = vm = None
    server = application(port, token, "flight", play)
    server.cleanup_ctx.append(start)
    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--source", choices=("windows", "flight"), default="windows")
    target.add_argument("--attach-xvfb", type=int, metavar="PID", help="reuse a private game desktop")
    parser.add_argument("--port", type=int, default=7920)
    parser.add_argument("--fps", type=int, choices=(60, 120), default=60)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("Choose a port from 1024 to 65535")
    secret = secrets.token_urlsafe(32)
    if args.attach_xvfb is not None:
        try:
            server = attached_app(args.port, secret, args.fps, args.attach_xvfb)
        except (OSError, ValueError, OverflowError) as error:
            parser.error(str(error))
        directory = Path(__file__).resolve().parents[1] / ".build/gamecast-attached"
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    elif args.source == "flight":
        if args.fps != 60:
            parser.error("The Virtax flight guest renders at 60 Hz")
        directory = slipstream.GAME
        server = flight_app(args.port, secret)
    else:
        if os.getenv("DISPLAY") != ":94" or os.getenv("PULSE_SINK") != "lab":
            parser.error("Run inside the isolated :94 lab with its own lab sink")
        directory = Path(os.environ["LAB"])
        server = app(args.port, secret, args.fps)

    link = directory / "link"

    def write_link():
        with open(os.open(link, os.O_CREAT | os.O_TRUNC | os.O_WRONLY | os.O_NOFOLLOW, 0o600), "w") as f:
            os.fchmod(f.fileno(), 0o600)
            print(f"http://localhost:{args.port}/#{secret}", file=f)

    async def publish(app):
        await asyncio.to_thread(write_link)

    server.on_startup.append(publish)
    with (directory / "relay.lock").open("a") as lock, socket.socket() as listener:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", args.port))
        listener.listen()
        try:
            web.run_app(server, sock=listener, access_log=None, shutdown_timeout=2)
        finally:
            link.unlink(missing_ok=True)
