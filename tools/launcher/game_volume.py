"""Prepared, read-only disks for imported Windows games.

A volume holds one verified copy of the host-selected files in an ext4 image.
The VMM maps it privately, so every VM of a game shares its pages in the host's
cache and keeps only the pages it writes. Those writes go to host memory, limited
by the free space in the image, and disappear with the VM. A player's disk never
becomes a volume.

    games/<identity>/volume.ext4   mode 0400, never modified after publication
    games/<identity>/version.json  the image's own file identity
    games/<source>.json            which host files produced which identity
"""

import contextlib
import fcntl
import hashlib
import json
import logging
import os
import shutil
import stat
import subprocess
import tarfile
import tempfile
from pathlib import Path

from tools.launcher.library import read, write

FORMAT = 1
# A game volume streams from the host, so these limits protect host disk space
# and preparation time. They no longer depend on the guest's disk or RAM.
MAX_BYTES = 48 << 30
MAX_FILES = 200_000
# Free space inside the image for saves, logs and unpacked files. Each VM's
# writes stay in host memory, which makes this its quota as well.
WRITABLE = 1 << 30
# Leave this much free on the host while preparing, and keep at most this much
# in games nobody has open.
RESERVE = 20 << 30
KEEP = 96 << 30
CHUNK = 1 << 20
MKFS, FSCK = "/usr/sbin/mke2fs", "/usr/sbin/e2fsck"


def available():
    return os.access(MKFS, os.X_OK) and os.access(FSCK, os.X_OK)


def fingerprint(info):
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def scan(program):
    """Metadata for every selected file. Apply the same rules as the first import."""
    return [
        [name, *([] if stat.S_ISDIR(info.st_mode) else fingerprint(info))]
        for _, name, info in program.entries(max_bytes=MAX_BYTES, max_files=MAX_FILES)
    ]


def identity(executable, contents):
    """A stable build ID. It depends on names and bytes, never on times or host paths."""
    listing = {"format": FORMAT, "executable": executable, "contents": sorted(contents)}
    return hashlib.sha256(json.dumps(listing, separators=(",", ":")).encode()).hexdigest()


def archive_identity(archive, executable):
    """The build ID of a packed game. A volume of the same files has the same one."""
    contents = []
    with tarfile.open(archive) as tar:
        for item in tar:
            if item.isdir():
                contents.append([item.name])
                continue
            digest = hashlib.file_digest(tar.extractfile(item), "sha256").hexdigest()
            contents.append([item.name, item.size, digest])
    return identity(executable, contents)


@contextlib.contextmanager
def locked(path, mode):
    with path.open("a") as file:
        fcntl.flock(file, mode)
        yield file


class Volume:
    """One published image, held open with a shared lock while a worker uses it."""

    def __init__(self, folder, lock):
        self.folder = folder
        self.identity = folder.name
        self.image = folder / "volume.ext4"
        self.lock = lock

    @staticmethod
    def valid(folder):
        try:
            info = (folder / "volume.ext4").lstat()
            return (
                stat.S_ISREG(info.st_mode)
                and info.st_mode & 0o777 == 0o400
                and read(folder / "version.json") == {"format": FORMAT, "image": fingerprint(info)}
            )
        except (OSError, ValueError):
            return False

    @classmethod
    def open(cls, folder):
        """Take a lease that keeps eviction away, or return None."""
        try:
            lock = (folder / "lock").open()
        except OSError:
            return None
        fcntl.flock(lock, fcntl.LOCK_SH)
        # Eviction may have removed the folder while this waited.
        try:
            current = os.path.samestat(os.fstat(lock.fileno()), (folder / "lock").stat())
        except OSError:
            current = False
        if current and cls.valid(folder):
            os.utime(folder)
            return cls(folder, lock)
        lock.close()
        return None

    def close(self):
        self.lock.close()


