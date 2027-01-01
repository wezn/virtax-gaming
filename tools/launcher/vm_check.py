"""Check a private VM gaming host without starting any personal games."""

import argparse
import asyncio
import os
import shutil
import subprocess
from pathlib import Path

from serve.virtax import HOME, IMAGE
from tools import gamecast, slipstream
from tools.launcher import avc, flight_cache, worker
from tools.launcher.library import CONFIG, read
from tools.launcher.range_cache import Template
from tools.launcher.standby import GAMES
from tools.launcher.windows_vm import WindowsMachine, runtime_path
from tools.stage import verify_stage


class SetupError(RuntimeError):
    """Only these short descriptions are designed for a diagnostic report."""


def require(condition, message):
    if not condition:
        raise SetupError(message)


def command(*args):
    subprocess.run(
        args,
        check=True,
        timeout=15,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def host():
    require(os.geteuid() and os.uname().machine == "aarch64", "Use an unprivileged ARM64 Linux account")
    # The local worker starts its VMM under the kvm group after creating
    # the network namespace. A plain login need not have direct KVM access.
    for path in ("/dev/kvm", "/dev/net/tun", "/dev/vhost-net"):
        require(Path(path).is_char_device(), f"Missing worker device {path}")
    require(shutil.which("systemd-run"), "Install systemd-run")
    command("systemctl", "--user", "show", "-p", "Version", "--value")
    require(shutil.which("ffmpeg"), "Install FFmpeg")
    return "ARM64, KVM device, FFmpeg and the systemd user manager"


def profile(home, image):
    for part in ("bin/vx", "bin/virtax-worker", "bin/virtax-virgl", "bin/virtax-vmm", "guest/virgl"):
        require((home / part).exists(), f"Missing GPU worker component {part}")
    try:
        worker.image_cache(home, image)
    except RuntimeError as exc:
        raise SetupError("Cache the Ubuntu base image in the GPU worker") from exc


def video(codec):
    # Exercise both real hardware encoders on synthetic black frames.
    # No X server, capture device, browser or game is opened.
    size = (1920, 1080)
    args = (
        gamecast.av1(120, "nv12", size=size, bitrate=30, fast=True)
        if codec == "av1"
        else avc.encoder_args(120, size, 30, pixel_format="nv12")
    )
    command(
        "ffmpeg",
        "-nostdin",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "color=black:size=1920x1080:rate=120",
        "-frames:v",
        "3",
        *args,
    )
    return f"FFmpeg {codec}_nvenc accepted 1080p120"


def flight(*, build=False):
    worker.gpu_tools("mesa_vm")
    profile(HOME, IMAGE)
    try:
        verify_stage()
    except RuntimeError as exc:
        raise SetupError("Stage the offline Mesa packages with ./ptm setup") from exc
    for name in ("game-1080", "flight.frag", "virgl/virtax-virgl", "virgl/libvirglrenderer.so.1"):
        require((slipstream.GAME / name).is_file(), "Run make -C examples/slipstream gamecast")
    point = flight_cache.current()
    if build and not point:
        print("Preparing and checking a clean Slipstream start…", flush=True)
        asyncio.run(flight_cache.build())
        point = flight_cache.current()
        require(point, "Slipstream did not publish a usable checkpoint")
    mode = "clean checkpoint ready" if point else "fresh boot"
    return f"Slipstream game, offline Mesa package and private monitor, {mode}"


def windows():
    vx = worker.gpu_tools("venus_vm")
    profile(vx.PROFILE, vx.IMAGE)
    runtime = runtime_path()
    require(runtime.is_file(), "Build the Windows runtime with tools/windows/venus-build.sh")
    require((vx.BUILD / "renderer/server/virgl_render_server").is_file(), "Build the Venus renderer")
    template = Template(vx, runtime)
    require(os.access(template.vmm, os.X_OK), "Build the Gamecast VMM")
    return template


def prepare():
    # The builder sees neither a portable title nor a viewer. Hold the
    # normal exclusive template lock through verification and publication.
    machine = WindowsMachine()
    try:
        machine.open()
        machine.prepare()
        require(machine.template.valid(), "The builder did not publish a valid image")
    finally:
        machine.close()


def run(games, *, build=False, probe=False, check_library=True):
    errors = []

    def check(label, operation):
        try:
            message = operation()
        except Exception as exc:
            # Never print arbitrary command lines, paths or subprocess output.
            detail = str(exc) if isinstance(exc, SetupError) else type(exc).__name__
            print(f"FAIL  {label} — {detail}")
            errors.append(label)
            return
        print(f"OK    {message}")

    check("Host", host)
    if probe:
        for codec in ("av1", "h264"):
            check(f"{codec}_nvenc", lambda c=codec: video(c))
    if "slipstream" in games:
        check("Slipstream", lambda: flight(build=build and not errors))

    def check_windows():
        template = windows()
        if build and not errors and not template.valid():
            print("Preparing the offline Windows image…", flush=True)
            prepare()
            template = windows()
            require(template.valid(), "Check the builder logs and free disk space")
        image = "template ready" if template.valid() else "first launch will prepare the template"
        mode = "copy-on-write" if template.private_boot else "full disk copy"
        wine = "ARM64 Wine + FEX" if getattr(template, "host", None) else "Box64"
        return f"Vector Range runtime ({wine}), {mode}, {image}"

    if "range" in games:
        check("Vector Range", check_windows)
    if not check_library:
        return int(bool(errors))
    try:
        catalog = read(CONFIG / "library.json", {})
        for game in games:
            if not isinstance(catalog, dict) or catalog.get("virtax_" + game) is not True:
                print(f"INFO  Set virtax_{game} to true in library.json to show {GAMES[game].name}")
    except (OSError, ValueError):
        print("FAIL  Cannot read the library configuration")
        errors.append("Config")
    return int(bool(errors))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--game", choices=GAMES, help="Check only this VM game")
    parser.add_argument("--probe", action="store_true", help="Encode three black frames with each codec")
    parser.add_argument("--prepare", action="store_true", help="Build missing offline VM start images")
    args = parser.parse_args()
    raise SystemExit(run([args.game] if args.game else GAMES, build=args.prepare, probe=args.probe))


if __name__ == "__main__":
    main()
