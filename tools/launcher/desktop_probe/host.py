"""Build and run a test scene without accessing a real game, desktop or sign-in."""

import asyncio
import contextlib
import hashlib
import os
import secrets
import signal
import stat
import struct
import subprocess
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont

from tools.launcher import capacity_host as host
from tools.launcher import vm_demo
from tools.launcher.library import ROOT

HERE = Path(__file__).parent


def build(folder, *, tempest=False):
    subprocess.run(
        [
            "cc",
            "-O2",
            "-Wall",
            "-Wextra",
            "-Werror",
            HERE / "scene.c",
            "-o",
            folder / "scene",
            "-lEGL",
            "-l:libOpenGL.so.0",
            "-lX11",
            "-l:libXext.so.6",
            "-lm",
        ],
        check=True,
        timeout=30,
    )
    source = (
        (ROOT / "examples/slipstream/flight.frag").read_text().replace("void main()", "void flightScene()")
    )
    if tempest:
        version, shader = source.split("\n", 1)
        source = version + "\n#define TEMPEST\n" + shader
    (folder / "scene.frag").write_text(source + "\n" + (HERE / "overlay.frag").read_text())
    image = Image.new("RGBA", (512, 128), (7, 16, 30, 242))
    draw = ImageDraw.Draw(image)
    for row, size in enumerate([20, 16, 13, 10]):
        font = ImageFont.load_default(size)
        draw.text(
            (12, 6 + row * 29),
            "Ridge 07   /   ALT 720 m   +   53 m/s   /   0123456789",
            font=font,
            fill="white" if row % 2 else "#6cf9dd",
        )
    for i in range(464, 504, 2):
        draw.line((i, 10, i, 115), fill="white")
    (folder / "hud.rgba").write_bytes(image.tobytes())


def scene_id(folder):
    """Reject comparisons across changes to the renderer, shader or rasterized HUD."""
    digest = hashlib.sha256()
    for path in (HERE / "scene.c", folder / "scene.frag", folder / "hud.rgba"):
        digest.update(path.read_bytes())
    return digest.hexdigest()


def sample(previous, *, idle=False):
    try:
        vm_demo.check_idle()
    except RuntimeError as exc:
        raise host.Refused("another game or reservation is active") from exc
    status, _ = host.host_sample()
    busy, total = host.cpu()
    status["cpu_pct"] = round(100 * (busy - previous[0]) / max(1, total - previous[1]), 2)
    host.check(status, idle=idle)
    return status, (busy, total)


@contextlib.contextmanager
def trial(lock, *, wait=0, tempest=False):
    # The host checks, children and their private files share one turn.
    with host.exclusive(lock, wait=wait), tempfile.TemporaryDirectory(prefix="probe-") as tmp:
        folder = Path(tmp)
        previous = host.cpu()
        build(folder, tempest=tempest)
        # Let the prior encoder's one-second counters age out before admission.
        time.sleep(1.1)
        status, _ = sample(previous, idle=True)
        yield folder, status


@contextlib.asynccontextmanager
async def process(*args, **kwargs):
    proc = await asyncio.create_subprocess_exec(*args, **kwargs)
    try:
        yield proc
    finally:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
        try:
            await asyncio.wait_for(proc.communicate(), timeout=3)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.communicate()


@contextlib.asynccontextmanager
async def display(folder, height):
    # Xvfb picks a free display. FamilyWild with an empty display number
    # lets both X servers and clients look up this one random cookie.
    auth = folder / "auth"
    with auth.open("xb") as out:
        os.fchmod(out.fileno(), stat.S_IRUSR | stat.S_IWUSR)
        out.write(b"\xff\xff")
        for field in (b"", b"", b"MIT-MAGIC-COOKIE-1", secrets.token_bytes(16)):
            out.write(struct.pack(">H", len(field)) + field)
    size = f"{height * 16 // 9}x{height}x24"
    async with process(
        "Xvfb",
        "-displayfd",
        "1",
        "-screen",
        "0",
        size,
        "-auth",
        auth,
        "-nolisten",
        "tcp",
        "-noreset",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    ) as x:
        number = (await asyncio.wait_for(x.stdout.readline(), 5)).strip()
        if not number.isdigit() or x.returncode is not None:
            raise RuntimeError("No private display")
        with patch.dict(os.environ, DISPLAY=":" + number.decode(), XAUTHORITY=str(auth)):
            yield os.environ["DISPLAY"]


async def bounded(coro, seconds):
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    original = signal.getsignal(signal.SIGTERM)
    loop.add_signal_handler(signal.SIGTERM, task.cancel)
    try:
        async with asyncio.timeout(seconds):
            return await coro
    finally:
        loop.remove_signal_handler(signal.SIGTERM)
        signal.signal(signal.SIGTERM, original)
