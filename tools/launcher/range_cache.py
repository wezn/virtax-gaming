"""Local cache for exactly one detached, offline Virtax **builder** disk.

The private worker and all of its live state are throwaway. Persist only
the two files in the local worker's detached disk format. Never import a
machine, network, memory image, player disk, token, socket or host profile.
"""

import json
import os
import shlex
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

from tools.launcher.library import read, write
from tools.launcher.worker import available_mib, scratch

FILES = ("config.json", "volume.ext4")
HELPERS = ("gateway.py", "keeper.py", "virtax-gpud", "virtax-worker")
SLIRP = ("slirp4netns", "libslirp.so.0")
RENDERER = ("renderer/server/virgl_render_server", "renderer/server/libvirglrenderer.so.1")


def fingerprint(path):
    info = path.stat()
    return [info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def copy_files(source, dest):
    subprocess.run(
        ["/usr/bin/cp", "--sparse=always", "--reflink=auto", "--", *(source / f for f in FILES), dest],
        stdin=subprocess.DEVNULL,
        check=True,
        timeout=60,
    )


def features(vmm):
    """Older staged VMMs still have the ordinary detached-copy path."""
    try:
        return subprocess.run(
            [vmm, "--help"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=3,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return b""


def ticket(image):
    """Name one read-only image by identity. The VMM refuses any other file."""
    info = image.lstat()
    if not image.is_absolute() or image.is_symlink() or info.st_mode & 0o777 != 0o400:
        raise PermissionError("Expected a read-only game image")
    seconds, ns = divmod(info.st_mtime_ns, 1_000_000_000)
    stamp = f"VIRTAX-GAMECAST-1\n{info.st_dev}:{info.st_ino}:{info.st_size}:{seconds}:{ns}\n"
    return stamp.encode("ascii").ljust(512, b"\0")


def boot_wrapper(home, vmm, base, data=None):
    """Point this private worker's next VMs at the images. Replace it atomically."""
    command = [str(vmm), "--gamecast-base", str(base)]
    if data:
        command += ["--gamecast-data", str(data)]
    wrapper = home / "boot-vmm"
    staged = home / "boot-vmm.new"
    with staged.open("x") as file:
        file.write(f'#!/bin/sh\nexec {shlex.join(command)} "$@"\n')
    staged.chmod(0o700)
    os.replace(staged, wrapper)
    return wrapper


def private_boot(source, disk, vmm):
    """Copy just the catalog metadata and a one-sector ticket per VM.

    The private wrapper supplies the read-only image path. Only its identity
    and size are in the ticket. A new build invalidates outstanding tickets
    without changing any already-open mapping.
    """
    base = source / "volume.ext4"
    stamp = ticket(base)
    shutil.copyfile(source / "config.json", disk / "config.json")
    with (disk / "volume.ext4").open("xb") as file:
        file.write(stamp)
    return boot_wrapper(disk.parent.parent, vmm, base)


class Template:
    def __init__(self, vx, runtime):
        self.vx = vx
        self.path = self.ordinary = runtime.parent / "range-template"
        self.host = None
        binaries = runtime.parent
        helpers = []
        if runtime.parent.name == "range-arm64":
            binaries = runtime.parent.parent
            self.host = runtime.parent / "host"
            helpers = [self.host / name for name in (*HELPERS, *RENDERER)]
        # A locally staged release VMM can opt into the dedicated video
        # socket. The normal worker profile is never edited.
        wrapper = binaries / "gamecast-vmm"
        binary = binaries / "virtax-vmm"
        fast = os.access(wrapper, os.X_OK) and os.access(binary, os.X_OK)
        self.vmm = wrapper if fast else vx.VMM
        found = features(wrapper) if fast else b""
        self.private_boot = b"--gamecast-base " in found
        self.game_volumes = self.private_boot and b"--gamecast-data " in found
        self.version = {
            "format": 2,
            "files": [
                fingerprint(p)
                for p in (
                    runtime,
                    self.vmm,
                    *([binary] if fast else []),
                    *helpers,
                    vx.BUILD / "guest/libvulkan_virtio.so",
                    vx.BUILD / "guest/virtio_icd.json",
                    vx.PROFILE / "bin/virtax-worker",
                    Path(vx.__file__),
                    Path("/usr/bin/Xvfb"),
                    *sorted((vx.PROFILE / "images").glob("*/config.json")),
                )
            ],
            "driver": Path("/proc/driver/nvidia/version").read_text(),
        }

    def valid(self):
        try:
            stamp = read(self.path / "version.json")
            if (
                self.path.is_symlink()
                or self.path.stat().st_mode & 0o077
                or not isinstance(stamp, dict)
                or stamp.get("version") != self.version
                or any((self.path / f).is_symlink() or not (self.path / f).is_file() for f in FILES)
                or stamp.get("disk") != [fingerprint(self.path / f) for f in FILES]
            ):
                return False
            return self.is_builder_disk(self.path)
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            return False

    def is_builder_disk(self, folder):
        """Whether these two files are the detached disk of our own offline builder."""
        meta, volume = read(folder / "config.json"), (folder / "volume.ext4").lstat()
        return (
            isinstance(meta, dict)
            and meta.get("name") == self.vx.VM
            and meta.get("size_mib") == 4096
            and isinstance(meta.get("image"), dict)
            and meta["image"].get("reference") == self.vx.IMAGE
            and volume.st_size == 4096 << 20
            and volume.st_mode & 0o777 == 0o400
        )

    def invalidate(self):
        if not self.path.is_symlink():
            (self.path / "version.json").unlink(missing_ok=True)

    def save(self, worker):
        # This happens before a player copy exists, after the builder has
        # stopped and detached. The name is fixed by the offline worker.
        name = self.vx.VM
        if worker.record("disks", name)["machine"] or worker.api()["machines"]:
            raise RuntimeError("Expected only the detached offline disk")
        self.path.mkdir(mode=0o700, exist_ok=True)
        if self.path.is_symlink() or self.path.stat().st_mode & 0o077:
            raise PermissionError("The range template directory must be private")
        with tempfile.TemporaryDirectory(dir=self.path) as tmp:
            copy_files(worker.home / "disks" / name, Path(tmp))
            (Path(tmp) / "volume.ext4").chmod(0o400)
            self.invalidate()
            for file in FILES:
                os.replace(Path(tmp) / file, self.path / file)
            # Publish last. An interrupted copy leaves an invalid cache.
            write(
                self.path / "version.json",
                {"version": self.version, "disk": [fingerprint(self.path / f) for f in FILES]},
            )

    def attach_game(self, worker, image, name="game"):
        """Give this worker's next VMs a private data disk over one game volume."""
        if not self.game_volumes:
            raise RuntimeError("This VMM cannot share a game volume")
        disk = worker.home / "disks" / name
        disk.mkdir(mode=0o700)
        with (disk / "volume.ext4").open("xb") as file:
            file.write(ticket(image))
        size = -(-image.stat().st_size >> 20)
        write(disk / "config.json", {"name": name, "size_mib": size, "image": None, "created": 0})
        boot_wrapper(worker.home, self.vmm, self.path / "volume.ext4", image)
        return name

    @contextmanager
    def worker(self, *, memory=2048, hostmem=1024, internet=None):
        """Restore the offline disk into an empty private catalog before startup.

        Only a title whose host entry names a slirp directory gets internet.
        """
        vx = self.vx
        available = available_mib()
        needed = memory + 4096
        if os.geteuid() == 0 or os.uname().machine != "aarch64" or available < needed:
            raise RuntimeError(f"Expected an unprivileged ARM64 user and {needed >> 10} GiB available")
        if internet and any(not (internet / name).is_file() for name in SLIRP):
            raise RuntimeError("Install the worker's outbound network helper for this title first")
        with tempfile.TemporaryDirectory(prefix="vx-range-", dir=scratch(available)) as temp:
            home = Path(temp) / "local"
            home.mkdir(mode=0o700)
            if internet:
                (home / "slirp").symlink_to(internet.resolve(), target_is_directory=True)
            worker = vx.Worker(vx.PROFILE, home)
            try:
                disk = home / "disks" / vx.VM
                disk.mkdir(mode=0o700, parents=True)
                if self.private_boot:
                    vmm = private_boot(self.path, disk, self.vmm)
                else:
                    vmm = self.vmm
                    copy_files(self.path, disk)
                    (disk / "volume.ext4").chmod(0o600)
                # The player boots an existing disk. Its metadata already
                # supplies the entry point and environment. Use the new
                # catalog as the profile so the wrapper never imports the
                # installed image cache a second time.
                vx.private_profile(home, home, vmm, self.host or vx.BUILD, hostmem)
                if self.host:
                    # Replace only the disposable worker's per-file links.
                    for name in HELPERS:
                        link = home / "bin" / name
                        if not link.is_symlink():
                            raise RuntimeError("Expected a private worker helper link")
                        link.unlink()
                        link.symlink_to(self.host / name)
                worker.start()
                worker.api(
                    "networks",
                    {
                        "name": "graphics",
                        "vgpu": True,
                        "virgl": True,
                        "display": True,
                        "vgpu_memory_mib": 256,
                        "internet": internet is not None,
                    },
                )
                yield worker
            finally:
                if left := worker.cleanup():
                    raise RuntimeError(f"Private worker cleanup failed: {left}")
