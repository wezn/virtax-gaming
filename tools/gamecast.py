"""Authenticated single-player streaming experiment for an isolated Xvfb display."""

import argparse
import asyncio
import ctypes as ct
import os
import secrets
import struct
from pathlib import Path

from aiohttp import web

from tools.slipstream import process

PAGE = Path(__file__).resolve().parents[1] / "examples/gamecast/index.html"
KEYS = {f"Key{k}": k.lower() for k in "WASDREQF"}
KEYS.update(Space="space", ShiftLeft="Shift_L", ControlLeft="Control_L")


class Controls:
    def __init__(self):
        self.x = ct.CDLL("libX11.so.6")
        self.test = ct.CDLL("libXtst.so.6")
        self.x.XOpenDisplay.restype = ct.c_void_p
        self.display = ct.c_void_p(self.x.XOpenDisplay(None))
        if not self.display:
            raise RuntimeError("Cannot connect to lab display")
        self.keys = {
            name: self.x.XKeysymToKeycode(self.display, self.x.XStringToKeysym(sym.encode()))
            for name, sym in KEYS.items()
        }
        self.held = set()

    def event(self, data):
        match data:
            case ["move", int(dx), int(dy)] if max(abs(dx), abs(dy)) <= 4096:
                self.test.XTestFakeRelativeMotionEvent(self.display, dx, dy, 0)
            case ["key", str(key), bool(down)] if key in self.keys:
                self.toggle("key", self.keys[key], down)
            case ["button", int(button), bool(down)] if 0 <= button <= 2:
                self.toggle("button", button + 1, down)
            case ["release"]:
                for kind, code in self.held.copy():
                    self.toggle(kind, code, False)
            case _:
                return
        self.x.XFlush(self.display)

    def toggle(self, kind, code, down):
        item = kind, code
        if (item in self.held) == down:
            return
        fn = self.test.XTestFakeKeyEvent if kind == "key" else self.test.XTestFakeButtonEvent
        fn(self.display, code, down, 0)
        (self.held.add if down else self.held.remove)(item)

    def close(self):
        self.event(["release"])
        self.x.XCloseDisplay(self.display)


async def video(ws, fps, pending):
    args = f"""ffmpeg -nostdin -loglevel error -f x11grab -draw_mouse 0
        -video_size 1920x1080 -framerate {fps} -probesize 32 -analyzeduration 0
        -i {os.environ["DISPLAY"]} -fps_mode passthrough -pix_fmt bgr0 -c:v av1_nvenc -preset p2
        -tune ull -zerolatency 1 -delay 0 -bf 0 -rc-lookahead 0 -g {fps * 2}
        -b:v 18M -maxrate 22M -bufsize 600k -flush_packets 1 -f ivf pipe:1"""
    async with process(*args.split()) as proc:
        read = proc.stdout.readexactly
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
        while True:
            await ws.send_bytes(b"\x02\x00" + await proc.stdout.readexactly(1920))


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


def app(port, token, fps):
    busy = False

    async def route(request):
        nonlocal busy
        host = request.host.lower()
        if host not in {f"localhost:{port}", f"127.0.0.1:{port}"}:
            raise web.HTTPForbidden()
        if request.path == "/":
            return web.FileResponse(PAGE, headers={"Content-Security-Policy": "frame-ancestors 'none'"})
        if request.headers.get("Origin") != f"http://{host}":
            raise web.HTTPForbidden()
        ws = web.WebSocketResponse(max_msg_size=256, compress=False, heartbeat=10)
        await ws.prepare(request)
        first = await ws.receive(timeout=5)
        if first.type != web.WSMsgType.TEXT or not secrets.compare_digest(
            first.data.encode(), token.encode()
        ):
            await ws.close(code=1008)
            return ws
        if busy:
            await ws.close(code=1013, message=b"Lab in use")
            return ws
        controls = Controls()
        busy = True
        pending = set()
        tasks = [
            asyncio.create_task(coro)
            for coro in (receive(ws, controls, pending), video(ws, fps, pending), audio(ws))
        ]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            controls.close()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            busy = False
        return ws

    server = web.Application()
    server.router.add_get("/", route)
    server.router.add_get("/stream", route)
    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=7920)
    parser.add_argument("--fps", type=int, choices=(60, 120), default=60)
    args = parser.parse_args()
    if os.getenv("DISPLAY") != ":94" or os.getenv("PULSE_SINK") != "lab":
        parser.error("Run inside the isolated :94 lab with its own lab sink")
    secret = secrets.token_urlsafe(32)
    with open(
        os.open(Path(os.environ["LAB"]) / "link", os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600), "w"
    ) as f:
        print(f"http://localhost:{args.port}/#{secret}", file=f)
    web.run_app(app(args.port, secret, args.fps), host="127.0.0.1", port=args.port, access_log=None)
