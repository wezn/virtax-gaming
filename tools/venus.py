"""Stream the D3D11 range or a trusted Windows executable in a disposable Venus VM."""

import argparse
import asyncio
import contextlib
import ctypes as ct
import fcntl
import os
import re
import secrets
import signal
import socket
import struct
import sys
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

from aiohttp import web

from serve.gamecast import application
from tools import gamecast, slipstream

ROOT = Path(__file__).resolve().parents[1]
LAB = ROOT / ".build/venus-gamecast"
CA_CONFIG = Path("/etc/ca-certificates.conf")
MOZILLA = Path("/usr/share/ca-certificates/mozilla")
LIBS = """Xcursor.so.1 Xrender.so.1 Xi.so.6 Xcomposite.so.1 Xrandr.so.2 Xinerama.so.1
Xext.so.6 Xfixes.so.3 Xxf86vm.so.1 Xss.so.1 Xau.so.6 Xft.so.2 fontconfig.so.1
X11-xcb.so.1 xcb-shm.so.0 freetype.so.6 png16.so.16 Xtst.so.6 xkbcommon.so.0
udev.so.1 nss_files.so.2 yuv.so.0 Xdamage.so.1""".split()

# A freshly booted guest has its own cumulative kernel counters. Wine can
# terminate a setup client itself, so exit status 137 alone is ambiguous.
OOM_COUNT = """awk '$1 == "oom_kill" {print $2}' /proc/vmstat"""
INITIALIZE = f"""status=0
./app --init || status=$?
kills=$({OOM_COUNT})
if test "$kills" -gt 0; then
    echo 'Guest ran out of RAM during Wine setup. Increase --memory-mib.' >&2
    exit 1
fi
exit "$status"
"""

START = (
    """cd /opt/venus
LD_LIBRARY_PATH=$PWD ./zstd -dc runtime.tar.zst | tar xf - --no-same-owner
rm runtime.tar.zst
test -x relay
test -x app
test -d launch || { echo 'Rebuild with tools/windows/venus-build.sh' >&2; exit 1; }
touch start
for i in $(seq 1 80); do
    if test -e failed; then tail -25 app.log >&2; exit 1; fi
    if test -e display-ready; then break; fi
    sleep .1
done
test -e display-ready
export DISPLAY=:1 LD_LIBRARY_PATH=$PWD/audio:$PWD VK_DRIVER_FILES=$PWD/virtio_icd.json
"""
    + INITIALIZE
)

PLAY = """cd /opt/venus
touch initialized
for i in $(seq 1 550); do
    if grep -qs '^Guest relay ready' app.log; then cat app.log; exit 0; fi
    if test -e failed; then tail -25 app.log >&2; exit 1; fi
    sleep .1
done
tail -25 app.log >&2
exit 1"""


def install_roots(worker, vm):
    """Use only the enabled Mozilla roots from the Ubuntu ca-certificates package."""
    with tempfile.TemporaryDirectory(dir=LAB) as temp:
        bundle = Path(temp) / "ca-certificates.crt"
        with bundle.open("wb") as dest:
            for name in CA_CONFIG.read_text().splitlines():
                if Path(name).parent == Path("mozilla") and name.endswith(".crt"):
                    dest.write((MOZILLA / Path(name).name).read_bytes() + b"\n")
        if not bundle.stat().st_size:
            raise RuntimeError("no enabled Mozilla certificates")
        worker.script(vm, "mkdir -p /etc/ssl/certs", "certificate directory")
        worker.write(vm, bundle, "/etc/ssl/certs/ca-certificates.crt")


def check_probe(result, args):
    """Do not accept a cached runtime which skipped a requested check."""
    if args.dxvk and "32-bit launcher started the x64 DXVK probe" not in result:
        raise RuntimeError("DXVK launcher check missing, rebuild with tools/windows/venus-build.sh")
    if (
        args.check_textures
        and "D3D11 textures verified: 18 x 4096x4096, 1152 MiB, 301989888 pixels" not in result
    ):
        raise RuntimeError("texture check missing, rebuild with tools/windows/venus-build.sh")
    if args.dxgi_memory_mib is not None:
        report = re.search(r"^DXGI adapter MiB: dedicated (\d+) shared (\d+)\r?$", result, re.MULTILINE)
        if not report:
            raise RuntimeError("DXGI report missing, rebuild with tools/windows/venus-build.sh")
        if max(map(int, report.groups())) > args.dxgi_memory_mib:
            raise RuntimeError("DXGI adapter reports more memory than requested")