class Games:
    def __init__(self, directory):
        self.directory = directory

    def index(self, program):
        key = hashlib.sha256(os.fsencode(program.executable)).hexdigest()
        return self.directory / (key + ".json")

    def current(self, program, sources):
        """The prepared volume, if no selected host file changed since it was built."""
        try:
            saved = read(self.index(program), {})
        except (OSError, ValueError):
            return None
        if not isinstance(saved, dict) or saved.get("format") != FORMAT or saved.get("sources") != sources:
            return None
        name = saved.get("identity")
        if not isinstance(name, str) or len(name) != 64 or not name.isalnum():
            return None
        return Volume.open(self.directory / name)

    def prepare(self, program):
        self.directory.mkdir(mode=0o700, exist_ok=True)
        if self.directory.is_symlink() or self.directory.stat().st_mode & 0o077:
            raise PermissionError("The prepared games directory must be private")
        sources = scan(program)
        if volume := self.current(program, sources):
            return volume
        with locked(self.directory / "build.lock", fcntl.LOCK_EX):
            # Another reservation may have finished the same game.
            if volume := self.current(program, sources):
                return volume
            for stale in self.directory.glob("build-*"):
                if stale.is_dir() and not stale.is_symlink():
                    shutil.rmtree(stale)
            self.evict()
            return self.build(program, sources)

    def evict(self):
        """Drop the oldest unused games beyond the limit. An open one is never removed."""
        kept = 0
        folders = [f for f in self.directory.iterdir() if f.is_dir() and len(f.name) == 64]
        for folder in sorted(folders, key=lambda f: f.stat().st_mtime_ns, reverse=True):
            with contextlib.suppress(OSError):
                kept += (folder / "volume.ext4").stat().st_blocks * 512
            if kept <= KEEP and Volume.valid(folder):
                continue
            with contextlib.suppress(OSError), (folder / "lock").open("a") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    continue
                shutil.rmtree(folder)
                logging.info("Removed an unused prepared game")

    def build(self, program, sources):
        size = sum(row[3] for row in sources if len(row) > 1)
        # The verified copy and the image exist together until the end.
        needed = 2 * size + RESERVE
        if shutil.disk_usage(self.directory).free < needed:
            raise OSError(f"Preparing this game needs {needed >> 30} GiB of free disk space")
        with tempfile.TemporaryDirectory(prefix="build-", dir=self.directory) as temp:
            folder = Path(temp)
            root = folder / "root"
            (root / "game").mkdir(parents=True)
            contents = self.copy(program, sources, root / "game")
            name = identity(program.executable.name, contents)
            if not (volume := Volume.open(self.directory / name)):
                self.publish(folder, root, size, len(sources), name)
                volume = Volume.open(self.directory / name)
            if not volume:
                raise OSError("The prepared game did not pass its final check")
        write(self.index(program), {"format": FORMAT, "sources": sources, "identity": name})
        return volume

    @staticmethod
    def copy(program, sources, root):
        """Copy and hash the inspected files. Anything that changed ends the import."""
        contents = []
        found = program.entries(max_bytes=MAX_BYTES, max_files=MAX_FILES)
        for row, (path, name, info) in zip(sources, found, strict=True):
            target = root / name
            if stat.S_ISDIR(info.st_mode):
                target.mkdir(parents=True)
                contents.append([name])
                continue
            if row != [name, *fingerprint(info)]:
                raise ValueError("A game file changed during preparation")
            target.parent.mkdir(parents=True, exist_ok=True)
            digest = hashlib.sha256()
            with program.reading(path, info) as source, target.open("xb") as output:
                while data := source.read(CHUNK):
                    digest.update(data)
                    output.write(data)
            contents.append([name, info.st_size, digest.hexdigest()])
        for folder, _, files in os.walk(root):
            os.chmod(folder, 0o755)
            for file in files:
                os.chmod(os.path.join(folder, file), 0o644)
        return contents

    def publish(self, folder, root, size, entries, name):
        image = folder / "volume.ext4"
        inodes = entries * 2 + 16384
        # Whole blocks per file, inode tables, extent and directory blocks.
        total = size + entries * 4096 * 2 + inodes * 256 + size // 64 + WRITABLE + (64 << 20)
        with image.open("xb") as file:
            file.truncate(-(-total >> 20) << 20)
        quiet = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "check": True}
        # The volume is disposable per VM, so it needs neither a journal nor
        # space reserved for root. Nothing here mounts it on the host.
        subprocess.run(
            [
                *(MKFS, "-q", "-F", "-t", "ext4", "-O", "^has_journal", "-m", "0", "-b", "4096"),
                *("-I", "256", "-N", str(inodes), "-E", "root_owner=0:0", "-L", "virtax-game"),
                *("-d", str(root), str(image)),
            ],
            timeout=1800,
            **quiet,
        )
        subprocess.run([FSCK, "-fn", str(image)], stderr=subprocess.DEVNULL, timeout=600, **quiet)
        shutil.rmtree(root)
        with image.open("rb") as file:
            os.fsync(file.fileno())
        image.chmod(0o400)
        ready = folder / "ready"
        ready.mkdir(mode=0o700)
        os.replace(image, ready / image.name)
        (ready / "lock").touch(mode=0o600)
        write(
            ready / "version.json",
            {"format": FORMAT, "image": fingerprint((ready / image.name).stat())},
        )
        final = self.directory / name
        if final.exists():
            # An earlier image failed its check. Its last user may still map it.
            shutil.rmtree(final)
        os.replace(ready, final)
