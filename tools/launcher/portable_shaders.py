"""Optional DXVK startup shaders from an unattended, disposable Windows VM.

Only a builder which has never accepted input can populate this cache. A
player always receives a new disk and the original, host-selected assets.
"""

import hashlib
import json
import os
import re
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

GUEST = "/opt/venus/prefix/drive_c/GameShaders"
MAX_PAIR = 32 << 20
EXTENSIONS = ("bin", "lut")
READY = """cd /opt/venus
for i in $(seq 1 750); do
    if test -f game-shaders-ready; then
        find prefix/drive_c/GameShaders -maxdepth 1 -type f -links 1 -printf '%f %s\\n'
        exit 0
    fi
    if test -e failed; then exit 0; fi
    sleep .1
done"""


def names(files):
    """Accept one matching DXVK pair, never paths or a guest-created archive."""
    if len(files) != 2:
        return None
    first, second = sorted(files)
    stem = first.split(".")[0]
    if not re.fullmatch("[0-9a-f]{16}", stem):
        return None
    if (first, second) != tuple(f"{stem}.dxvk.{suffix}" for suffix in EXTENSIONS):
        return None
    sizes = files[first], files[second]
    if sizes[0] < 1 or sizes[1] <= 11 or sum(sizes) > MAX_PAIR:
        return None
    return first, second


@dataclass(frozen=True)
class Shaders:
    files: dict[str, bytes]

    @classmethod
    def collect(cls, worker, vm):
        # The guest has closed Wine and all its clients before reporting
        # file sizes. Do not import partial files from a running program.
        report = worker.script(vm, READY, "preload Windows shaders", timeout=85)
        files = {}
        for line in report.splitlines():
            match = re.fullmatch(r"([0-9a-f]{16}\.dxvk\.(?:bin|lut)) ([0-9]{1,9})", line)
            if not match or match[1] in files:
                return None
            files[match[1]] = int(match[2])
        if pair := names(files):
            data = {name: worker.read(vm, f"{GUEST}/{name}") for name in pair}
            if all(len(data[n]) == files[n] for n in pair) and data[pair[1]].startswith(b"DXVK"):
                return cls(data)
        return None

    def stage(self, worker, vm):
        with tempfile.TemporaryDirectory(dir=worker.home) as folder:
            for name, payload in self.files.items():
                path = Path(folder) / name
                path.write_bytes(payload)
                worker.write(vm, path, f"{GUEST}/{name}")


class ShaderCache:
    """Keep a single atomic pair per configured executable. Never extract the archive."""

    @staticmethod
    def location(directory, program):
        key = hashlib.sha256(os.fsencode(program.executable)).hexdigest()
        return directory / (key + ".zip")

    def __init__(self, directory, program, game_tar, version):
        self.path = self.location(directory, program)
        # The tar has a deterministic order and contains the chosen .exe
        # and assets. New game files, runtime or driver invalidate the pair.
        with game_tar.open("rb") as archive:
            digest = hashlib.file_digest(archive, "sha256")
        digest.update(json.dumps(version, sort_keys=True).encode())
        self.tag = digest.hexdigest().encode("ascii")

    def load(self):
        directory = self.path.parent
        try:
            if (
                directory.is_symlink()
                or directory.stat().st_mode & 0o077
                or self.path.is_symlink()
                or not self.path.is_file()
                or self.path.stat().st_size > MAX_PAIR + 4096
            ):
                return None
            with zipfile.ZipFile(self.path) as saved:
                items = saved.infolist()
                if (
                    saved.comment != self.tag
                    or len(items) != 2
                    or any(i.compress_type != zipfile.ZIP_STORED or i.flag_bits for i in items)
                ):
                    return None
                if pair := names({i.filename: i.file_size for i in items}):
                    data = {name: saved.read(name) for name in pair}
                    if data[pair[1]].startswith(b"DXVK"):
                        return Shaders(data)
        except (OSError, ValueError, zipfile.BadZipFile, NotImplementedError):
            pass
        return None

    def save(self, shaders):
        directory = self.path.parent
        directory.mkdir(mode=0o700, exist_ok=True)
        if directory.is_symlink() or directory.stat().st_mode & 0o077:
            raise PermissionError("A private shader directory is required")
        with tempfile.TemporaryDirectory(dir=directory) as tmp:
            path = Path(tmp) / "pair.zip"
            with zipfile.ZipFile(path, "x") as saved:
                saved.comment = self.tag
                for name, data in shaders.files.items():
                    saved.writestr(name, data)
            path.chmod(0o600)
            os.replace(path, self.path)