def boot(worker, vm, args):
    print("Staging clean Box64, Wine Staging and DXVK binaries", flush=True)
    worker.write(vm, LAB / "runtime.tar.zst", "/opt/venus/runtime.tar.zst")
    if args.internet_via:
        install_roots(worker, vm)
    print(worker.script(vm, START, "Wine initialization", timeout=120), flush=True)
    if args.dxgi_memory_mib is not None:
        worker.script(
            vm,
            """printf '%s\\n' "$1" > /opt/venus/dxgi-memory-mib""",
            "DXGI adapter size",
            args.dxgi_memory_mib,
        )
    if args.check_textures:
        worker.script(vm, "touch /opt/venus/check-textures", "texture check")
    if args.app:
        worker.write(vm, args.app, f"/opt/venus/launch/{args.app.name}")
        flags = "touch /opt/venus/standalone"
        if args.dxvk:
            flags += " /opt/venus/native"
        worker.script(vm, flags, "standalone mode")
    result = worker.script(vm, PLAY, "Windows startup", timeout=80)
    print(result, flush=True)
    check_probe(result, args)


class GuestControls(gamecast.Input):
    """Send X key symbols. The guest resolves them against its own keyboard map."""

    hidden = False  # Reported by the guest. Older runtimes stay in menu mode.

    def __init__(self, writer):
        self.writer = writer
        x = ct.CDLL("libX11.so.6")
        self.keys = {code: x.XStringToKeysym(sym.encode()) for code, sym in gamecast.KEYS.items()}
        self.held = set()

    def cursor_hidden(self):
        return self.hidden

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


def raw_args(fps):
    # libyuv ARGBToNV12 uses the limited-range BT.601 matrix. Preserve the
    # desktop's sRGB primaries and transfer curve when signaling it in AV1.
    return f"""ffmpeg -nostdin -loglevel error -f rawvideo -pixel_format nv12
        -video_size 1920x1080 -framerate {fps} -probesize 32 -analyzeduration 0 -i pipe:0
        -colorspace smpte170m -color_range tv -color_primaries bt709 -color_trc iec61966-2-1""".split()


class FrameRequests:
    """Small requests share a full-duplex socket with FFmpeg's blocking stdin."""

    def __init__(self, sock):
        self.sock = sock
        self.greeting = b""

    def write(self, data):
        # Do not change the blocking mode of the encoder's descriptor.
        if self.greeting:
            data = self.greeting + data
            self.greeting = b""
        if self.sock.send(data, socket.MSG_DONTWAIT) != len(data):
            raise ConnectionResetError("Guest video stopped accepting requests")

    async def drain(self):
        pass  # No userspace buffer.

    def disconnect(self):
        # The encoder also owns this file description. Tell the bridge
        # we are done before waiting for the GPU process to exit.
        with contextlib.suppress(OSError):
            self.sock.shutdown(socket.SHUT_RDWR)


@asynccontextmanager
async def video_pipe(worker, vm, direct):
    """Pass raw video straight to the encoder, keeping only the credit writer."""
    if direct:
        with socket.socket(socket.AF_UNIX) as channel:
            channel.setblocking(False)
            await asyncio.get_running_loop().sock_connect(channel, str(direct))
            channel.setblocking(True)
            yield channel, FrameRequests(channel)
        return
    reader, writer = socket.socketpair()
    with reader, writer:
        async with slipstream.tunnel(worker, vm, stdout=writer) as link:
            writer.close()
            yield reader, link.stdin


