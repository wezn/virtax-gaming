"""Stage only host-selected game files, only into a new, offline player VM."""

import os
import stat
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path

# The game archive and extracted files coexist briefly on the 4 GiB guest disk.
MAX_BYTES = 512 << 20
MAX_FILES = 8192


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

    def pack(self, destination):
        root = self.executable.parent.resolve(strict=True)
        seen = set()
        total = 0

        def add(path):
            nonlocal total
            name = path.relative_to(root).as_posix()
            info = path.lstat()
            if not component(path.name) or path.resolve(strict=True) != path or info.st_dev != root_dev:
                raise ValueError("Hidden files, links and mounted directories cannot enter a game")
            if name.casefold() in seen or len(seen) >= MAX_FILES:
                raise ValueError("Duplicate game files or too many entries")
            seen.add(name.casefold())
            if stat.S_ISDIR(info.st_mode):
                if path.name == self.executable.name or len(path.relative_to(root).parts) > 32:
                    raise ValueError("Invalid game directory")
                children = sorted(path.iterdir())
                if not children:
                    # Files imply their parents. Also keep empty folders
                    # a game expects to write into on its first launch.
                    member = tarfile.TarInfo(name)
                    member.type = tarfile.DIRTYPE
                    member.mode = 0o755
                    archive.addfile(member)
                for child in children:
                    add(child)
                return
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Use regular, unlinked game files")
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as src:
                opened = os.fstat(src.fileno())
                if not os.path.samestat(info, opened):
                    raise ValueError("A game file changed during preparation")
                if path == root / self.executable.name:
                    if src.read(2) != b"MZ":
                        raise ValueError("Expected a Windows executable")
                    src.seek(0)
                total += opened.st_size
                if total > MAX_BYTES:
                    raise ValueError("The portable game exceeds 512 MiB")
                member = tarfile.TarInfo(name)
                member.size = opened.st_size
                member.mode = 0o644
                archive.addfile(member, src)

        root_dev = root.stat().st_dev
        with tarfile.open(destination, "w") as archive:
            for chosen in (self.executable.name, *self.include):
                add(root / chosen)

    def stage(self, worker, vm, *, archive=None, build=False, shaders=None):
        if archive is None:
            with tempfile.TemporaryDirectory(dir=worker.home) as tmp:
                local = Path(tmp) / "game.tar"
                self.pack(local)
                return self.stage(worker, vm, archive=local, build=build, shaders=shaders)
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
            """cd /opt/venus
tar --no-same-owner -xf portable.tar -C launch
rm portable.tar
test -f "launch/$1"
printf '%s' "$1" > name
mv name portable""",
            "stage portable game",
            self.executable.name,
        )
