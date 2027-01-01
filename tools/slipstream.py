"""Local continuous-play experiment for a trusted Virtax GPU worker."""

import argparse
import asyncio
import contextlib
import logging
import os
import signal
import socket
import struct
import time

from aiohttp import web

from serve.game import PPM_HEADER, PPM_SIZE, ROOT
from serve.virtax import INSTALL_RUNTIME, Virtax

GAME = ROOT / ".build/slipstream"
PAGE = ROOT / "examples/slipstream/index.html"
log = logging.getLogger("slipstream")

# This one game uses only the Mesa libraries. Unpack the verified offline
# packages inside its VM without changing the guest's system packages or
# rebuilding apt indices. Keep libc and the loader from the boot image.
LIBRARY_RUNTIME = """cd /opt/virtax-mesa
tar -xf packages.tar --no-same-owner
rm packages.tar
sha256sum --quiet -c SHA256SUMS
mkdir /opt/mesa
find archive/pool -name '*.deb' ! -name 'libc6_*' -print0 |
    xargs -0 -r -P 2 -n1 sh -ec 'dpkg-deb -x "$1" /opt/mesa' unpack
cd /opt/quay
mv game flight
chmod 755 flight
cat > game <<'EOF'
#!/bin/sh
export LD_LIBRARY_PATH=/opt/mesa/usr/lib/aarch64-linux-gnu
export __EGL_VENDOR_LIBRARY_FILENAMES=/opt/mesa/usr/share/glvnd/egl_vendor.d/50_mesa.json
export LIBGL_DRIVERS_PATH=$LD_LIBRARY_PATH/dri GBM_BACKENDS_PATH=$LD_LIBRARY_PATH/gbm
exec ./flight "$@"
EOF
"""


LIBRARY_MEMORY = 384
LIBRARY_SIZE = (1920, 1080)
# The monitor converts these for the encoder: every pixel's luma, then a
# quarter as many pairs of blue and red. A full RGB picture is twice the size.
LIBRARY_HEADER = b"NV12 %d %d\n" % LIBRARY_SIZE
LIBRARY_PICTURE = len(LIBRARY_HEADER) + LIBRARY_SIZE[0] * LIBRARY_SIZE[1] * 3 // 2
LIBRARY_SCREEN = b"N", LIBRARY_PICTURE
# Name in the build folder and in the guest.
LIBRARY_GAME = (("game-1080", "game"), ("flight.frag", "flight.frag"))


def library_engine(home):
    return Virtax(home, screen=LIBRARY_SCREEN)


async def boot(engine, *, library=False, effects=None, profile=None):
    if profile and (not library or effects is not None):
        raise ValueError("Private profiles require the unshared library game")
    vm = engine.reserve("s")
    if library:
        extra = ("--library",) if effects is None else ("--library", "--effects", str(effects))
        await engine.boot(vm, None, None, extra, memory_mib=LIBRARY_MEMORY)
    else:
        await engine.boot(vm, None, None, ())
    for name, dest in LIBRARY_GAME if library else ((n, n) for n in ("game", "flight.frag")):
        await engine.send(vm, GAME / name, "/opt/quay/" + dest)
    runtime = LIBRARY_RUNTIME if library else INSTALL_RUNTIME
    if profile:
        runtime += await profile.stage(engine, vm)
    renderer = await engine.script(
        vm,
        runtime
        + """
cd /opt/quay
chmod 755 game
touch start
for i in $(seq 1 300); do
  if test -s reply; then cat reply; exit 0; fi
  sleep 0.05
done
exit 1
""",
        timeout=120,
    )
    renderer = renderer.splitlines()[-1]
    if not renderer.startswith("virgl"):
        raise RuntimeError(renderer)
    ready = " (library 4)" if effects is None else f" (library 4 effects {effects})"
    if library and not renderer.endswith(ready):
        raise RuntimeError("Rebuild Slipstream before enabling it in the library")
    log.info("Guest renderer %s", renderer.strip())
    return vm


