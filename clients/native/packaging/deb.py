"""Write a Debian package for Ubuntu 24.04. The same inputs always give the same bytes.

Run it in the pinned container with clients/native/packaging/build-deb.sh.
"""

import argparse
import gzip
import hashlib
import io
import lzma
import os
import platform
import py_compile
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

from .payload import ROOT, VERSION, collect, vendor

NAME = "virtax-gaming-desktop"
APP = "io.github.wezn.VirtaxGaming"
PREFIX = f"usr/lib/{NAME}"
LINUX = Path(__file__).parent / "linux"
ARCHITECTURE = {"aarch64": "arm64", "x86_64": "amd64"}
DEPENDS = (
    "python3 (>= 3.12), python3 (<< 3.13), libavcodec60 | libavcodec-extra60, libavutil58, "
    "libswscale7, libsdl2-2.0-0 (>= 2.0.18), libopus0, libgl1, xdg-utils, fontconfig, pkexec"
)
RECOMMENDS = "libsecret-1-0, gnome-keyring | kwalletmanager, fonts-noto-cjk"
LAUNCHER = f"""#!/bin/sh
exec /usr/bin/python3 -I /{PREFIX}/run.py "$@"
"""
# Started as root by pkexec from the app's menu entry. It takes no arguments.
REMOVE = f"""#!/bin/sh
export DEBIAN_FRONTEND=noninteractive
exec /usr/bin/apt-get -q -y -o DPkg::Lock::Timeout=60 remove {NAME}
"""


def compile_library(target, source=ROOT / "clients/native"):
    libraries = ["libavcodec", "libavutil", "libswscale", "sdl2", "opus"]
    flags = subprocess.check_output(["pkg-config", "--cflags", "--libs", *libraries], text=True).split()
    command = [
        *("cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-O2", "-shared", "-fPIC", "-s"),
        *("-fstack-protector-strong", "-D_FORTIFY_SOURCE=2", f"-ffile-prefix-map={source}=."),
        *("-Wl,-z,defs", "-Wl,-z,relro", "-Wl,-z,now", "-Wl,--build-id=none", "-Wl,--as-needed"),
        *("media.c", "present.c", "sound.c", "surface.c", *flags, "-lm", "-o", str(target)),
    ]
    subprocess.check_call(command, cwd=source)


def icons(tree):
    from PIL import Image

    sys.path.insert(0, str(ROOT))
    from clients.native.desktop.ui import icon

    for size in (48, 64, 128, 256, 512):
        folder = tree / f"usr/share/icons/hicolor/{size}x{size}/apps"
        folder.mkdir(parents=True)
        # Draw once and reduce, so that every size comes from the same shape.
        icon(512).resize((size, size), Image.Resampling.LANCZOS).save(folder / f"{APP}.png")


def stage(tree, epoch, cache):
    prefix = tree / PREFIX
    collect(prefix)
    versions = vendor(prefix / "vendor", cache)
    shutil.copyfile(Path(__file__).parent / "run.py", prefix / "run.py")
    library = prefix / "clients/native/.build/media.so"
    library.parent.mkdir()
    compile_library(library)
    # The installed folder is read-only, so ship the bytecode. Hash-based files
    # hold no timestamps, and dpkg already guards the sources.
    for path in sorted(prefix.rglob("*.py")):
        mode = py_compile.PycInvalidationMode.UNCHECKED_HASH
        py_compile.compile(
            path, dfile="/" + str(path.relative_to(tree)), doraise=True, invalidation_mode=mode
        )
    for path, script in ((tree / f"usr/bin/{NAME}", LAUNCHER), (prefix / "bin/remove", REMOVE)):
        path.parent.mkdir()
        path.write_text(script)
        path.chmod(0o755)
    day = time.strftime("%Y-%m-%d", time.gmtime(epoch))
    for source, folder in (
        (f"{APP}.desktop", "usr/share/applications"),
        (f"{APP}.metainfo.xml", "usr/share/metainfo"),
        (f"{APP}.policy", "usr/share/polkit-1/actions"),
    ):
        (tree / folder).mkdir(parents=True)
        text = (LINUX / source).read_text().replace("@VERSION@", VERSION).replace("@DATE@", day)
        (tree / folder / source).write_text(text)
    icons(tree)
    documents = tree / f"usr/share/doc/{NAME}"
    documents.mkdir(parents=True)
    parts = "\n".join(f"  {name} {version}" for name, version in versions.items())
    (documents / "copyright").write_text(
        "Virtax Gaming, https://github.com/wezn/virtax-gaming\n"
        + (ROOT / "NOTICE").read_text()
        + f"\nLicensed under Apache-2.0. See /{PREFIX}/LICENSE and /usr/share/common-licenses/Apache-2.0.\n\n"
        f"Unmodified Python packages in /{PREFIX}/vendor keep their own licenses in their\n"
        f".dist-info folders:\n{parts}\n\n"
        f"Manrope and Space Grotesk use the SIL Open Font License 1.1, in /{PREFIX}/web/fonts.\n"
    )
    return versions


