"""Prepare a game's effects for the next player after someone finds them.

A player's guest can only name shader variants this host already knows. A
separate, offline builder compiles them again from the host's own game files
and publishes a clean start before anyone connects. Player machines never
supply a file, cache, picture, disk or snapshot.
"""

import asyncio
import contextlib
import fcntl
import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from serve.storage import GIB, InUse, atomic_json, directory, locked_dir, private, regular, sync_dir
from tools.launcher.library import read
from tools.launcher.worker import available_mib

MODES = ("off", "use", "contribute")
FORMAT = 1
# The current and previous generation, plus copies that sessions still pin.
LIMIT = 4
ATTEMPTS = 2
FREE_DISK = 8 * GIB
FREE_MEMORY_MIB = 8 * 1024
NAME = re.compile(r"g([0-9]{6})-[0-9a-f]{12}")


def configured(settings):
    value = settings.get("virtax_shared_shaders", "off")
    if value not in MODES:
        raise ValueError("Set virtax_shared_shaders to off, use or contribute.")
    return value


def graphics_cards():
    """The card's identity as the driver reports it, without starting a GPU client."""
    cards = []
    for path in sorted(Path("/proc/driver/nvidia/gpus").glob("*/information")):
        text = path.read_text()
        cards.append(
            [
                re.search(rf"^{label}:[ \t]*(.*)$", text, re.MULTILINE)[1].strip()
                for label in ("GPU UUID", "Video BIOS", "GPU Firmware")
            ]
        )
    if not cards:
        raise RuntimeError("Expected an NVIDIA GPU")
    return cards


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def stamp(path):
    info = path.stat()
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def usage(path):
    return sum(p.stat().st_blocks * 512 for p in path.rglob("*") if p.is_file())


@dataclass(frozen=True)
class Generation:
    """An immutable clean start. Every session works on private copies of it."""

    store: "Store"
    folder: Path
    name: str
    effects: int
    opening: str
    pictures: dict = field(default_factory=dict)

    def invalidate(self):
        """Stop offering this generation. Sessions which already use it are unaffected."""
        try:
            self.store.retire(self.folder.name, "failed to start")
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            logging.warning("Could not retire a shared shader generation", exc_info=True)