@contextlib.asynccontextmanager
async def process(*args, env=None, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE):
    proc = await asyncio.create_subprocess_exec(*args, env=env, stdin=stdin, stdout=stdout)
    try:
        yield proc
    finally:
        if proc.stdin:
            proc.stdin.close()
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
        await proc.communicate()


def tunnel(engine, vm, *, stdout=asyncio.subprocess.PIPE):
    return process(
        engine.home / "bin/vx",
        "machine",
        "tunnel",
        vm,
        "4731",
        stdout=stdout,
        env={**os.environ, "VIRTAX_LOCAL_SOCKET": str(engine.home / "control.sock")},
    )


def serial(raw):
    """The game draws its frame number as 16 black or white pixels, top left."""
    return sum((raw[len(PPM_HEADER) + i * 3] > 127) << i for i in range(16))


def library_serial(raw):
    return sum((raw[len(LIBRARY_HEADER) + i] > 127) << i for i in range(16))


def hide_serial(pixels):
    """Cover the frame number in a library picture with the pixels next to it."""
    chroma = LIBRARY_SIZE[0] * LIBRARY_SIZE[1]
    for start in (0, chroma):
        pixels[start : start + 16] = pixels[start + 16 : start + 32]


async def probe(engine, vm):
    async with tunnel(engine, vm) as link:
        for i in range(180):
            if i % 30 == 0:
                link.stdin.write(struct.pack("<II", i + 1, 1 if i % 60 else 2))
                await link.stdin.drain()
            row = await asyncio.wait_for(link.stdout.readline(), 5)
            if not row:
                raise RuntimeError("tunnel ended")
            if i == 0:
                start = time.monotonic()
            before = time.monotonic()
            raw = await engine.screen(vm)
            if i % 30 == 0 or i == 179:
                print(
                    row.strip(),
                    serial(raw),
                    round(1000 * (time.monotonic() - before), 2),
                    round(i / (time.monotonic() - start), 1),
                    flush=True,
                )
        print(await engine.renderer(vm, b"I"))


def encoder(reader):
    return process(
        "ffmpeg",
        "-loglevel",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        "1280x720",
        "-r",
        "60",
        "-i",
        "pipe:0",
        "-filter_threads",
        "2",
        "-pix_fmt",
        "yuv420p",
        "-c:v",
        "av1_nvenc",
        "-preset",
        "p2",
        "-tune",
        "ull",
        "-zerolatency",
        "1",
        "-delay",
        "0",
        "-rc-lookahead",
        "0",
        "-bf",
        "0",
        "-g",
        "120",
        "-b:v",
        "7M",
        "-maxrate",
        "8M",
        "-bufsize",
        "250k",
        "-flush_packets",
        "1",
        "-f",
        "ivf",
        "pipe:1",
        stdin=reader,
    )


async def read_monitor(path, buffer, header=PPM_HEADER, command=b"P"):
    # Keep a single raw frame between the display socket and the encoder.
    loop = asyncio.get_running_loop()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.setblocking(False)
        async with asyncio.timeout(5):
            await loop.sock_connect(sock, str(path))
            await loop.sock_sendall(sock, command)
            offset = 0
            while offset < len(buffer):
                n = await loop.sock_recv_into(sock, buffer[offset:])
                if not n:
                    raise RuntimeError("Short Virtax monitor frame")
                offset += n
            if buffer[: len(header)] != header:
                raise RuntimeError("Unexpected monitor format")


async def relay(engine, vm, ws):
    reader, writer = socket.socketpair()
    with reader, writer:
        writer.setblocking(False)
        async with tunnel(engine, vm) as link, encoder(reader) as video:
            reader.close()
            await pump(engine, vm, ws, writer, link, video)