def archive(tree, epoch, names=None):
    """A tar with fixed owners, times, modes and order."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.GNU_FORMAT) as tar:
        paths = [tree, *sorted(tree.rglob("*"))] if names is None else [tree / n for n in names]
        for path in paths:
            relative = path.relative_to(tree)
            info = tarfile.TarInfo("./" if path == tree else f"./{relative}")
            info.mtime, info.uname, info.gname = epoch, "root", "root"
            if path.is_dir():
                info.type, info.mode = tarfile.DIRTYPE, 0o755
                tar.addfile(info)
            else:
                info.size = path.stat().st_size
                info.mode = 0o755 if path.stat().st_mode & 0o100 and path.parent.name == "bin" else 0o644
                with path.open("rb") as file:
                    tar.addfile(info, file)
    return buffer.getvalue()


def build(out, epoch, cache):
    architecture = ARCHITECTURE[platform.machine()]
    with tempfile.TemporaryDirectory() as folder:
        tree, meta = Path(folder, "data"), Path(folder, "control")
        tree.mkdir()
        meta.mkdir()
        versions = stage(tree, epoch, cache)
        files = [p for p in sorted(tree.rglob("*")) if p.is_file()]
        size = sum(-(-p.stat().st_size // 1024) for p in files)
        (meta / "control").write_text(
            f"Package: {NAME}\nVersion: {VERSION}\nArchitecture: {architecture}\n"
            "Maintainer: Virtax Gaming contributors <noreply@github.com>\n"
            f"Installed-Size: {size}\nDepends: {DEPENDS}\nRecommends: {RECOMMENDS}\n"
            "Section: games\nPriority: optional\n"
            "Homepage: https://github.com/wezn/virtax-gaming\n"
            "Description: experimental viewer for a Virtax Gaming library\n"
            " Sign in with your browser, choose a game that was shared with you and\n"
            " resume it on your next visit. An invitation to a library is required.\n"
        )
        sums = "".join(f"{hashlib.md5(p.read_bytes()).hexdigest()}  {p.relative_to(tree)}\n" for p in files)
        (meta / "md5sums").write_text(sums)
        control = gzip.compress(archive(meta, epoch, ["control", "md5sums"]), 9, mtime=0)
        data = lzma.compress(archive(tree, epoch), preset=6)
    out.mkdir(parents=True, exist_ok=True)
    package = out / f"{NAME}_{VERSION}_{architecture}.deb"
    with package.open("wb") as file:
        file.write(b"!<arch>\n")
        for name, content in (
            ("debian-binary", b"2.0\n"),
            ("control.tar.gz", control),
            ("data.tar.xz", data),
        ):
            header = f"{name:<16}{epoch:<12}{0:<6}{0:<6}{'100644':<8}{len(content):<10}`\n"
            file.write(header.encode() + content + b"\n" * (len(content) % 2))
    return package, versions


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    parser.add_argument("--cache", type=Path, default=ROOT / ".build/desktop-wheels")
    options = parser.parse_args()
    epoch = int(os.environ["SOURCE_DATE_EPOCH"])
    package, versions = build(options.out, epoch, options.cache)
    print(hashlib.sha256(package.read_bytes()).hexdigest(), package.name)
    print(" ".join(f"{name}={version}" for name, version in versions.items()))


if __name__ == "__main__":
    main()
