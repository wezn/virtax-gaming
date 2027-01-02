"""Run a test client in a disposable Linux home and D-Bus session."""

import asyncio
import os
import signal
import sys
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from tools.launcher.local_files import directory, private

ROOT = Path(__file__).resolve().parents[2]


def environment(home, *, window):
    # Never inherit a bus, display, keyring or desktop configuration.
    env = {
        "HOME": str(home),
        "XDG_RUNTIME_DIR": str(home),
        "XDG_DATA_HOME": str(home / "data"),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "TMPDIR": str(home),
        "PATH": os.environ["PATH"],
        "PYTHONPATH": str(ROOT),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    if window:
        env.update(
            SDL_AUDIODRIVER="dummy",
            SDL_VIDEODRIVER="x11",
            LIBGL_ALWAYS_SOFTWARE="1",
            LP_NUM_THREADS="2",
            VIRTAX_SOFTWARE_GL="1",
            CUDA_VISIBLE_DEVICES="",
            __GLX_VENDOR_LIBRARY_NAME="mesa",
        )
    return env


@asynccontextmanager
async def client(home, script, *, window=False):
    """Only use a private directory under the caller's TemporaryDirectory."""
    if not home.is_absolute() or home != home.resolve() or home == Path.home().resolve():
        raise ValueError("Expected a disposable home")
    home.mkdir(exist_ok=True, mode=0o700)
    with directory(home) as folder:
        private(folder)
    # Never give the test keyring unlock string to a real login session.
    setup = 'echo disposable | gnome-keyring-daemon --unlock --components=secrets >/dev/null; exec "$@"'
    display = ["xvfb-run", "-a", "-s", "-screen 0 1440x900x24 -nolisten tcp"] if window else []
    proc = await asyncio.create_subprocess_exec(
        "dbus-run-session",
        "--",
        "sh",
        "-ec",
        setup,
        "-",
        *display,
        sys.executable,
        script,
        *(["--window"] if window else []),
        env=environment(home, window=window),
        cwd=ROOT,
        start_new_session=True,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE if window else asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        yield proc
        async with asyncio.timeout(15):
            if await proc.wait():
                raise RuntimeError("Private test client failed")
    finally:
        proc.stdin.close()
        if proc.returncode is None:
            with suppress(TimeoutError):
                await asyncio.wait_for(proc.wait(), 4)
        if proc.returncode is None:
            # The bus, client and virtual display have their own process group.
            with suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            await proc.wait()
