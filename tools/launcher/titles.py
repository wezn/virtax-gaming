"""Large games with their own runtime, each in a disposable VM of its own.

The host lists every directory. A build copies those, and nothing beside them,
into one ext4 image that the VMM maps privately. Nothing in a VM can reach the
host's files. At the end of a session the guest packs the few paths named here,
such as worlds and settings. The host stores that archive without opening it and
only ever gives it back to a new VM of the same title.

    titles/<id>/<identity>/volume.ext4   mode 0400, never modified after publication
    titles/<id>/<identity>/version.json  the image's own file identity
"""

import contextlib
import fcntl
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SAVES = Path.home() / ".local/state/virtax-gaming/titles"
BWRAP = "/usr/bin/bwrap"
XWD = Path("/usr/bin/xwd")
OPENBOX = "usr/bin/openbox"
ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,23}")
# Raise this when the layout of an image changes.
FORMAT = 1
MAX_ENTRIES = 400_000
MAX_SAVE = 1 << 30
# The guest reports its first picture. A title which never draws is still
# offered, so that an error message in its window can be read.
DRAWN_SECONDS = 180


@dataclass(frozen=True)
class Kind:
    """What one sort of title needs. None of this comes from the library file."""

    parts: tuple  # Directories the host must name, each mounted at /data/<part>.
    main: tuple  # A file which shows that the first part is installed.
    memory: int
    cpus: int
    hostmem: int
    writable: int  # Free space in the image. Writes stay in host memory.
    saves: tuple  # Relative to /data. Each may be missing.
    graphics: str
    # Only these children of a part enter the image. Everything by default.
    only: dict


KINDS = {
    "minecraft": Kind(
        parts=("launcher", "prism", "java", "desktop"),
        main=("launcher", "instances"),
        memory=8192,
        cpus=6,
        hostmem=4096,
        writable=4 << 30,
        # accounts.json holds the sign-in made inside the VM.
        saves=(
            "launcher/accounts.json",
            "launcher/instances/{instance}/minecraft/saves",
            "launcher/instances/{instance}/minecraft/screenshots",
            "launcher/instances/{instance}/minecraft/options.txt",
            "launcher/instances/{instance}/minecraft/servers.dat",
        ),
        graphics="Vulkan · Venus",
        # Never the host's accounts, worlds, logs or launcher settings.
        only={
            "launcher": (
                "assets",
                "libraries",
                "meta",
                "instances/{instance}/mmc-pack.json",
                "instances/{instance}/minecraft/mods",
                "instances/{instance}/minecraft/config",
                "instances/{instance}/minecraft/resourcepacks",
                "instances/{instance}/minecraft/shaderpacks",
            ),
            "desktop": (OPENBOX, "usr/lib", "usr/share/themes"),
        },
    ),
    "overwatch": Kind(
        parts=("game", "fex", "fexbin", "rootfs", "wine", "dxvk"),
        main=("game", "_retail_/Overwatch.exe"),
        memory=16384,
        cpus=8,
        hostmem=8192,
        writable=8 << 30,
        saves=(
            "state/prefix/drive_c/users/root/Documents/Overwatch",
            "state/prefix/drive_c/users/root/AppData/Local/dxvk",
        ),
        graphics="Direct3D 11 · DXVK · Venus",
        only={},
    ),
}

SAVE = """cd /data
size=0
set -- $SAVES
for path do
    shift
    if test -e "$path"; then set -- "$@" "$path"; fi
done
test $# -gt 0 || exit 0
size=$(du -cskx -- "$@" | tail -n 1 | cut -f1)
test "$size" -le "$LIMIT" || { echo "These saves take $size KiB" >&2; exit 1; }
umask 077
# Status 1 only means that a file, such as a log, changed while it was read.
tar -czf /opt/venus/saved.tar.gz -- "$@" || test $? -eq 1
echo saved"""

PUBLISH = """cd /opt/venus
mountpoint -q /data
chmod 700 title-app xwd
printf '%s' "$1" > name
mv name portable"""