async def pump(engine, vm, ws, writer, link, video):
    if vm not in engine.machines:
        raise ValueError("Unknown VM")
    raw = memoryview(bytearray(PPM_SIZE))
    path = engine.home / "machines" / vm / "virgl.ctrl"
    loop = asyncio.get_running_loop()
    limit = 8
    changed = asyncio.Event()
    history = {}
    in_flight = asyncio.Queue(limit)
    outstanding = set()
    credit = asyncio.Event()
    credit.set()

    async def telemetry():
        while row := await link.stdout.readline():
            data = list(map(int, row.split()))
            history[data[0]] = data
            if len(history) > 64:
                del history[next(iter(history))]
            changed.set()
        raise ConnectionError("Guest disconnected")

    async def capture():
        last = None
        while True:
            await credit.wait()
            await changed.wait()
            changed.clear()
            before = time.monotonic()
            await read_monitor(path, raw)
            frame = serial(raw)
            if frame == last:
                continue
            if frame not in history:
                # The scanout may lead the tunnel notification by one frame.
                await asyncio.sleep(0.001)
            if frame not in history:
                continue
            last = frame
            outstanding.add(frame)
            if len(outstanding) >= limit:
                credit.clear()
            await in_flight.put((history[frame], before, time.monotonic()))
            pixels = memoryview(raw)[len(PPM_HEADER) :]
            pixels[:48] = pixels[48:96]
            await loop.sock_sendall(writer, pixels)

    async def stream():
        read = video.stdout.readexactly
        if (await read(32))[:4] != b"DKIF":
            raise RuntimeError("Expected AV1 IVF")
        while True:
            size, _pts = struct.unpack("<IQ", await read(12))
            payload = await read(size)
            data, before, captured = await in_flight.get()
            now = time.monotonic()
            packet = struct.pack("<8i2f", *data, (captured - before) * 1000, (now - captured) * 1000)
            await ws.send_bytes(packet + payload)

    async def controls():
        async for msg in ws:
            if msg.type != web.WSMsgType.BINARY or len(msg.data) != 8:
                break
            number, mask = struct.unpack("<II", msg.data)
            if mask == 64:
                outstanding.discard(number)
                if len(outstanding) < limit:
                    credit.set()
            elif mask < 64:
                link.stdin.write(msg.data)
                await link.stdin.drain()
            else:
                break

    tasks = [asyncio.create_task(fn()) for fn in (telemetry, capture, stream, controls)]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def application(engine, vm, port):
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    lock = asyncio.Lock()

    async def index(request):
        if request.host.lower() not in hosts:
            raise web.HTTPForbidden()
        return web.FileResponse(PAGE, headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY"})

    async def play(request):
        host = request.host.lower()
        if host not in hosts or request.headers.get("Origin") != "http://" + host:
            raise web.HTTPForbidden()
        if lock.locked():
            raise web.HTTPConflict()
        async with lock:
            ws = web.WebSocketResponse(max_msg_size=64, compress=False, heartbeat=10)
            await ws.prepare(request)
            try:
                async with asyncio.timeout(900):
                    await relay(engine, vm, ws)
            except (TimeoutError, ConnectionResetError):
                pass
            finally:
                await ws.close()
            return ws

    app = web.Application()
    app.router.add_get("/", index)
    app.router.add_get("/play", play)
    return app


async def serve(engine, vm, port):
    runner = web.AppRunner(application(engine, vm, port), shutdown_timeout=2)
    await runner.setup()
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    try:
        await web.TCPSite(runner, "127.0.0.1", port).start()
        log.info("Fly at http://localhost:%s", port)
        await stop.wait()
    finally:
        await runner.cleanup()


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe", action="store_true")
    parser.add_argument("--port", type=int, default=7910)
    args = parser.parse_args()
    async with Virtax() as engine:
        vm = await boot(engine)
        if args.probe:
            await probe(engine, vm)
        else:
            await serve(engine, vm, args.port)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
