"""Private host storage shared across releases. Never served as web assets."""

import contextlib
import fcntl
import json
import os
import stat
import tempfile
from pathlib import Path

from .game import ROOT

LOCAL = Path(os.environ.get("PTM_STATE_DIR", ROOT / ".local")).expanduser()
GIB = 1 << 30


class InUse(RuntimeError):
    pass


def private(path):
    """Validate an existing directory without creating it or changing its permissions."""
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError(f"Expected a private, owned directory at {path}")


def record_count(folder):
    # Include damaged or unrecognized JSON entries, exactly as for a new write.
    # A failed scan must not be mistaken for an empty store.
    with os.scandir(folder) as entries:
        return sum(entry.name.endswith(".json") for entry in entries)


def directory(path):
    if not path.is_absolute():
        raise ValueError("Use an absolute PTM_STATE_DIR")
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise ValueError(f"Expected an owned, private directory at {path}")
    if info.st_mode & 0o077:
        # Upgrade only the original app-owned directory. Never chmod a
        # directory chosen through configuration, including the user's home.
        if path == ROOT / ".local" and "PTM_STATE_DIR" not in os.environ:
            path.chmod(0o700)
        else:
            raise ValueError(f"Expected mode 0700 for {path}")
    return path


def regular(path):
    info = path.lstat()
    return stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_json(path, data):
    atomic_bytes(path, json.dumps(data, ensure_ascii=True, separators=(",", ":")).encode())


def atomic_bytes(path, raw):
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, prefix=".tmp-", mode="wb", delete=False)
    try:
        with tmp as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp.name, path)
        sync_dir(path.parent)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


@contextlib.contextmanager
def locked_dir(path, *, shared=False):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise InUse("This item is in use. Try again after the current operation.") from exc
        if not os.path.samestat(os.fstat(fd), path.stat()):
            raise RuntimeError("The directory changed while opening it.")
        yield
    finally:
        os.close(fd)


def gib_setting(name, default):
    n = int(os.environ.get(name, default))
    if n < 1 or n > 65536:
        raise ValueError(f"Set {name} to a whole number of GiB from 1 to 65536")
    return n * GIB
