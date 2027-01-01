"""Cheap, read-only setup hints for the private library. Never start a worker or probe the GPU."""

import os
import shutil
from pathlib import Path

from tools.launcher.library import DATA, ROOT
from tools.stage import CHECKOUT, STAGE


def desktop():
    tools = ("xauth", "Xvfb", "xdpyinfo", "xsetroot", "dbus-run-session", "mcookie")
    if any(not shutil.which(tool) for tool in tools):
        return "display"
    audio = ROOT / ".build/stream-lab/sys/usr/bin"
    if any(
        not (shutil.which(tool) or os.access(audio / tool, os.X_OK)) for tool in ("pulseaudio", "pactl")
    ):
        return "pulse"
    if not any(
        os.access(path, os.X_OK) for path in (DATA / "runtime/desktop/usr/bin/openbox", "/usr/bin/openbox")
    ):
        return "window"
    return None


def virtual(game):
    if not all(Path(device).is_char_device() for device in ("/dev/kvm", "/dev/net/tun", "/dev/vhost-net")):
        return "devices"
    tests = CHECKOUT / "worker/gpu/tests"
    if game == "slipstream":
        if not (tests / "mesa_vm.py").is_file():
            return "worker"
        if not (STAGE / "guest.tar").is_file() or not (STAGE / "manifest.json").is_file():
            return "mesa"
        build = ROOT / ".build/slipstream"
        if any(
            not (build / name).is_file()
            for name in ("game-1080", "flight.frag", "virgl/virtax-virgl", "virgl/libvirglrenderer.so.1")
        ):
            return "flight"
    else:
        if not (tests / "venus_vm.py").is_file():
            return "worker"
        # Use the launcher's runtime selection so an incomplete ARM build
        # cannot hide a missing Windows runtime.
        from tools.launcher.windows_vm import runtime_path

        if not runtime_path(None if game == "range" else game).is_file():
            return "windows"
    return None


def prerequisites(host, machines):
    """Return only known reason codes. Active sessions can still resume after a setup change."""
    if not host and not machines:
        return {}
    common = next((tool for tool in ("systemd-run", "ffmpeg") if not shutil.which(tool)), None)
    issues = {}
    if host and (reason := common or desktop()):
        issues["desktop"] = reason
    for game in machines:
        key = game if game in ("range", "slipstream") else "portable"
        if key not in issues:
            issues[key] = common or virtual(key)
    return {key: reason for key, reason in issues.items() if reason}