class Store:
    """Hints, immutable generations and the choice between them, for one approved game."""

    title = ""
    # The bit order of these names is part of each game's own source.
    variants = ()
    files = ()
    build_seconds = 240
    # Whether a generation without any variants is better than an ordinary start.
    startup = True
    generation = Generation

    def __init__(self, root):
        self.root = root

    # Each game supplies these five.

    def game_build(self):
        """A digest of the authorized game files. Discoveries belong to one build."""
        raise NotImplementedError

    def identity(self):
        """Everything which can change a saved start or the picture it draws."""
        raise NotImplementedError

    def validate(self, path, name, effects):
        raise NotImplementedError

    async def produce(self, effects, expected):
        """Reproduce the variants in clean VMs and return a saved, unpublished folder."""
        raise NotImplementedError

    async def rehearse(self, path, expected):
        """Start two independent sessions from the folder and check every variant."""
        raise NotImplementedError

    @property
    def all(self):
        return (1 << len(self.variants)) - 1

    def bits(self, value):
        """Accept only a set of known variants from a guest or a saved file."""
        if type(value) is not int or not 0 <= value <= self.all:
            raise ValueError("Unknown shader variants")
        return value

    def names(self, mask):
        return [name for i, name in enumerate(self.variants) if mask >> i & 1]

    def key(self):
        return digest(
            {
                "format": FORMAT,
                "title": self.title,
                "variants": self.variants,
                "files": self.files,
                "game": self.game_build(),
                "gpu": graphics_cards(),
                "kernel": os.uname().release,
                **self.identity(),
            }
        )

    def folder(self, name):
        if not NAME.fullmatch(name):
            raise ValueError("Unexpected generation name")
        return self.root / "generations" / name

    def prepare_root(self):
        directory(self.root)
        for name in ("generations", "hints"):
            directory(self.root / name)

    @contextlib.contextmanager
    def catalog(self, *, shared=False):
        """Hold this only while names change, never while a VM is running."""
        for attempt in range(100):
            try:
                lock = locked_dir(self.root, shared=shared)
                lock.__enter__()
                break
            except InUse:
                if attempt == 99:
                    raise
                time.sleep(0.02)
        try:
            yield
        finally:
            lock.__exit__(None, None, None)

    def load_state(self):
        path = self.root / "state.json"
        state = {"current": None, "previous": None, "effects": 0, "game": None, "blocked": [], "failed": {}}
        if not path.exists():
            return state
        if not regular(path) or path.stat().st_size > 65536:
            raise ValueError("Invalid shared shader state")
        saved = read(path)
        if not isinstance(saved, dict) or saved.keys() != state.keys():
            raise ValueError("Invalid shared shader state")
        for name in ("current", "previous"):
            if saved[name] is not None:
                self.folder(saved[name])
        self.bits(saved["effects"])
        if not isinstance(saved["blocked"], list) or not isinstance(saved["failed"], dict):
            raise ValueError("Invalid shared shader state")
        return saved

    def save_state(self, state):
        atomic_json(self.root / "state.json", state)

    # Hints

    def hint(self, name):
        return self.root / "hints" / f"{self.game_build()[:16]}-{name}"

    def submit(self, mask):
        """Record that a player met these variants. Repeats and races are one empty file."""
        found = self.names(self.bits(mask))
        if not found:
            return
        self.prepare_root()
        for name in found:
            with contextlib.suppress(FileExistsError):
                os.close(os.open(self.hint(name), os.O_CREAT | os.O_EXCL, 0o600))

    def pending(self):
        """Read names only. The number of files is bounded by the known variants."""
        found, times = 0, []
        for i, name in enumerate(self.variants):
            path = self.hint(name)
            if path.exists() and regular(path):
                found |= 1 << i
                times.append(path.stat().st_mtime)
        return found, min(times, default=None)

    def clear_hints(self, done):
        keep = {self.hint(name).name for name in self.names(self.all & ~done)}
        for path in (self.root / "hints").iterdir():
            if path.name not in keep:
                path.unlink()

    # Generations

    def open(self, path, expected):
        manifest = path / "manifest.json"
        if not regular(manifest) or manifest.stat().st_size > 65536:
            raise ValueError("Invalid shared shader generation")
        saved = read(manifest)
        effects = self.bits(saved["effects"])
        if (
            saved["key"] != expected
            or not re.fullmatch("[0-9a-f]{64}", saved["opening"])
            or any((path / f).lstat().st_mode & 0o777 != 0o400 for f in self.files)
            or saved["files"] != [stamp(path / f) for f in self.files]
        ):
            raise ValueError("Shared shader generation changed")
        self.validate(path, saved["name"], effects)
        return self.generation(self, path, saved["name"], effects, saved["opening"], saved["pictures"])

    @contextlib.contextmanager
    def pinned(self):
        """Yield the current generation and protect it from eviction until exit."""
        lease = generation = None
        try:
            private(self.root)
            with self.catalog(shared=True):
                state, expected = self.load_state(), self.key()
                for name in (state["current"], state["previous"]):
                    if not name or name in state["blocked"]:
                        continue
                    try:
                        generation = self.open(self.folder(name), expected)
                        lease = os.open(generation.folder / "lease", os.O_RDONLY | os.O_NOFOLLOW)
                        fcntl.flock(lease, fcntl.LOCK_SH | fcntl.LOCK_NB)
                        break
                    except (OSError, ValueError, KeyError, TypeError):
                        generation = None
                        if lease is not None:
                            os.close(lease)
                            lease = None
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            generation = None
        try:
            yield generation
        finally:
            if lease is not None:
                os.close(lease)

    def generations(self):
        return sorted(p for p in (self.root / "generations").iterdir() if NAME.fullmatch(p.name))

    def save(self, copy, name, opening, effects, expected, pictures):
        """Fill a folder which no launcher can choose yet. copy() writes its files."""
        path = Path(tempfile.mkdtemp(dir=self.root / "generations", prefix=".build-"))
        copy(path)
        for file in self.files:
            (path / file).chmod(0o400)
        (path / "lease").touch(0o400)
        self.validate(path, name, effects)
        atomic_json(
            path / "manifest.json",
            {
                "key": expected,
                "name": name,
                "effects": effects,
                "opening": opening,
                "pictures": pictures,
                "files": [stamp(path / f) for f in self.files],
            },
        )
        return path

    def publish(self, path, expected, effects, build):
        """Make a checked folder selectable with one rename of the state file."""
        for file in self.files:
            with (path / file).open("rb") as opened:
                os.fsync(opened.fileno())
        with self.catalog():
            if self.key() != expected:
                raise RuntimeError("Game or host changed while preparing shared shaders")
            state = self.load_state()
            numbers = [int(NAME.fullmatch(p.name)[1]) for p in self.generations()]
            numbers += [int(match[1]) for name in state["blocked"] if (match := NAME.fullmatch(name))]
            name = f"g{max(numbers, default=0) + 1:06d}-{expected[:12]}"
            os.replace(path, self.folder(name))
            self.folder(name).chmod(0o500)
            sync_dir(self.root / "generations")
            state.update(previous=state["current"], current=name, effects=effects, game=build)
            state["failed"].pop(self.attempt(build, effects), None)
            self.save_state(state)
        self.clear_hints(effects)
        self.evict()
        return name

    def evict(self):
        """Delete unpinned generations which neither a launch nor a rollback can choose."""
        with self.catalog():
            state = self.load_state()
            for path in self.generations():
                if path.name in (state["current"], state["previous"]):
                    continue
                try:
                    fd = os.open(path / "lease", os.O_RDONLY | os.O_NOFOLLOW)
                except FileNotFoundError:
                    self.remove(path)
                    continue
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    self.remove(path)
                except BlockingIOError:
                    pass
                finally:
                    os.close(fd)

    @staticmethod
    def remove(path):
        # Rename first. An interrupted removal can never look like a generation.
        path.chmod(0o700)
        trash = path.with_name(".old-" + path.name)
        os.replace(path, trash)
        shutil.rmtree(trash)

    def sweep(self):
        """Only a builder calls this. Its lock proves that no other build is running."""
        for path in (self.root / "generations").iterdir():
            if path.name.startswith((".build-", ".old-")):
                path.chmod(0o700)
                shutil.rmtree(path)

    def retire(self, name, reason, *, block=False):
        """Return to the previous generation, or to an ordinary start if there is none."""
        with self.catalog():
            state = self.load_state()
            if name != state["current"]:
                return
            logging.warning("Retiring shared shaders %s: %s", name, reason)
            if block:
                self.count_failure(state, self.attempt(state["game"], state["effects"]), ATTEMPTS)
            state["blocked"] = [*state["blocked"], name][-16:]
            state["current"], state["previous"] = state["previous"], None
            state["effects"] = 0
            if state["current"]:
                try:
                    state["effects"] = self.open(self.folder(state["current"]), self.key()).effects
                except (OSError, ValueError, KeyError, TypeError):
                    state["current"] = None
            self.save_state(state)

    def rollback(self):
        name = self.load_state()["current"]
        if not name:
            raise RuntimeError("There is no shared shader generation")
        self.retire(name, "requested by the host", block=True)
        return name, self.load_state()["current"]

    # Builds

    @staticmethod
    def attempt(build, mask):
        return f"{(build or '')[:16]}-{mask}"

    @staticmethod
    def count_failure(state, name, count=1):
        """Remember the last few failed sets, so a bad variant cannot loop forever."""
        count += state["failed"].pop(name, 0)
        state["failed"] = dict([*state["failed"].items(), (name, count)][-8:])

    def wanted(self):
        """The next set to build, or None. Never forget a set validated for this game."""
        state = self.load_state()
        build = self.game_build()
        known = state["effects"] if state["game"] == build else 0
        found, first = self.pending()
        with self.pinned() as current:
            ready = current.effects if current else None
        for mask in (known | found, known):
            if (ready is not None and mask | ready == ready) or not (mask or self.startup):
                return None
            if state["failed"].get(self.attempt(build, mask), 0) < ATTEMPTS:
                # The first generation can be a startup-only one. It gives
                # players the fast start before anyone finds a variant.
                return mask, first
        return None

    def check_resources(self):
        if shutil.disk_usage(self.root).free < FREE_DISK or available_mib() < FREE_MEMORY_MIB:
            raise RuntimeError("Not enough free disk or memory to prepare shared shaders")
        if len(self.generations()) >= LIMIT:
            raise RuntimeError("Active games still use the older generations")

    @contextlib.contextmanager
    def builder(self):
        self.prepare_root()
        with (self.root / "build.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise InUse("Shared shaders are already being prepared.") from exc
            self.sweep()
            self.evict()
            yield

    async def build(self):
        """Build at most one generation. Return its name and timings, or None."""
        with self.builder():
            if not (work := self.wanted()):
                return None
            effects, first = work
            self.check_resources()
            release, expected = self.game_build(), self.key()
            start = time.monotonic()
            try:
                async with asyncio.timeout(self.build_seconds):
                    path = await self.produce(effects, expected)
                    built = time.monotonic()
                    await self.rehearse(path, expected)
            except Exception:
                with self.catalog():
                    state = self.load_state()
                    self.count_failure(state, self.attempt(release, effects))
                    self.save_state(state)
                self.sweep()
                raise
            checked = time.monotonic()
            name = self.publish(path, expected, effects, release)
            return {
                "generation": name,
                "effects": self.names(effects),
                "buildSeconds": round(built - start, 2),
                "checkSeconds": round(checked - built, 2),
                "publishSeconds": round(time.monotonic() - checked, 2),
                "delaySeconds": round(time.time() - first, 2) if first else None,
                "bytes": usage(self.folder(name)),
            }

    def clear(self):
        """Forget every generation, hint and result. Active sessions keep their own files."""
        with self.builder():
            with self.catalog():
                (self.root / "state.json").unlink(missing_ok=True)
            for path in (self.root / "hints").iterdir():
                path.unlink()
            self.evict()

    def status(self):
        self.prepare_root()
        state = self.load_state()
        with self.pinned() as current:
            return {
                "current": current.folder.name if current else None,
                "ready": self.names(current.effects) if current else [],
                "previous": state["previous"],
                "waiting": self.names(self.pending()[0]),
                "blocked": state["blocked"],
                "generations": len(self.generations()),
                "bytes": usage(self.root),
            }