@asynccontextmanager
async def encoder(worker, vm, fps, args, frames, *, direct=None, prime=False, paused=False):
    # The picture after the discarded primer must have its own headers and
    # be an independent keyframe. There is never a reference to an old play.
    flags = ["-force_key_frames", "expr:eq(n,1)", "-forced-idr", "1"] if prime else []
    async with (
        video_pipe(worker, vm, direct) as (reader, requests),
        slipstream.process(*raw_args(fps), *flags, *args, stdin=reader) as proc,
    ):
        if not direct:
            reader.close()
        packets = frames(proc.stdout)
        greeting = b"v" + bytes([fps])
        if paused:
            # Initialize the encoder on a black frame supplied by the host.
            # No guest connection is made until the first real frame credit.
            if not direct or not prime:
                raise ValueError("A paused primer requires the local gamecast socket")
            requests.write(b"p")
            requests.greeting = greeting
        else:
            requests.write(greeting)
            if prime:
                requests.write(b"f")
        if prime:
            await requests.drain()
            await anext(packets)
        yield proc, packets, requests


async def relay(ws, fps, pending, frames, requests):
    # Allow at most two captures ahead of the encoder.
    requests.write(b"ff")
    await requests.drain()
    await gamecast.send_frames(ws, fps, pending, frames, requests)


async def video(
    worker, vm, ws, pending, fps, *, encoder_args=None, frames=gamecast.ivf_frames, direct=None
):
    if encoder_args is None:
        encoder_args = ["-tile-rows", "2", "-tile-columns", "2", *gamecast.av1(fps, "nv12")]
    async with encoder(worker, vm, fps, encoder_args, frames, direct=direct) as (_, packets, requests):
        await relay(ws, fps, pending, packets, requests)


async def cursor(worker, vm, ws, controls):
    """Relay the guest's cursor changes to the player."""
    with contextlib.suppress(OSError):
        async with slipstream.tunnel(worker, vm) as link:
            link.stdin.write(b"c")
            await link.stdin.drain()
            while state := await link.stdout.read(1):
                controls.hidden = state == b"\x01"
                await ws.send_bytes(b"\x0e" + state)
    # A runtime built before this feature closes the tunnel at once. The game
    # stays playable, with the pointer in menu mode.
    controls.hidden = False
    await asyncio.Event().wait()


async def play(worker, vm, ws, fps, *, capture=None, on_usage=None, on_detach=None, desktop=False):
    async with slipstream.tunnel(worker, vm) as link:
        link.stdin.write(b"a")
        await link.stdin.drain()
        pending = gamecast.FrameWindow() if capture else set()
        controls = GuestControls(link.stdin)
        await gamecast.stream(
            controls,
            gamecast.receive(ws, controls, pending, on_usage=on_usage),
            gamecast.send_pcm(ws, link.stdout, pending),
            capture(ws, fps, pending, controls.size) if capture else video(worker, vm, ws, pending, fps),
            *([cursor(worker, vm, ws, controls)] if desktop else []),
            on_detach=on_detach,
        )


