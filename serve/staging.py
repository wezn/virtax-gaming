"""Operator-approved copies of kit builds, private to one studio port.

Only the local CLI can prepare an intent. The server receives a random receipt,
never a file, directory name or executable supplied by the browser.
"""

import asyncio
import contextlib
import json
import os
import re
import shutil
import stat
from pathlib import Path

from .admission import Refused, new_key, secret_equal
from .bundle import MAX_BYTES, Bundle
from .game import build_id
from .games import MAX_GAMES, Catalogue
from .library import StorageFull
from .storage import InUse, atomic_json, directory, gib_setting, locked_dir, regular, sync_dir

KEY = r"[0-9a-f]{64}"


def private(path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("Expected a private build directory")


def checked(path, key):
    private(path)
    pack = Bundle.read(path)
    if (
        set(pack.files) != {entry.name for entry in path.iterdir()}
        or any(not regular(path / name) or (path / name).stat().st_mode & 0o077 for name in pack.files)
        or build_id(pack) != key
    ):
        raise ValueError(f"Staged build {key[:12]} failed verification")
    return pack


def copy_bundle(source, target):
    """Freeze the reviewed bytes only. A rebuild in the original tree cannot change this copy."""
    origin = Bundle.read(source)
    key = build_id(origin)
    sizes = {name: (origin.root / name).stat().st_size for name in origin.files}
    required = sum(sizes.values())
    if required > MAX_BYTES or shutil.disk_usage(target.parent).free < required + gib_setting(
        "PTM_RESERVE_GIB", 4
    ):
        raise StorageFull("Not enough free disk space above PTM_RESERVE_GIB for this build")
    target.mkdir(mode=0o700)
    for name, size in sizes.items():
        with (
            os.fdopen(
                os.open(origin.root / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
            ) as src,
            (target / name).open("xb") as dst,
        ):
            if not stat.S_ISREG(os.fstat(src.fileno()).st_mode):
                raise ValueError("A build file changed during staging")
            left = size
            while left:
                block = src.read(min(left, 1 << 20))
                if not block:
                    raise ValueError("A build file changed during staging")
                dst.write(block)
                left -= len(block)
            if src.read(1):
                raise ValueError("A build file changed during staging")
            os.fchmod(dst.fileno(), 0o700 if name == "game" else 0o600)
            dst.flush()
            os.fsync(dst.fileno())
    sync_dir(target)
    checked(target, key)
    return key


class Store:
    def __init__(self, state, port, configured=None, *, suspended=None):
        self.root = Path(state) / f"builds-{port}"
        self.pending = self.root / ".pending"
        self.configured = configured
        self.suspended = suspended

    def keys(self):
        if not self.root.exists() and not self.root.is_symlink():
            return []
        private(self.root)
        return sorted(p.name for p in self.root.iterdir() if re.fullmatch(KEY, p.name))

    def resolve(self, prefix):
        if not isinstance(prefix, str) or not re.fullmatch(r"[a-f0-9]{8,64}", prefix):
            raise ValueError("Choose at least eight hex digits from ptm staged")
        matches = [key for key in self.keys() if key.startswith(prefix)]
        if len(matches) != 1:
            raise ValueError("Choose one staged build from ptm staged")
        return matches[0]

    def listing(self):
        for key in self.keys():
            try:
                pack = checked(self.root / key, key)
                print(f"{key}  {pack.title}")
            except (ValueError, OSError):
                print(f"{key}  Damaged build. Check the private build directory.")

    def load(self):
        keys = self.keys()
        if len(set(keys) | self.configured.builds.keys()) > MAX_GAMES:
            raise ValueError(f"At most {MAX_GAMES} builds fit. Use ptm staged and ptm unstage-game.")
        builds = dict(self.configured.builds)
        for key in keys:
            builds.setdefault(key, checked(self.root / key, key))
        return Catalogue(self.configured.default, builds, frozenset(keys))

    def cleanup(self):
        # The CLI holds the root lock. A disconnected client may leave a
        # server finishing an already approved change under the inner lock.
        if self.pending.exists() or self.pending.is_symlink():
            private(self.pending)
            with locked_dir(self.pending):
                shutil.rmtree(self.pending)

    @contextlib.contextmanager
    def prepare(self, *, source=None, remove=None):
        if (source is None) == (remove is None):
            raise ValueError("Choose one build operation")
        with locked_dir(directory(self.root)):
            self.cleanup()
            self.pending.mkdir(mode=0o700)
            try:
                key = (
                    copy_bundle(source, self.pending / "candidate")
                    if source is not None
                    else self.resolve(remove)
                )
                token = new_key()
                atomic_json(
                    self.pending / "approval.json",
                    {"receipt": token, "build": key, "remove": remove is not None},
                )
                yield {"op": "apply-build", "receipt": token}
            finally:
                with contextlib.suppress(InUse):
                    self.cleanup()

    def commit(self, receipt, current, *, protected=None):
        """Validate a host-authored intent, then publish it with a single rename."""
        if not isinstance(receipt, str) or not self.pending.is_dir():
            raise Refused("Stage trusted builds on the studio host.", 403)
        private(self.root)
        private(self.pending)
        with locked_dir(self.pending):
            path = self.pending / "approval.json"
            if (
                not path.is_file()
                or not regular(path)
                or path.stat().st_size > 256
                or path.stat().st_mode & 0o077
            ):
                raise Refused("Invalid local build approval.", 403)
            approved = json.loads(path.read_bytes())
            if not secret_equal(receipt, approved["receipt"]):
                raise Refused("Stage trusted builds on the studio host.", 403)
            path.rename(self.pending / "claimed.json")
            key = approved["build"]
            if (
                not isinstance(key, str)
                or not re.fullmatch(KEY, key)
                or type(approved["remove"]) is not bool
            ):
                raise ValueError("Invalid build approval")
            destination = self.root / key
            # Offline changes require the same exclusive port lock as studio startup.
            builds = dict(current.builds) if current else {}
            staged = set(current.staged) if current else set(self.keys())
            fixed = self.configured.builds if self.configured else {}
            if approved["remove"]:
                if key in (protected, self.suspended):
                    raise Refused("Switch away from this game or finish the protected room first.")
                if key not in staged:
                    raise Refused("Choose a staged build on this host.")
                private(destination)
                before, after = destination, self.pending / "retired"
                staged.remove(key)
                if current and key not in fixed:
                    builds.pop(key)
            else:
                if key in fixed:
                    raise Refused("This build is already configured at launch.")
                if key in staged:
                    checked(destination, key)
                    sync_dir(self.root)
                    return current, key
                if len(builds) >= MAX_GAMES or len(staged) >= MAX_GAMES - 2:
                    raise Refused(f"All {MAX_GAMES} build slots are in use. Unstage an unused build first.")
                if destination.exists() or destination.is_symlink():
                    raise Refused("The local build list changed. Check ptm staged.")
                before, after = self.pending / "candidate", destination
                checked(before, key)
                staged.add(key)
            before.rename(after)
            try:
                sync_dir(self.root)
                sync_dir(self.pending)
                if not approved["remove"]:
                    builds[key] = checked(after, key)
            except Exception:
                after.rename(before)
                sync_dir(self.root)
                raise
            return Catalogue(current.default, builds, frozenset(staged)) if current else None, key


def reap(state):
    for root in state.glob("builds-*"):
        if re.fullmatch("builds-[1-9][0-9]{3,4}", root.name) and not root.is_symlink():
            private(root)
            with contextlib.suppress(InUse), locked_dir(root):
                Store(state, int(root.name.split("-")[1])).cleanup()


async def apply(studio, body):
    if not studio.build_store or not studio.games or set(body) != {"op", "receipt"}:
        raise Refused("Use ptm stage-game or ptm unstage-game on the studio host.", 403)

    async def publish():
        try:
            updated, key = await asyncio.to_thread(
                studio.build_store.commit, body["receipt"], studio.games, protected=studio.source.build
            )
        except (ValueError, OSError, KeyError, TypeError) as exc:
            raise Refused(
                "Cannot verify the private build change. Check ptm staged on the host.", 503
            ) from exc
        studio.games = updated
        return {"build": key}

    # Do not let client disconnects release the creator action lock during a rename.
    task = asyncio.create_task(publish())
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        with contextlib.suppress(Exception):
            await task
        raise
