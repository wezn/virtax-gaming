"""Local capabilities only. Never enumerate peers, account names or display IDs."""

import ctypes as ct
import hashlib
import os
import platform
import re
import subprocess
import sys
from contextlib import suppress
from pathlib import Path

from clients.native.media import LIBRARY


def revision(root):
    value = (
        subprocess.check_output(
            ["git", "-C", str(root), "rev-parse", "HEAD"], stderr=subprocess.DEVNULL, timeout=5
        )
        .decode()
        .strip()
    )
    if not re.fullmatch("[0-9a-f]{40}", value):
        raise ValueError("unexpected checkout revision")
    return value


def build():
    root = Path(__file__).resolve().parents[2]
    library = root / "clients/native/.build" / LIBRARY
    return {
        "app": revision(root),
        "native": hashlib.sha256(library.read_bytes()).hexdigest() if library.is_file() else None,
    }


def battery():
    try:
        if sys.platform == "darwin":
            raw = subprocess.check_output(
                ["pmset", "-g", "batt"], text=True, timeout=3, stderr=subprocess.DEVNULL
            )
            match = re.search(r"(\d+)%", raw)
            if match:
                return {"percent": int(match[1]), "discharging": "discharging" in raw}
        else:
            cells = list(Path("/sys/class/power_supply").glob("BAT*/capacity"))
            if len(cells) == 1:
                status = cells[0].with_name("status").read_text().strip()
                return {"percent": int(cells[0].read_text()), "discharging": status == "Discharging"}
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


def apple_displays():
    cg = ct.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    count = ct.c_uint32()
    ids = (ct.c_uint32 * 16)()
    if cg.CGGetActiveDisplayList(len(ids), ids, ct.byref(count)):
        return []
    cg.CGDisplayCopyDisplayMode.restype = ct.c_void_p
    result = []
    for display in ids[: count.value]:
        mode = ct.c_void_p(cg.CGDisplayCopyDisplayMode(display))
        if not mode:
            continue
        try:
            cg.CGDisplayModeGetRefreshRate.restype = ct.c_double
            cg.CGDisplayModeGetPixelWidth.restype = ct.c_size_t
            cg.CGDisplayModeGetPixelHeight.restype = ct.c_size_t
            result.append(
                {
                    "pixels": [cg.CGDisplayModeGetPixelWidth(mode), cg.CGDisplayModeGetPixelHeight(mode)],
                    "mode_hz": cg.CGDisplayModeGetRefreshRate(mode) or None,
                }
            )
        finally:
            cg.CGDisplayModeRelease(mode)
    return result


def inventory():
    result = {
        "system": platform.system(),
        "architecture": platform.machine(),
        "battery": battery(),
        "displays": [],
        "hardware_support": {},
    }
    if sys.platform == "darwin":
        with suppress(AttributeError, OSError):
            result["displays"] = apple_displays()
        with suppress(AttributeError, OSError):
            vt = ct.CDLL("/System/Library/Frameworks/VideoToolbox.framework/VideoToolbox")
            vt.VTIsHardwareDecodeSupported.restype = ct.c_bool
            result["hardware_support"] = {
                name: vt.VTIsHardwareDecodeSupported(int.from_bytes(code, "big"))
                for name, code in (("av1", b"av01"), ("h264", b"avc1"))
            }
    elif sys.platform == "linux":
        # Do not open a GPU on the shared host for inventory.
        result["desktop_session"] = bool(os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY"))
        for path in Path("/sys/class/drm").glob("card*-*/status"):
            with suppress(OSError):
                if path.read_text().strip() == "connected":
                    resolutions = path.with_name("modes").read_text().split()
                    result["displays"].append(
                        {
                            "offers_1080p": "1920x1080" in resolutions,
                            "mode_hz": None,
                        }
                    )
    return result