async def supervise(worker, vm):
    kills = 0
    while True:
        await asyncio.sleep(5)
        result = await asyncio.to_thread(
            worker.script,
            vm,
            "test ! -e /opt/venus/failed || { tail -10 /opt/venus/app.log >&2; exit 1; }\n" + OOM_COUNT,
            "Windows session",
            timeout=5,
        )
        if not result.strip().isdecimal():
            continue
        count = int(result)
        if count > kills:
            kills = count
            noun = "process" if count == 1 else "processes"
            print(
                f"The guest kernel has killed {count} {noun} due to low memory. "
                "The player is still open. Increase --memory-mib on the next launch.",
                file=sys.stderr,
                flush=True,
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
            await supervise(worker, vm)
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


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--virtax", type=Path, default=ROOT.parent / "virtax-gpu")
    parser.add_argument("--vmm", type=Path)
    parser.add_argument("--home", type=Path)
    parser.add_argument("--fps", type=int, choices=(60, 120), default=60)
    parser.add_argument("--port", type=int, default=7926)
    parser.add_argument("--cpus", type=int, choices=range(1, 9), default=2, help="guest vCPUs (default 2)")
    parser.add_argument(
        "--memory-mib",
        type=int,
        help="guest RAM in MiB (default 2048 for the range, 4096 for a standalone app)",
    )
    parser.add_argument(
        "--hostmem-mib",
        type=int,
        choices=(1024, 2048, 4096, 8192),
        default=1024,
        help="Venus host-visible GPU window in MiB (default 1024)",
    )
    parser.add_argument(
        "--disk-mib",
        type=int,
        help="temporary disk in MiB (default 4096 for the range, 8192 for a standalone app)",
    )
    parser.add_argument("--app", type=Path, help="copy one trusted Windows executable into the guest")
    parser.add_argument("--dxvk", action="store_true", help="enable x64 DXVK for the app and its children")
    parser.add_argument(
        "--dxgi-memory-mib",
        type=int,
        help="set an upper bound on the DXGI adapter description only, in MiB",
    )
    parser.add_argument(
        "--check-textures",
        action="store_true",
        help="verify 1152 MiB of textures before starting the range or app",
    )
    parser.add_argument(
        "--internet-via",
        type=Path,
        metavar="SLIRP_DIR",
        help="explicitly enable outbound IPv4 for --app with this Virtax slirp directory",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--serve", action="store_true", help="keep the VM open for a local player")
    mode.add_argument("--rounds", type=int, default=12, help="number of Space down/up pairs to test")
    args = parser.parse_args(argv)
    if args.app:
        if not args.serve:
            parser.error("--app requires --serve")
        if not args.app.is_file() or args.app.suffix.lower() != ".exe" or args.app.name.startswith("."):
            parser.error("choose a trusted .exe file")
    elif args.internet_via or args.dxvk:
        parser.error("--internet-via and --dxvk require --app")
    if args.dxgi_memory_mib is not None:
        if args.app and not args.dxvk:
            parser.error("--dxgi-memory-mib requires --dxvk for a standalone app")
        if not 1 <= args.dxgi_memory_mib <= 2**31 - 1:
            parser.error("choose a positive 32-bit DXGI adapter size in MiB")
    if args.memory_mib is None:
        args.memory_mib = 4096 if args.app else 2048
    if not 2048 <= args.memory_mib <= 16384:
        parser.error("choose 2048 to 16384 MiB of guest RAM")
    if args.disk_mib is None:
        args.disk_mib = 8192 if args.app else 4096
    if not 4096 <= args.disk_mib <= 65536:
        parser.error("choose 4096 to 65536 MiB of temporary storage")
    if not 1024 <= args.port <= 65535:
        parser.error("choose a port from 1024 to 65535")
    if args.rounds < 1:
        parser.error("choose at least one key pair")
    return args


def guest(vx, args):
    """Create a private worker with just the selected runtime dependencies."""
    extra = [Path("/usr/bin/zstd"), *(vx.LIB / f"lib{name}" for name in LIBS)]
    if args.app:
        extra.append(Path("/usr/bin/xwininfo"))
    if args.internet_via:
        extra.extend(vx.LIB / f"lib{name}" for name in ("gnutls.so.30", "resolv.so.2", "nss_dns.so.2"))
    return vx.guest(
        args.home or vx.PROFILE,
        args.vmm or vx.VMM,
        cpus=args.cpus,
        memory=args.memory_mib,
        hostmem_mib=args.hostmem_mib,
        disk=args.disk_mib,
        extra=extra,
        internet_via=args.internet_via,
    )


def main():
    args = arguments()
    if not (LAB / "runtime.tar.zst").is_file():
        sys.exit("run bash tools/windows/venus-build.sh first")
    sys.path.insert(0, str(args.virtax.resolve() / "worker/gpu/tests"))
    import venus_vm as vx

    def interrupted(*_):
        raise KeyboardInterrupt

    os.umask(0o077)
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGHUP, interrupted)
    with (LAB / "lock").open("a") as lock, socket.socket() as listener:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", args.port))
        listener.listen()
        with guest(vx, args) as worker:
            boot(worker, vx.VM, args)
            asyncio.run(run(worker, vx.VM, args, listener))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