def absolute(value):
    if not isinstance(value, str) or not value.isprintable() or not Path(value).is_absolute():
        raise ValueError("Use absolute paths for a title's files")
    return Path(value)


@dataclass(frozen=True)
class Title:
    """Stands where a Portable does, so the library treats both as one VM game."""

    id: str
    type: str
    paths: tuple  # (part, directory) in the order of the kind's parts.
    instance: str = ""
    internet: Path | None = None

    include = ()
    shader_cache = False

    @classmethod
    def parse(cls, item):
        if not isinstance(item.get("id"), str) or not ID.fullmatch(item["id"]):
            raise ValueError("Expected a short title ID")
        kind = KINDS.get(item.get("type")) if isinstance(item.get("type"), str) else None
        if not kind:
            raise ValueError(f"Choose one of these title types: {', '.join(KINDS)}")
        paths = item.get("paths")
        if not isinstance(paths, dict) or set(paths) != set(kind.parts):
            raise ValueError(f"A {item['type']} title needs these paths: {', '.join(kind.parts)}")
        instance = item.get("instance", "")
        if (item["type"] == "minecraft") != bool(instance) or (
            instance and not (isinstance(instance, str) and re.fullmatch(r"[\w][\w.+-]{0,63}", instance))
        ):
            raise ValueError("Name the launcher instance of a Minecraft title")
        internet = item.get("internet_via")
        return cls(
            item["id"],
            item["type"],
            tuple((part, absolute(paths[part])) for part in kind.parts),
            instance,
            absolute(internet) if internet is not None else None,
        )

    @property
    def kind(self):
        return KINDS[self.type]

    @property
    def executable(self):
        part, name = self.kind.main
        return dict(self.paths)[part] / name

    @property
    def installed(self):
        return self.executable.exists() and all(path.is_dir() for _, path in self.paths)

    def fill(self, path):
        return path.format(instance=self.instance)

    def binds(self):
        """Yield (host path, path in the image) for everything a build may read."""
        for part, root in self.paths:
            root = root.resolve(strict=True)
            if part not in self.kind.only:
                yield root, part
                continue
            for name in map(self.fill, self.kind.only[part]):
                source = root / name
                if source.is_symlink():
                    raise ValueError("A title's own folders cannot be links")
                if source.exists():
                    yield source, f"{part}/{name}"
            if part == "desktop":
                # The guest's base image has no desktop libraries of its own.
                for library in self.libraries(root):
                    yield library, "libraries/" + library.name

    @staticmethod
    def libraries(desktop):
        """Host libraries of the window manager, apart from the C library itself."""
        found = subprocess.run(
            ["/usr/bin/ldd", desktop / OPENBOX],
            env={"PATH": "/usr/bin:/bin", "LD_LIBRARY_PATH": str(desktop / "usr/lib/aarch64-linux-gnu")},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            check=True,
            text=True,
            timeout=10,
        ).stdout
        if "not found" in found:
            raise RuntimeError("The window manager's libraries are missing on the host")
        for name in sorted(set(re.findall(r"=> (/\S+)", found))):
            library = Path(name)
            if not re.match(r"lib(c|m|dl|pthread)\.so", library.name) and desktop not in library.parents:
                yield library

    def scan(self):
        """Names, sizes and times of every selected file. A change builds a new image."""
        rows = []

        def add(path, name, info):
            if len(rows) >= MAX_ENTRIES:
                raise ValueError("This title has too many files")
            if stat.S_ISDIR(info.st_mode):
                rows.append([name, "d"])
            elif stat.S_ISLNK(info.st_mode):
                rows.append([name, "l", os.readlink(path)])
            elif stat.S_ISREG(info.st_mode):
                rows.append([name, "f", info.st_mode & 0o777, info.st_size, info.st_mtime_ns])
            else:
                raise ValueError("A title may only contain files, folders and links")

        for source, target in self.binds():
            # Library links in /usr/lib name a file. The image gets that file.
            info = source.stat()
            add(source, target, info)
            if not stat.S_ISDIR(info.st_mode):
                continue
            for folder, folders, files in os.walk(source):
                folders.sort()
                for name in sorted([*folders, *files]):
                    path = Path(folder) / name
                    add(path, f"{target}/{path.relative_to(source)}", path.lstat())
        return rows

    def stage(self, worker, vm, *, archive=None, volume=None, build=False, shaders=None):
        """Give a new VM its launch script, trusted roots and the owner's saves."""
        from tools import venus

        for source, name in (
            (ROOT / "tools/windows/title-guest.sh", "title-app"),
            (ROOT / "tools/launcher/openbox.xml", "openbox.xml"),
            (XWD, "xwd"),
        ):
            worker.write(vm, source, "/opt/venus/" + name)
        if self.internet:
            venus.install_roots(worker, vm)
        saved = Saves(self.id).current()
        if saved:
            # Only the guest's launch script ever opens this archive.
            worker.write(vm, saved, "/opt/venus/saves.tar.gz")
        worker.script(vm, PUBLISH, "stage title", f"{self.type} {self.instance}".strip())

    def collect(self, worker, vm):
        """Close the game, then keep an unopened archive of its own saves."""
        worker.script(
            vm,
            "cd /opt/venus\ntouch closing\n"
            "for i in $(seq 1 200); do test ! -e closed || exit 0; sleep .1; done",
            "close title",
            timeout=40,
        )
        script = f"SAVES='{' '.join(map(self.fill, self.kind.saves))}'\nLIMIT={MAX_SAVE >> 10}\n" + SAVE
        if worker.script(vm, script, "pack saves", timeout=100).strip() == "saved":
            Saves(self.id).replace(worker.read(vm, "/opt/venus/saved.tar.gz"))


