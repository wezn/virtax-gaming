"""A private virtual display and software OpenGL. Never touch a user's desktop."""

import os
import shutil
import socket
import subprocess
import sys
import types

import pytest

if sys.platform == "win32":
    # Some tests take key codes and test pictures from the library's server, which only
    # runs on Linux. These let it load. Tests that start the server are skipped, and
    # packaging/verify_app.py covers that path with the server in its own Linux.
    for name in ("fcntl", "pwd", "grp"):
        sys.modules.setdefault(name, types.ModuleType(name))
    os.getuid = os.geteuid = lambda: 0
    socket.AF_UNIX = None

    def pytest_configure():
        from tools.launcher import accounts_fixture

        accounts_fixture.stack = lambda *_, **__: pytest.skip("The library's server needs Linux")


if sys.platform in ("win32", "darwin"):
    # Measuring tools for the Linux GPU host. They read /proc, lock files and run VMs.
    collect_ignore = [
        f"test_{name}.py" for name in ("benchmark", "browser_fixture", "gpu_probe", "trial", "vm_colors")
    ]


def small_screen():
    """macOS never makes a window larger than the screen, so drawn pixels can't be compared."""
    if sys.platform != "darwin":
        return False
    import ctypes as ct

    graphics = ct.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    graphics.CGDisplayPixelsWide.restype = ct.c_size_t
    return graphics.CGDisplayPixelsWide(graphics.CGMainDisplayID()) < 1440


@pytest.fixture(scope="session")
def virtual_display():
    if sys.platform in ("win32", "darwin"):
        # Only a disposable CI desktop may be used. There is no private display here.
        if not os.environ.get("VIRTAX_TEST_DESKTOP"):
            pytest.skip("Set VIRTAX_TEST_DESKTOP to open windows on this desktop")
        yield None
        return
    if not shutil.which("Xvfb"):
        pytest.skip("Install Xvfb for the window tests")
    reader, writer = os.pipe()
    command = ["Xvfb", "-displayfd", str(writer), "-screen", "0", "2560x1440x24", "-nolisten", "tcp"]
    server = subprocess.Popen(command, pass_fds=[writer], stderr=subprocess.DEVNULL)
    os.close(writer)
    try:
        with os.fdopen(reader) as pipe:
            number = pipe.readline().strip()
        if not number:
            pytest.skip("Xvfb could not start")
        yield ":" + number
    finally:
        server.terminate()
        server.wait(5)


@pytest.fixture
def window(virtual_display, monkeypatch):
    values = {"SDL_AUDIODRIVER": "dummy", "VIRTAX_SOFTWARE_GL": "1", "CUDA_VISIBLE_DEVICES": ""}
    if virtual_display:
        values |= {
            "DISPLAY": virtual_display,
            "SDL_VIDEODRIVER": "x11",
            "LIBGL_ALWAYS_SOFTWARE": "1",
            "__GLX_VENDOR_LIBRARY_NAME": "mesa",
        }
        monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    for name, value in values.items():
        monkeypatch.setenv(name, value)
