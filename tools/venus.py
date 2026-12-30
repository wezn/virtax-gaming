"""Stream the D3D11 range from a private, offline Virtax Venus VM."""

import argparse
import asyncio
import ctypes as ct
import fcntl
import os
import secrets
import signal
import socket
import struct
import sys
from pathlib import Path

from aiohttp import web

from serve.gamecast import application
from tools import gamecast, slipstream

ROOT = Path(__file__).resolve().parents[1]
LAB = ROOT / ".build/venus-gamecast"
LIBS = """Xcursor.so.1 Xrender.so.1 Xi.so.6 Xcomposite.so.1 Xrandr.so.2 Xinerama.so.1
Xext.so.6 Xfixes.so.3 Xxf86vm.so.1 Xss.so.1 Xau.so.6 Xft.so.2 fontconfig.so.1
X11-xcb.so.1 xcb-shm.so.0 freetype.so.6 png16.so.16 Xtst.so.6 xkbcommon.so.0
udev.so.1 nss_files.so.2 yuv.so.0 Xdamage.so.1""".split()

START = """cd /opt/venus
LD_LIBRARY_PATH=$PWD ./zstd -dc runtime.tar.zst | tar xf - --no-same-owner
rm runtime.tar.zst
test -x relay
test -x app
touch start
for i in $(seq 1 80); do
    if test -e failed; then tail -25 app.log >&2; exit 1; fi
    if test -e display-ready; then break; fi
    sleep .1
done
test -e display-ready
export DISPLAY=:1 LD_LIBRARY_PATH=$PWD/audio:$PWD VK_DRIVER_FILES=$PWD/virtio_icd.json
./app --init"""

PLAY = """cd /opt/venus
touch initialized
for i in $(seq 1 550); do
    if grep -qs '^Guest relay ready' app.log; then cat app.log; exit 0; fi
    if test -e failed; then tail -25 app.log >&2; exit 1; fi
    sleep .1
done
tail -25 app.log >&2
exit 1"""


def boot(worker, vm):
    print("Staging clean Box64, Wine Staging and DXVK binaries", flush=True)
    worker.write(vm, LAB / "runtime.tar.zst", "/opt/venus/runtime.tar.zst")
    print(worker.script(vm, START, "Wine initialization", timeout=120), flush=True)
    print(worker.script(vm, PLAY, "Windows range", timeout=80), flush=True)


class GuestControls(gamecast.Input):
    """Send X key symbols. The guest resolves them against its own keyboard map."""

    def __init__(self, writer):
        self.writer = writer
        x = ct.CDLL("libX11.so.6")
        self.keys = {code: x.XStringToKeysym(sym.encode()) for code, sym in gamecast.KEYS.items()}
        self.held = set()

    def motion(self, relative, x, y):
        self.writer.write(struct.pack("<iii", 3 if relative else 4, x, y))

    def switch(self, kind, code, down):
        self.writer.write(struct.pack("<iii", 1 if kind == "key" else 2, code, down))

    def flush(self):
        if self.writer.transport.get_write_buffer_size() > 65536:
            raise ConnectionResetError("guest stopped accepting input")

    def close(self):
        if not self.writer.is_closing():
            self.writer.write(struct.pack("<iii", 5, 0, 0))


async def video(worker, vm, ws, pending, fps):
    # Four independent AV1 tiles let the browser decode in parallel.
    # libyuv ARGBToNV12 uses the limited-range BT.601 matrix. Preserve the
    # desktop's sRGB primaries and transfer curve when signaling it in AV1.
    args = f"""ffmpeg -nostdin -loglevel error -f rawvideo -pixel_format nv12
        -video_size 1920x1080 -framerate {fps} -probesize 32 -analyzeduration 0 -i pipe:0
        -colorspace smpte170m -color_range tv -color_primaries bt709 -color_trc iec61966-2-1
        -tile-rows 2 -tile-columns 2"""
    # Hand frames straight from vx to NVENC. Python handles only the resulting
    # AV1 packets. Allow at most two captures ahead of the encoder.
    reader, writer = socket.socketpair()
    with reader, writer:
        async with (
            slipstream.tunnel(worker, vm, stdout=writer) as link,
            slipstream.process(*args.split(), *gamecast.av1(fps, "nv12"), stdin=reader) as encoder,
        ):
            writer.close()
            reader.close()
            link.stdin.write(b"v" + bytes([fps]) + b"ff")
            await link.stdin.drain()
            await gamecast.send_ivf(ws, fps, pending, encoder.stdout, link.stdin)


async def play(worker, vm, ws, fps):
    async with slipstream.tunnel(worker, vm) as link:
        link.stdin.write(b"a")
        await link.stdin.drain()
        pending = set()
        controls = GuestControls(link.stdin)
        await gamecast.stream(
            controls,
            gamecast.receive(ws, controls, pending),
            gamecast.send_pcm(ws, link.stdout),
            video(worker, vm, ws, pending, fps),
        )


async def run(worker, vm, args, listener):
    secret = secrets.token_urlsafe(32)
    server = application(args.port, secret, "windows", lambda ws: play(worker, vm, ws, args.fps))
    runner = web.AppRunner(server, access_log=None, shutdown_timeout=2)
    link = LAB / "link"
    await runner.setup()
    try:
        await web.SockSite(runner, listener).start()
        link.unlink(missing_ok=True)
        with link.open("x") as out:
            print(f"http://localhost:{args.port}/#{secret}", file=out)
        if args.serve:
            print(f"Ready. Private player URL in {link}", flush=True)
            await asyncio.Event().wait()
        else:
            result = LAB / "result.json"
            result.unlink(missing_ok=True)
            test = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "tools.gamecast_test",
                "--link",
                link,
                "--frame-ids",
                "--rounds",
                str(args.rounds),
                "--report",
                result,
                cwd=ROOT,
            )
            try:
                async with asyncio.timeout(90 + args.rounds):
                    if await test.wait():
                        raise RuntimeError("browser playback check failed")
            finally:
                if test.returncode is None:
                    test.kill()
                    await test.wait()
    finally:
        link.unlink(missing_ok=True)
        await runner.cleanup()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--virtax", type=Path, default=ROOT.parent / "virtax-gpu")
    parser.add_argument("--vmm", type=Path)
    parser.add_argument("--home", type=Path)
    parser.add_argument("--fps", type=int, choices=(60, 120), default=60)
    parser.add_argument("--port", type=int, default=7926)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--serve", action="store_true", help="keep the VM open for a local player")
    mode.add_argument("--rounds", type=int, default=12, help="number of Space down/up pairs to test")
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("choose a port from 1024 to 65535")
    if args.rounds < 1:
        parser.error("choose at least one key pair")
    if not (LAB / "runtime.tar.zst").is_file():
        parser.error("run bash tools/windows/venus-build.sh first")
    sys.path.insert(0, str(args.virtax.resolve() / "worker/gpu/tests"))
    import venus_vm as vx

    def interrupted(*_):
        raise KeyboardInterrupt

    os.umask(0o077)
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGHUP, interrupted)
    extra = [Path("/usr/bin/zstd"), *(vx.LIB / f"lib{name}" for name in LIBS)]
    with (LAB / "lock").open("a") as lock, socket.socket() as listener:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", args.port))
        listener.listen()
        with vx.guest(
            args.home or vx.PROFILE, args.vmm or vx.VMM, cpus=2, memory=2048, extra=extra
        ) as worker:
            boot(worker, vx.VM)
            asyncio.run(run(worker, vx.VM, args, listener))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
