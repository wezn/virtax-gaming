"""Stage only host-selected game files, only into a new, offline player VM."""

import os
import stat
import tarfile
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

# Without a game volume, the archive and the extracted files coexist briefly on
# the 4 GiB guest disk. See game_volume.py for the limits of larger games.
MAX_BYTES = 512 << 20
MAX_FILES = 8192

UNPACK = """tar --no-same-owner -xf portable.tar -C launch
rm portable.tar
"""
# The VMM maps the game volume privately. This VM can change its files freely.
# A mount made here would be invisible to the game, which has its own namespace.
ATTACH = """mountpoint -q /data
rmdir launch
ln -s /data/game launch
"""
PUBLISH = """test -f "launch/$1"
printf '%s' "$1" > name
mv name portable"""


def component(value):
    return (
        isinstance(value, str)
        and value.isprintable()
        and 0 < len(value) <= 200
        and not value.startswith(".")
        and not value.endswith((".", " "))
        and not any(c in value for c in '/\\:*?"<>|')
    )


@dataclass(frozen=True)
class Portable:
    executable: Path
    include: tuple
    shader_cache: bool = False

    @property
    def installed(self):
        exe = self.executable
        return (
            exe.is_file()
            and not exe.is_symlink()
            and all((exe.parent / file).exists() for file in self.include)
        )

    @classmethod
    def parse(cls, entry):
        path = entry.get("exe")
        include = entry.get("include", [])
        if (
            not isinstance(path, str)
            or not (exe := Path(path)).is_absolute()
            or exe.suffix.lower() != ".exe"
            or not component(exe.name)
        ):
            raise ValueError("Expected an absolute path to a portable Windows .exe")
        if not isinstance(include, list) or not all(component(name) for name in include):
            raise ValueError("Include only named files or folders next to the game")
        cache = entry.get("shader_cache", False)
        if type(cache) is not bool:
            raise ValueError("Set shader_cache to true or false")
        return cls(exe, tuple(include), cache)

    def entries(self, *, max_bytes=None, max_files=None):
        """Yield (path, name, stat) for each selected file and empty folder.

        Only names chosen by the host can appear. The walk reads metadata,
        so it is also the check that a prepared copy is still current.
        """
        max_bytes = MAX_BYTES if max_bytes is None else max_bytes
        max_files = MAX_FILES if max_files is None else max_files
        root = self.executable.parent.resolve(strict=True)
        root_dev = root.stat().st_dev
        seen = set()
        total = 0

        def walk(path):
            nonlocal total
            name = path.relative_to(root).as_posix()
            info = path.lstat()
            if not component(path.name) or path.resolve(strict=True) != path or info.st_dev != root_dev:
                raise ValueError("Hidden files, links and mounted directories cannot enter a game")
            if name.casefold() in seen or len(seen) >= max_files:
                raise ValueError("Duplicate game files or too many entries")
            seen.add(name.casefold())
            if stat.S_ISDIR(info.st_mode):
                if path.name == self.executable.name or len(path.relative_to(root).parts) > 32:
                    raise ValueError("Invalid game directory")
                children = sorted(path.iterdir())
                if not children:
                    # Files imply their parents. Also keep empty folders
                    # a game expects to write into on its first launch.
                    yield path, name, info
                for child in children:
                    yield from walk(child)
                return
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Use regular, unlinked game files")
            total += info.st_size
            if total > max_bytes:
                raise ValueError(f"The portable game exceeds {max_bytes >> 20} MiB")
            yield path, name, info

        for chosen in (self.executable.name, *self.include):
            yield from walk(root / chosen)

    @contextmanager
    def reading(self, path, info):
        """Open exactly the inspected file. Fail if it changes while being copied."""
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as source:
            opened = os.fstat(source.fileno())
            if not os.path.samestat(info, opened) or opened.st_size != info.st_size:
                raise ValueError("A game file changed during preparation")
            if path.name == self.executable.name and path.parent == self.executable.parent.resolve():
                if source.read(2) != b"MZ":
                    raise ValueError("Expected a Windows executable")
                source.seek(0)
            yield source
            after = os.fstat(source.fileno())
            if (after.st_size, after.st_mtime_ns) != (info.st_size, info.st_mtime_ns):
                raise ValueError("A game file changed during preparation")

    def pack(self, destination):
        with tarfile.open(destination, "w") as archive:
            for path, name, info in self.entries():
                member = tarfile.TarInfo(name)
                if stat.S_ISDIR(info.st_mode):
                    member.type = tarfile.DIRTYPE
                    member.mode = 0o755
                    archive.addfile(member)
                    continue
                member.size = info.st_size
                member.mode = 0o644
                with self.reading(path, info) as source:
                    archive.addfile(member, source)

    def stage(self, worker, vm, *, archive=None, volume=None, build=False, shaders=None):
        if archive is None and volume is None:
            with tempfile.TemporaryDirectory(dir=worker.home) as tmp:
                local = Path(tmp) / "game.tar"
                self.pack(local)
                return self.stage(worker, vm, archive=local, build=build, shaders=shaders)
        if volume is None:
            worker.write(vm, archive, "/opt/venus/portable.tar")
        # The guest waits for the final atomic rename of "portable". Never
        # open a player connection while preparing a game's shader cache.
        if build or shaders:
            worker.script(
                vm,
                "cd /opt/venus\nmkdir -m 700 prefix/drive_c/GameShaders\ntouch use-shaders"
                + (" build-shaders" if build else ""),
                "prepare shader directory",
            )
            if shaders:
                shaders.stage(worker, vm)
        worker.script(
            vm,
            "cd /opt/venus\n" + (UNPACK if volume is None else ATTACH) + PUBLISH,
            "stage portable game",
            self.executable.name,
        )
