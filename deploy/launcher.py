#!/usr/bin/python3
"""Installed ptm entry point. One stable state directory, explicit release activation."""

import contextlib
import fcntl
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
import tomllib
from pathlib import Path

PORT_MODES = {
    "lobby",
    "lobby-qr",
    "list-room",
    "hide-room",
    "close-lobby",
    "link",
    "wall",
    "share",
    "pass",
    "pause",
    "resume",
    "rotate",
    "auto-results",
    "save-end",
    "save-start",
    "save-check",
    "use-start",
    "rekey",
    "status",
    "games",
    "staged",
    "stage-game",
    "unstage-game",
    "switch-game",
    "health",
    "check-viewer",
    "metrics",
    "stop",
    "suspend",
    "review",
}
OPTIONS = {
    "port",
    "viewer_port",
    "minutes",
    "seats",
    "queue",
    "turn_seconds",
    "ready_seconds",
    "max_per_ip",
    "library_gib",
    "reserve_gib",
}
STRINGS = {"backend", "game", "viewer_url", "worker_home", "mesa_dir", "image"}
MANAGEMENT = {
    "start": "Start the configured studio in the foreground",
    "preflight": "Verify this release, configuration and listener ports before starting",
    "version": "Verify the installed files and show the active release ID",
    "rollback": "Switch to the previous verified release while the studio is stopped",
}


def verify(release):
    raw = (release / "release.json").read_bytes()
    meta = json.loads(raw)
    if meta.get("format") != "moment.release/v1" or meta["architecture"] != platform.machine():
        raise ValueError("Choose a release matching this Linux architecture")
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", meta["version"]):
        raise ValueError("Invalid release version")
    embedded = {name for name in meta["files"] if name.startswith("wheelhouse/")}
    if embedded or "wheel_python" in meta:
        if meta.get("wheel_python") != f"{sys.version_info.major}.{sys.version_info.minor}":
            raise ValueError("Choose an offline release matching the system Python minor version")
        if (
            "wheelhouse/requirements.txt" not in embedded
            or len(embedded) < 2
            or any(
                not re.fullmatch(r"wheelhouse/[\w.+-]+\.whl", name)
                for name in embedded - {"wheelhouse/requirements.txt"}
            )
        ):
            raise ValueError("Invalid offline wheel list")
    for folder in ("web", "serve", "tools", ".build", "wheelhouse"):
        if (release / folder).is_symlink():
            raise ValueError(f"Unexpected symlink at {folder}")
        for path in (release / folder).rglob("*"):
            if path.is_symlink() or (
                not path.is_dir() and path.relative_to(release).as_posix() not in meta["files"]
            ):
                raise ValueError(f"Unexpected file in {folder}")
    for name, expected in meta["files"].items():
        path = release / name
        if (
            not path.is_file()
            or path.is_symlink()
            or not path.resolve().is_relative_to(release)
            or Path(name).is_absolute()
            or ".." in Path(name).parts
            or (
                name in (".build/game/quay", ".build/startrail/game", "deploy/launcher.py")
                and not os.access(path, os.X_OK)
            )
            or hashlib.sha256(path.read_bytes()).hexdigest() != expected
        ):
            raise ValueError(f"Release verification failed for {name}")
    return meta["version"] + "-" + hashlib.sha256(raw).hexdigest()[:12]


def profile(path):
    cfg = tomllib.loads(path.read_text())
    # Existing installations start queued turns immediately.
    cfg.setdefault("ready_seconds", 0)
    if set(cfg) - {"extra_games"} != (OPTIONS | STRINGS | {"recover"}):
        raise ValueError("Expected exactly the keys listed in deploy/studio.toml")
    if (
        any(type(cfg[key]) is not int for key in OPTIONS)
        or any(not isinstance(cfg[key], str) for key in STRINGS)
        or type(cfg["recover"]) is not bool
        or not isinstance(cfg.get("extra_games", []), list)
        or any(
            not isinstance(game, str) or not Path(game).expanduser().is_absolute()
            for game in cfg.get("extra_games", [])
        )
        or cfg["backend"] not in ("gpu", "preview")
        or (
            cfg["game"] not in ("neon-quay", "startrail")
            and not Path(cfg["game"]).expanduser().is_absolute()
        )
        or not all(Path(cfg[k]).expanduser().is_absolute() for k in ("worker_home", "mesa_dir"))
    ):
        raise ValueError("Invalid studio settings or non-absolute game or worker path")
    return cfg


