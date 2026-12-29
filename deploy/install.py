#!/usr/bin/python3
"""Install a verified release under a private, dedicated directory. Never starts or enables a service."""

import argparse
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

from launcher import activate, change_lock, profile, verify


def environment(target, offline):
    uv = shutil.which("uv")
    if not uv:
        raise RuntimeError("Install uv to create the release environment")
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("UV_", "PYTHON")) and key != "VIRTUAL_ENV"
    }

    def run(*args):
        subprocess.run([uv, "--no-config", *args], cwd=target, env=env, check=True)

    pins = target / "wheelhouse/requirements.txt"
    if pins.is_file():
        flags = ["--offline", "--no-cache", "--no-python-downloads"]
        run("venv", *flags, "--python", sys.executable, ".venv")
        python = target / ".venv/bin/python"
        run(
            "pip",
            "install",
            *flags,
            "--python",
            python,
            "--no-build",
            "--no-index",
            "--find-links",
            pins.parent,
            "--require-hashes",
            "-r",
            pins,
        )
        run("pip", "check", *flags, "--python", python)
    else:
        run(
            "sync",
            "--frozen",
            "--no-dev",
            "--no-build",
            "--no-python-downloads",
            "--python",
            sys.executable,
            *(["--offline"] if offline else []),
        )


def install(source, root, config, offline):
    if (
        not root.is_absolute()
        or root.is_symlink()
        or not re.fullmatch(r"/[A-Za-z0-9./_@+-]+", str(root))
        or root != root.resolve()
        or root in (Path.home(), Path("/"))
    ):
        raise ValueError("Use a dedicated absolute installation path without spaces or symlinks")
    tag = verify(source)
    if root.exists() and (root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077):
        raise ValueError("The installation directory must be owned and private (mode 0700)")
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    if any(root.iterdir()) and not (root / ".ptm-install").is_file():
        raise ValueError("Choose an empty directory for a new installation")
    (root / ".ptm-install").touch(mode=0o600)
    with change_lock(root):
        state = root / "state"
        state.mkdir(mode=0o700, exist_ok=True)
        if state.is_symlink() or state.stat().st_uid != os.getuid() or state.stat().st_mode & 0o077:
            raise ValueError("Expected a private state directory")
        key = state / "metrics.key"
        if not key.exists():
            with key.open("x") as f:
                f.write(secrets.token_urlsafe(32))
        settings = root / "studio.toml"
        if not settings.exists():
            config = config or (source / "deploy/studio.toml")
            profile(config)
            settings.write_bytes(config.read_bytes())
        elif config and settings.read_bytes() != config.read_bytes():
            raise ValueError("The existing studio.toml is preserved. Edit it directly to reconfigure.")
        releases = root / "releases"
        releases.mkdir(mode=0o700, exist_ok=True)
        target = releases / tag
        existed = target.exists()
        if not existed:
            target.mkdir(mode=0o700)
        try:
            if not existed:
                for name in ["release.json", *json.loads((source / "release.json").read_text())["files"]]:
                    path = target / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source / name, path)
                    path.chmod(
                        0o700
                        if name in ("deploy/launcher.py", ".build/game/quay", ".build/startrail/game")
                        else 0o600
                    )
                if verify(target) != tag:
                    raise ValueError("Release changed during installation")
                environment(target, offline)
            activate(root, target)
        except BaseException:
            if not existed and (root / "current").resolve() != target:
                shutil.rmtree(target)
            raise
        unit = root / "play-this-moment.service"
        print(f"Run {root}/ptm start or install the user service at {unit}")


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--config", type=Path)
    parser.add_argument(
        "--offline", action="store_true", help="Use embedded wheels or require a warm local uv cache"
    )
    args = parser.parse_args()
    try:
        install(Path(__file__).resolve().parents[1], args.root, args.config, args.offline)
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        sys.exit("install: " + str(exc))
