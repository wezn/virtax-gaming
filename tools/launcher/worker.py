"""A throwaway GPU worker for the private game library."""

import asyncio
import importlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

from serve.virtax import HOME, IMAGE
from tools.stage import CHECKOUT


def gpu_tools(name):
    """Use the sibling worker's local helpers, never a browser-selected path."""
    sys.path.insert(0, str(CHECKOUT / "worker/gpu/tests"))
    try:
        return importlib.import_module(name)
    finally:
        del sys.path[0]


def available_mib():
    return int(re.search(r"MemAvailable:\s+(\d+)", Path("/proc/meminfo").read_text())[1]) >> 10


def scratch(available):
    # Prefer RAM for short-lived files when there is enough headroom
    # for the worker's volumes and the game. Wrappers must be executable.
    path = Path("/dev/shm")
    if available >= 24 * 1024 and path.is_mount() and os.access(path, os.W_OK | os.X_OK):
        try:
            fs = os.statvfs(path)
            if not (fs.f_flag & os.ST_NOEXEC) and fs.f_bavail * fs.f_frsize >= 12 << 30:
                return str(path)
        except OSError:
            pass
    return "/tmp"


def image_cache(profile, image):
    for config in (profile / "images").glob("*/config.json"):
        if json.loads(config.read_text()).get("reference") == image:
            if (config.parent / "base.ext4").is_file():
                return config
    raise RuntimeError(f"Cache the {image} base image in the GPU worker first")


def prepare_monitor(worker, renderer, profile=HOME, image=IMAGE, driver_cache=None, *, restore=False):
    if not renderer.is_file() or not renderer.with_name("libvirglrenderer.so.1").is_file():
        raise RuntimeError("Build the library monitor with make -C examples/slipstream gamecast")
    # Worker() created symlinks to the installed binaries in its own
    # empty catalog. Replace only the private helper. The graphics flags
    # never reach the installed worker, the guest or a general VMM.
    wrapper = worker.home / "bin/virtax-virgl"
    if not wrapper.is_symlink():
        raise RuntimeError("Expected the private worker's monitor symlink")
    wrapper.unlink()
    # The worker starts this helper without HOME, so NVIDIA keeps no shader
    # files at all. Name a folder only for a driver cache chosen by the host.
    cache = ""
    if driver_cache:
        cache = (
            "export __GL_SHADER_DISK_CACHE=1 __GL_SHADER_DISK_CACHE_SKIP_CLEANUP=1\n"
            f"export __GL_SHADER_DISK_CACHE_PATH={shlex.quote(str(driver_cache))}\n"
        )
    with wrapper.open("x") as file:
        file.write(f'#!/bin/sh\nexport VIRTAX_GAMECAST=1\n{cache}exec {shlex.quote(str(renderer))} "$@"\n')
    wrapper.chmod(0o700)
    if restore:
        # A checkpoint already includes the entire boot disk. No image
        # installation or fresh machine creation runs in this worker.
        worker.start()
        return
    # Copy only the cached base OS. Never point a temporary worker into
    # another catalog's writable images, disks or checkpoints.
    config = image_cache(profile, image)
    dest = worker.home / "images" / config.parent.name
    dest.mkdir(mode=0o700, parents=True)
    subprocess.run(
        ["/usr/bin/cp", "--reflink=auto", "--", config, config.parent / "base.ext4", dest],
        stdin=subprocess.DEVNULL,
        timeout=60,
        check=True,
    )
    worker.start()


@asynccontextmanager
async def flight_worker(renderer, *, point=None, driver_cache=None):
    """driver_cache names a folder for this worker alone. False keeps none."""
    if os.geteuid() == 0:
        raise RuntimeError("Run the game VM as an unprivileged user")
    mesa = gpu_tools("mesa_vm")
    with tempfile.TemporaryDirectory(prefix="vx-fly-", dir=scratch(available_mib())) as temp:
        home = Path(temp) / "local"
        home.mkdir(mode=0o700)
        worker = mesa.Worker(HOME, home)
        try:
            if point is not None:
                # A shared start can bring its clean builder's driver cache.
                prepared = await asyncio.to_thread(point.stage, home)
                driver_cache = prepared if driver_cache is None else driver_cache
            await asyncio.to_thread(
                prepare_monitor, worker, renderer, driver_cache=driver_cache, restore=point is not None
            )
            yield home
        finally:
            if left := await asyncio.to_thread(worker.cleanup):
                raise RuntimeError(f"Private flight worker cleanup failed: {left}")