class Saves:
    """The newest archive of one title and the one before it, private to this user."""

    def __init__(self, title, directory=None):
        self.folder = (directory or SAVES) / title

    def current(self):
        path = self.folder / "saves.tar.gz"
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise PermissionError("Expected this user's own saves")
        return path

    def replace(self, data):
        if not data.startswith(b"\x1f\x8b") or len(data) > MAX_SAVE:
            raise ValueError("The VM did not return usable saves")
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.folder.is_symlink() or self.folder.stat().st_mode & 0o077:
            raise PermissionError("The saves directory must be private")
        fd, name = tempfile.mkstemp(prefix=".new-", dir=self.folder)
        try:
            with os.fdopen(fd, "wb") as file:
                file.write(data)
                file.flush()
                os.fsync(file.fileno())
            current = self.folder / "saves.tar.gz"
            if current.exists():
                os.replace(current, self.folder / "previous.tar.gz")
            os.replace(name, current)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(name)


def forget(path):
    """Drop a file from the page cache. The GPU shares this memory on a unified system."""
    with contextlib.suppress(OSError), open(path, "rb") as file:
        os.posix_fadvise(file.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)


class Images:
    def __init__(self, directory):
        self.directory = directory

    def prepare(self, title):
        from tools.launcher.game_volume import Volume, locked

        if not title.installed:
            raise RuntimeError("Some of this title's files are missing on the host")
        folder = self.directory / title.id
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        if folder.is_symlink() or folder.stat().st_mode & 0o077:
            raise PermissionError("The prepared titles directory must be private")
        with locked(folder / "build.lock", fcntl.LOCK_EX):
            rows = title.scan()
            listing = [FORMAT, title.type, title.kind.writable, rows]
            name = hashlib.sha256(json.dumps(listing, separators=(",", ":")).encode()).hexdigest()
            if volume := Volume.open(folder / name):
                return volume
            self.clean(folder)
            self.build(title, rows, folder / name)
            volume = Volume.open(folder / name)
        if not volume:
            raise OSError("The prepared title did not pass its final check")
        return volume

    @staticmethod
    def clean(folder):
        """One image per title is enough. Keep an older one only while a VM maps it."""
        for old in folder.iterdir():
            if not old.is_dir() or old.is_symlink():
                continue
            if old.name.startswith("build-"):
                shutil.rmtree(old)
                continue
            with contextlib.suppress(OSError), (old / "lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                shutil.rmtree(old)

    @staticmethod
    def build(title, rows, final):
        # The library imports this module for its entries.
        from tools.launcher.game_volume import FSCK, MKFS, RESERVE, fingerprint
        from tools.launcher.library import write

        size = sum(row[3] for row in rows if row[1] == "f")
        if shutil.disk_usage(final.parent).free < size + RESERVE:
            raise OSError(f"Preparing this title needs {size + RESERVE >> 30} GiB of free disk space")
        inodes = len(rows) * 2 + 16384
        total = size + len(rows) * 4096 * 2 + inodes * 256 + size // 64 + title.kind.writable + (64 << 20)
        with tempfile.TemporaryDirectory(prefix="build-", dir=final.parent) as temp:
            image = Path(temp) / "volume.ext4"
            with image.open("xb") as file:
                file.truncate(-(-total >> 20) << 20)
            # Read-only binds in a private namespace compose the folder. This
            # needs no second copy of the game and cannot modify the first.
            binds = [item for s, t in title.binds() for item in ("--ro-bind", str(s), f"/image/{t}")]
            command = [
                *(BWRAP, "--unshare-user", "--unshare-pid", "--unshare-net", "--die-with-parent"),
                *("--ro-bind", "/usr", "/usr", "--ro-bind", "/etc", "/etc"),
                *("--symlink", "usr/lib", "/lib", "--symlink", "usr/bin", "/bin"),
                *("--symlink", "usr/sbin", "/sbin", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp"),
                *("--dir", "/image", *binds, "--bind", temp, "/out"),
                *(MKFS, "-q", "-F", "-t", "ext4", "-O", "^has_journal", "-m", "0", "-b", "4096"),
                *("-I", "256", "-N", str(inodes), "-E", "root_owner=0:0", "-L", "virtax-game"),
                *("-d", "/image", "/out/volume.ext4"),
            ]
            quiet = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "check": True}
            subprocess.run(command, timeout=3600, **quiet)
            if title.scan() != rows:
                raise ValueError("The game's files changed during preparation")
            subprocess.run([FSCK, "-fn", str(image)], stderr=subprocess.DEVNULL, timeout=1800, **quiet)
            with image.open("rb") as file:
                os.fsync(file.fileno())
            forget(image)
            for source, target in title.binds():
                for row in rows:
                    if row[1] == "f" and row[3] >= 1 << 20 and row[0].startswith(target + "/"):
                        forget(source / row[0][len(target) + 1 :])
            image.chmod(0o400)
            ready = Path(temp) / "ready"
            ready.mkdir(mode=0o700)
            os.replace(image, ready / image.name)
            (ready / "lock").touch(mode=0o600)
            # Volume checks the stamp of the shared image format.
            write(
                ready / "version.json",
                {"format": 1, "image": fingerprint((ready / image.name).stat())},
            )
            if final.exists():
                shutil.rmtree(final)
            os.replace(ready, final)


def available():
    from tools.launcher.game_volume import FSCK, MKFS

    return all(os.access(tool, os.X_OK) for tool in (MKFS, FSCK, BWRAP, XWD))


def main():
    """Prepare the configured titles before anybody plays. Play does this too if needed."""
    from tools import venus
    from tools.launcher.library import CONFIG, read, title_apps

    os.umask(0o077)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    apps = title_apps(read(CONFIG / "library.json", {}))
    chosen = sys.argv[1:] or [app.portable.id for app in apps.values()]
    for app in apps.values():
        if app.portable.id in chosen:
            logging.info("Preparing %s", app.name)
            with contextlib.closing(Images(venus.LAB / "titles").prepare(app.portable)) as volume:
                logging.info("Ready: %.1f GiB", volume.image.stat().st_blocks / (2 << 20))


if __name__ == "__main__":
    main()