@contextlib.contextmanager
def change_lock(root):
    with (root / "activation.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("Suspend the studio or stop its service before switching releases.") from exc
        yield


def invoke(root, release, args):
    cmd, *tail = args
    state = root / "state"
    env = {
        key: value for key, value in os.environ.items() if not key.startswith(("PYTHON", "PTM_", "VIRTAX_"))
    }
    if cmd in ("--help", "-h"):
        env.update(
            PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1", PTM_INSTALLED_HELP=json.dumps(MANAGEMENT)
        )
        return [str(release / ".venv/bin/python"), "-m", "serve", "--help"], env
    cfg = profile(root / "studio.toml")
    env.update(
        PYTHONNOUSERSITE="1",
        PYTHONDONTWRITEBYTECODE="1",
        PTM_CALLER_DIR=os.getcwd(),
        PTM_STATE_DIR=str(state),
        PTM_LIBRARY_GIB=str(cfg["library_gib"]),
        PTM_RESERVE_GIB=str(cfg["reserve_gib"]),
        VIRTAX_HOME=str(Path(cfg["worker_home"]).expanduser()),
        VIRTAX_MESA=str(Path(cfg["mesa_dir"]).expanduser()),
        VIRTAX_IMAGE=cfg["image"],
    )
    if cmd in ("start", "preflight"):
        if tail:
            raise ValueError("Configure your service in studio.toml")
        gpu = cfg["backend"] == "gpu"
        flags = ["run" if gpu else "preview", "--metrics-key-file", str(state / "metrics.key")]
        if cmd == "preflight":
            flags.append("--check-config")
        if gpu and cfg["recover"]:
            flags.append("--recover")
        if cfg["game"] != "neon-quay":
            target = (
                release / ".build/startrail"
                if cfg["game"] == "startrail"
                else Path(cfg["game"]).expanduser()
            )
            flags.extend(("--game", str(target)))
        for game in cfg.get("extra_games", []):
            flags.extend(("--also-game", str(Path(game).expanduser())))
        for key in sorted(OPTIONS - {"library_gib", "reserve_gib"}):
            flags.extend(("--" + key.replace("_", "-"), str(cfg[key])))
        if cfg["viewer_url"]:
            flags.extend(("--viewer-url", cfg["viewer_url"]))
    elif cmd == "vm-games":
        raise ValueError("Run ./ptm vm-games from the source checkout on a prepared GPU host.")
    elif cmd in ("run", "play", "preview"):
        raise ValueError("Use ptm start with studio.toml in an installed release")
    else:
        flags = list(args)
        if cmd == "prove":
            # The release tree is immutable. Proof output must survive upgrades.
            flags[1:1] = ["--out", str(state / "proof")]
        if cmd == "doctor":
            flags[1:1] = ["--seats", str(cfg["seats"])]
        if cmd in PORT_MODES and not any(t == "--port" or t.startswith("--port=") for t in tail):
            flags.extend(("--port", str(cfg["port"])))
    return [str(release / ".venv/bin/python"), "-m", "serve", *flags], env


def check(root, release):
    if verify(release) != release.name:
        raise ValueError("Release identity mismatch")
    command, env = invoke(root, release, ["preflight"])
    subprocess.run(command, cwd=release, env=env, check=True)


def link(root, name, target):
    new = root / ("." + name + ".next")
    new.unlink(missing_ok=True)
    new.symlink_to(target)
    new.replace(root / name)


def activate(root, release):
    if (
        not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+-[a-f0-9]{12}", release.name)
        or release.parent != root / "releases"
    ):
        raise ValueError("Select a release inside this installation")
    check(root, release)
    service = (release / "deploy/play-this-moment.service.in").read_text().replace("@ROOT@", str(root))
    unit = release / "play-this-moment.service"
    tmp = unit.with_suffix(".next")
    tmp.write_text(service)
    tmp.replace(unit)
    current = root / "current"
    if current.is_symlink() and current.resolve() != release:
        link(root, "previous", current.readlink())
    link(root, "ptm", "current/deploy/launcher.py")
    link(root, unit.name, "current/" + unit.name)
    link(root, "current", release.relative_to(root))
    print(f"Active release {release.name}")


def main():
    os.umask(0o077)
    release = Path(__file__).resolve().parents[1]
    root = release.parents[1]
    if release.parent.name != "releases":
        raise ValueError("Run the installed ptm entry point")
    args = sys.argv[1:] or ["--help"]
    command = args[0]
    if command in MANAGEMENT and len(args) > 1:
        if len(args) == 2 and args[1] in ("-h", "--help"):
            print(f"usage: ptm {command}\n\n{MANAGEMENT[command]}.")
            return
        raise ValueError(f"ptm {command} takes no arguments. Use ptm {command} --help.")
    if command == "rollback":
        with change_lock(root):
            previous = (root / "previous").resolve()
            if not previous.is_dir():
                raise RuntimeError("No previous release to roll back to")
            activate(root, previous)
        return
    if command == "version":
        if verify(release) != release.name:
            raise ValueError("Release identity mismatch")
        print(release.name)
        return
    if command == "preflight":
        check(root, release)
        return
    if command == "start":
        # The inherited file description pins activation until the studio exits.
        fd = os.open(root / "activation.lock", os.O_RDONLY)
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        os.set_inheritable(fd, True)
        if (root / "current").resolve() != release or verify(release) != release.name:
            raise RuntimeError("Release changed during startup")
    cmd, env = invoke(root, release, args)
    os.chdir(release)
    os.execve(cmd[0], cmd, env)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        print(f"ptm: {exc}", file=sys.stderr)
        sys.exit(2)
