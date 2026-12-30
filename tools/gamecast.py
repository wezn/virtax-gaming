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
from pathlib import Path

from aiohttp import web

from serve.gamecast import application
from serve.virtax import Virtax
from tools import slipstream
from tools.slipstream import process

SCREEN_SIZES = ((1600, 900), (1920, 1080), (2560, 1440))

KEYS = {f"Key{k}": k.lower() for k in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"}
KEYS.update({f"Digit{i}": str(i) for i in range(10)})
KEYS.update({f"Arrow{k}": k for k in ("Up", "Down", "Left", "Right")})
KEYS.update(
    Enter="Return",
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

    def event(self, data):
        match data:
            case ["point", int(x), int(y)] if 0 <= x < self.size[0] and 0 <= y < self.size[1]:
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


class Controls(Input):
    def __init__(self):
        self.x = ct.CDLL("libX11.so.6")
        self.test = ct.CDLL("libXtst.so.6")
        self.x.XOpenDisplay.restype = ct.c_void_p
        self.display = ct.c_void_p(self.x.XOpenDisplay(None))
        if not self.display:
            raise RuntimeError("Cannot connect to lab display")
        self.size = self.x.XDisplayWidth(self.display, 0), self.x.XDisplayHeight(self.display, 0)
        self.keys = {
            name: self.x.XKeysymToKeycode(self.display, self.x.XStringToKeysym(sym.encode()))
            for name, sym in KEYS.items()
        }
        self.held = set()

    def motion(self, relative, x, y):
        if relative:
            self.test.XTestFakeRelativeMotionEvent(self.display, x, y, 0)
        else:
            self.test.XTestFakeMotionEvent(self.display, 0, x, y, 0)

    def flush(self):
        self.x.XFlush(self.display)

    def switch(self, kind, code, down):
        fn = self.test.XTestFakeKeyEvent if kind == "key" else self.test.XTestFakeButtonEvent
        fn(self.display, code, down, 0)

    def close(self):
        self.event(["release"])
        self.x.XCloseDisplay(self.display)


async def video(ws, fps, pending, size):
    width, height = size
    # NVENC's BGR0 conversion uses the limited-range BT.601 matrix. Mark
    # desktop primaries and transfer separately so HD clients don't infer 709.
    args = f"""ffmpeg -nostdin -loglevel error -f x11grab -draw_mouse 0
        -video_size {width}x{height} -framerate {fps} -probesize 32 -analyzeduration 0
        -i {os.environ["DISPLAY"]} -colorspace smpte170m -color_range tv
        -color_primaries bt709 -color_trc iec61966-2-1"""
    async with process(*args.split(), *av1(fps, "bgr0", size=size)) as proc:
        await send_ivf(ws, fps, pending, proc.stdout)


def av1(fps, pixel_format, *, size=Input.size):
    # Keep approximately the same bits per pixel and VBV duration at 1440p.
    if size == (2560, 1440):
        rate = "-b:v 32M -maxrate 40M -bufsize 1100k -tile-rows 2 -tile-columns 2"
    else:
        rate = "-b:v 18M -maxrate 22M -bufsize 600k"
    return f"""-fps_mode passthrough -pix_fmt {pixel_format} -c:v av1_nvenc -preset p2
        -tune ull -zerolatency 1 -delay 0 -bf 0 -rc-lookahead 0 -g {fps * 2}
        {rate} -flush_packets 1 -f ivf pipe:1""".split()


async def send_ivf(ws, fps, pending, reader, credits=None):
    read = reader.readexactly
    if (await read(32))[:4] != b"DKIF":
        raise ValueError("Expected IVF")
    sequence = 0
    while True:
        size, _ = struct.unpack("<IQ", await read(12))
        frame = await read(size)
        if len(pending) >= (fps // 2 if sequence < fps else fps // 6):
            # Never skip an AV1 reference. Reconnect with a fresh keyframe.
            await ws.close(code=1013, message=b"Playback stalled")
            return
        if credits:
            credits.write(b"f")
            await credits.drain()
        sequence += 1
        pending.add(sequence)
        await ws.send_bytes(struct.pack("<BI", 1, sequence) + frame)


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


async def send_pcm(ws, reader):
    while True:
        await ws.send_bytes(b"\x02\x00" + await reader.readexactly(1920))


async def receive(ws, controls, pending):
    async for msg in ws:
        if msg.type != web.WSMsgType.TEXT:
            break
        data = msg.json()
        match data:
            case ["ack", int(seq)]:
                pending.discard(seq)
            case _:
                controls.event(data)


async def windows(ws, fps, *, size=None, sound=True):
    controls = Controls()
    if controls.size not in SCREEN_SIZES or (size and controls.size != size):
        controls.close()
        await ws.close(code=1011, message=b"Unexpected display size")
        return
    pending = set()
    sources = [receive(ws, controls, pending), video(ws, fps, pending, controls.size)]
    if sound:
        sources.append(audio(ws))
    await stream(controls, *sources)


async def stream(controls, *sources):
    tasks = [asyncio.create_task(source) for source in sources]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        controls.close()
        for task in tasks:
            task.cancel()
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
        raise ValueError("Expected a dedicated 900p, 1080p or 1440p game display")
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
