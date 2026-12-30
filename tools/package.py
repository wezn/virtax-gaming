"""Make an architecture-specific runtime release from an explicit list of application assets."""

import argparse
import gzip
import hashlib
import io
import json
import platform
import subprocess
import sys
import tarfile
import tomllib
from pathlib import Path

from serve.game import ASSETS, ROOT
from serve.starter import sources
from tools import wheels
from tools.stage import PIN

ARCHIVE_ROOT = "virtax-gaming"


def files(root):
    for name in (
        "pyproject.toml",
        "uv.lock",
        "deploy/Caddyfile",
        "deploy/studio.toml",
        "deploy/play-this-moment.service.in",
        "deploy/install.py",
        "deploy/launcher.py",
        "tools/__init__.py",
        "tools/stage.py",
        "tools/window_stage.py",
        "tools/window_test.py",
        "tools/window_report.py",
        "sdk/window.c",
        "sdk/web.py",
        "examples/bankshot/main.py",
        "examples/bankshot/art.py",
        "examples/bankshot/table.py",
        "examples/beacon-bay/index.html",
        "examples/beacon-bay/board.js",
        "examples/beacon-bay/art.js",
        "examples/beacon-bay/game.js",
        "tools/prove.py",
        "docs/operations.md",
        "docs/backup.md",
        "docs/deploy.md",
        "docs/replay.md",
        "docs/setup.md",
        "docs/stream.md",
        "docs/windows.md",
        "docs/evidence/windows/frameworks.json",
        "sdk/README.md",
        *sources(),
        "docs/credits.md",
    ):
        yield root / name
    tracked = subprocess.check_output(
        ["git", "ls-files", "-z", "--", "serve", "web", "tools/window_fixtures"], cwd=root, text=True
    )
    for name in tracked.split("\0"):
        item = root / name
        if item.is_relative_to(root / "tools/window_fixtures"):
            yield item
        elif (item.parent == root / "serve" and item.suffix == ".py") or (
            item.is_relative_to(root / "web")
            and (item.suffix in (".html", ".svg", ".css", ".js", ".woff2") or name.endswith("-LICENSE.txt"))
        ):
            yield item
    for name in (*ASSETS, "gate.so"):
        yield root / ".build/game" / name
    for name in ("game", "board.frag", "moment.json"):
        yield root / ".build/startrail" / name


def source_revision():
    clean = not subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT)
    return (
        subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
        if clean
        else "development"
    )


def pack(out, *, with_wheels=False, cache=wheels.CACHE, download=True):
    source = {}
    for path in files(ROOT):
        if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(ROOT):
            raise ValueError(f"Missing or invalid release file: {path.name}")
        source[path.relative_to(ROOT).as_posix()] = path.read_bytes()
    version = tomllib.loads(source["pyproject.toml"].decode())["project"]["version"]
    if with_wheels:
        source.update(wheels.bundle(source["uv.lock"], cache, download))
    meta = {
        "format": "moment.release/v1",
        "version": version,
        "architecture": platform.machine(),
        "worker": PIN,
        "revision": source_revision(),
        "files": {name: hashlib.sha256(raw).hexdigest() for name, raw in source.items()},
    }
    if with_wheels:
        meta["wheel_python"] = f"{sys.version_info.major}.{sys.version_info.minor}"
    manifest = (json.dumps(meta, sort_keys=True, indent=2) + "\n").encode()
    source["release.json"] = manifest
    release = version + "-" + hashlib.sha256(manifest).hexdigest()[:12]
    if with_wheels:
        release += "-offline-py" + meta["wheel_python"].replace(".", "")
    out.mkdir(parents=True, exist_ok=True)
    target = out / f"{ARCHIVE_ROOT}-{release}-linux-{platform.machine()}.tar.gz"
    with (
        target.open("wb") as dest,
        gzip.GzipFile(fileobj=dest, filename="", mode="wb", mtime=0) as compressed,
        tarfile.open(fileobj=compressed, mode="w|") as archive,
    ):
        for name, raw in sorted(source.items()):
            info = tarfile.TarInfo(f"{ARCHIVE_ROOT}/{name}")
            info.size = len(raw)
            info.mode = (
                0o755
                if name in ("deploy/launcher.py", ".build/game/quay", ".build/startrail/game")
                else 0o644
            )
            archive.addfile(info, io.BytesIO(raw))
    checksum = hashlib.sha256(target.read_bytes()).hexdigest()
    target.with_name(target.name + ".sha256").write_text(f"{checksum}  {target.name}\n")
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / ".build/releases")
    parser.add_argument(
        "--with-wheels", action="store_true", help="Bundle the locked runtime wheels for this host"
    )
    parser.add_argument("--wheel-cache", type=Path, default=wheels.CACHE)
    parser.add_argument(
        "--no-download", action="store_true", help="Only use previously verified local wheels"
    )
    args = parser.parse_args()
    if args.no_download and not args.with_wheels:
        parser.error("--no-download requires --with-wheels")
    try:
        print(
            pack(
                args.out,
                with_wheels=args.with_wheels,
                cache=args.wheel_cache,
                download=not args.no_download,
            )
        )
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit("package: " + str(exc))
