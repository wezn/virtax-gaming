"""A private virtual display and software OpenGL. Never touch a user's desktop."""

import os
import shutil
import subprocess

import pytest


@pytest.fixture(scope="session")
def virtual_display():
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
    for name, value in {
        "DISPLAY": virtual_display,
        "SDL_VIDEODRIVER": "x11",
        "SDL_AUDIODRIVER": "dummy",
        "VIRTAX_SOFTWARE_GL": "1",
        "LIBGL_ALWAYS_SOFTWARE": "1",
        "__GLX_VENDOR_LIBRARY_NAME": "mesa",
        "CUDA_VISIBLE_DEVICES": "",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
