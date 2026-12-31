"""Prepare Slipstream's weather for the next player after someone finds it.

A player's guest can only name shader variants this host already knows. A
separate, offline builder compiles them again from the host's own game files
and takes a graphics checkpoint before anyone connects. Player machines never
supply a file, cache, picture or snapshot.
"""

import argparse
import asyncio
import contextlib
import fcntl
import hashlib
import json
import logging
import os
import re
import shutil
import struct
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from serve.game import PPM_HEADER, PPM_SIZE
from serve.storage import GIB, InUse, atomic_json, directory, locked_dir, private, regular, sync_dir
from serve.virtax import Virtax
from tools import slipstream
from tools.launcher import flight_cache
from tools.launcher.library import read
from tools.launcher.worker import available_mib, flight_worker

# The bit order matches weather[] in examples/slipstream/flight.c.
VARIANTS = ("aurora", "tempest")
ALL = (1 << len(VARIANTS)) - 1
MODES = ("off", "use", "contribute")
FORMAT = 1

ROOT = slipstream.GAME / "community"
# The current and previous generation, plus copies that sessions still pin.
KEEP = 2
LIMIT = 4
ATTEMPTS = 2
BUILD_SECONDS = 240
FREE_DISK = 8 * GIB
FREE_MEMORY_MIB = 8 * 1024
NAME = re.compile(r"g([0-9]{6})-[0-9a-f]{12}")
REVIEW = 0x80000001


def bits(value):
    """Accept only a set of known variants from a guest or a saved file."""
    if type(value) is not int or not 0 <= value <= ALL:
        raise ValueError("Unknown shader variants")
    return value


def names(mask):
    return [name for i, name in enumerate(VARIANTS) if mask >> i & 1]


def configured(settings):
    value = settings.get("virtax_shared_shaders", "off")
    if value not in MODES:
        raise ValueError("Set virtax_shared_shaders to off, use or contribute.")
    return value


def arguments(mask):
    return ("--library", "--effects", str(bits(mask)))


def game_build():
    digest = hashlib.sha256()
    for name in ("game", "flight.frag"):
        data = (slipstream.GAME / name).read_bytes()
        digest.update(struct.pack("<Q", len(data)) + data)
    return digest.hexdigest()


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


def identity():
    """Everything which can change a saved GPU state or the picture it draws."""
    recipe = flight_cache.recipe()
    recipe["guest"] = {**recipe["guest"], "command": recipe["guest"]["command"][:-1]}
    return {
        **recipe,
        "format": FORMAT,
        "game": game_build(),
        "variants": list(VARIANTS),
        "gpu": graphics_cards(),
        "kernel": os.uname().release,
        "display": [1280, 720],
    }


def key(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def hidden(screen):
    """The picture without its frame counter, which differs on every frame."""
    if len(screen) != PPM_SIZE or not screen.startswith(PPM_HEADER):
        raise RuntimeError("Expected a complete Slipstream picture")
    start = len(PPM_HEADER)
    return hashlib.sha256(screen[:start] + screen[start + 48 :]).hexdigest()


def folder(name):
    if not NAME.fullmatch(name):
        raise ValueError("Unexpected generation name")
    return ROOT / "generations" / name


def load_state():
    path = ROOT / "state.json"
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
            folder(saved[name])
    bits(saved["effects"])
    if not isinstance(saved["blocked"], list) or not isinstance(saved["failed"], dict):
        raise ValueError("Invalid shared shader state")
    return saved


def prepare_root():
    directory(ROOT)
    for name in ("generations", "hints"):
        directory(ROOT / name)


@contextlib.contextmanager
def catalog(*, shared=False):
    """Hold this only while names change, never while a VM is running."""
    for attempt in range(100):
        try:
            lock = locked_dir(ROOT, shared=shared)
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


def submit(mask):
    """Record that a player met these variants. Repeats and races are one empty file."""
    mask = bits(mask)
    if not mask:
        return
    prepare_root()
    build = game_build()[:16]
    for i, name in enumerate(VARIANTS):
        if mask >> i & 1:
            with contextlib.suppress(FileExistsError):
                os.close(os.open(ROOT / "hints" / f"{build}-{name}", os.O_CREAT | os.O_EXCL, 0o600))


def pending():
    """Read names only. The number of files is bounded by the known variants."""
    build, found, first = game_build()[:16], 0, None
    for i, name in enumerate(VARIANTS):
        path = ROOT / "hints" / f"{build}-{name}"
        if path.exists() and regular(path):
            found |= 1 << i
            first = min(first or path.stat().st_mtime, path.stat().st_mtime)
    return found, first


def clear_hints(done):
    build = game_build()[:16]
    keep = {f"{build}-{name}" for name in names(ALL & ~done)}
    for path in (ROOT / "hints").iterdir():
        if path.name not in keep:
            path.unlink()


@dataclass(frozen=True)
class Generation:
    """An immutable clean start. Each worker receives its own copy of the files."""

    folder: Path
    name: str
    effects: int
    opening: str
    pictures: dict = field(default_factory=dict)

    @classmethod
    def open(cls, path, expected):
        manifest = path / "manifest.json"
        if not regular(manifest) or manifest.stat().st_size > 65536:
            raise ValueError("Invalid shared shader generation")
        saved = read(manifest)
        effects = bits(saved["effects"])
        if (
            saved["key"] != expected
            or not re.fullmatch("[0-9a-f]{64}", saved["opening"])
            or any((path / f).lstat().st_mode & 0o777 != 0o400 for f in flight_cache.FILES)
            or saved["files"] != [flight_cache.stamp(path / f) for f in flight_cache.FILES]
        ):
            raise ValueError("Shared shader generation changed")
        flight_cache.validate(path, saved["name"], arguments(effects))
        return cls(path, saved["name"], effects, saved["opening"], saved["pictures"])

    def stage(self, home):
        dest = home / "points" / self.name
        dest.mkdir(mode=0o700, parents=True)
        flight_cache.copy(self.folder, dest, 0o600)

    async def clone(self, engine, vm):
        await engine.api(
            f"points/{self.name}/clone",
            {"name": vm, "network": engine.prefix, "network_serial": engine.net_serial},
        )
        frame = await engine.screen(vm)
        if hashlib.sha256(frame).hexdigest() != self.opening:
            raise RuntimeError("Slipstream did not restore its clean opening frame")
        return frame

    def invalidate(self):
        """Stop offering this generation. Sessions which already use it are unaffected."""
        try:
            with catalog():
                state = load_state()
                if self.folder.name == state["current"]:
                    retire(state, "failed to restore")
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            logging.warning("Could not retire a shared shader generation", exc_info=True)


def retire(state, reason):
    """Return to the previous generation, or to an ordinary start if there is none."""
    logging.warning("Retiring shared shaders %s: %s", state["current"], reason)
    state["blocked"] = [*state["blocked"], state["current"]][-16:]
    state["current"], state["previous"] = state["previous"], None
    state["effects"] = 0
    if state["current"]:
        try:
            state["effects"] = Generation.open(folder(state["current"]), key(identity())).effects
        except (OSError, ValueError, KeyError, TypeError):
            state["current"] = None
    atomic_json(ROOT / "state.json", state)


@contextlib.contextmanager
def pinned():
    """Yield the current generation and protect it from eviction until exit."""
    lease = generation = None
    try:
        private(ROOT)
        with catalog(shared=True):
            state = load_state()
            for name in (state["current"], state["previous"]):
                if not name or name in state["blocked"]:
                    continue
                try:
                    generation = Generation.open(folder(name), key(identity()))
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


def generations():
    return sorted(p for p in (ROOT / "generations").iterdir() if NAME.fullmatch(p.name))


def remove(path):
    # Rename first. An interrupted removal can never look like a generation.
    path.chmod(0o700)
    trash = path.with_name(".old-" + path.name)
    os.replace(path, trash)
    shutil.rmtree(trash)


def evict():
    """Delete unpinned generations which neither a launch nor a rollback can choose."""
    with catalog():
        state = load_state()
        for path in generations():
            if path.name in (state["current"], state["previous"]):
                continue
            fd = os.open(path / "lease", os.O_RDONLY | os.O_NOFOLLOW)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                remove(path)
            except BlockingIOError:
                pass
            finally:
                os.close(fd)


def sweep():
    """Only a builder calls this. Its lock proves that no other build is running."""
    for path in (ROOT / "generations").iterdir():
        if path.name.startswith((".build-", ".old-")):
            path.chmod(0o700)
            shutil.rmtree(path)


def save(source, name, opening, effects, expected, pictures):
    """Copy one finished checkpoint to a folder which no launcher can choose yet."""
    flight_cache.validate(source, name, arguments(effects))
    path = Path(tempfile.mkdtemp(dir=ROOT / "generations", prefix=".build-"))
    flight_cache.copy(source, path, 0o400)
    (path / "lease").touch(0o400)
    atomic_json(
        path / "manifest.json",
        {
            "key": expected,
            "name": name,
            "effects": effects,
            "opening": hashlib.sha256(opening).hexdigest(),
            "pictures": pictures,
            "files": [flight_cache.stamp(path / f) for f in flight_cache.FILES],
        },
    )
    return path


def publish(path, expected, effects, build):
    """Make a checked folder selectable with one rename of the state file."""
    with catalog():
        if key(identity()) != expected:
            raise RuntimeError("Game or host changed while preparing shared shaders")
        for file in flight_cache.FILES:
            with (path / file).open("rb") as opened:
                os.fsync(opened.fileno())
        state = load_state()
        numbers = [int(NAME.fullmatch(p.name)[1]) for p in generations()]
        numbers += [int(NAME.fullmatch(n)[1]) for n in state["blocked"] if NAME.fullmatch(n)]
        name = f"g{max(numbers, default=0) + 1:06d}-{expected[:12]}"
        os.replace(path, folder(name))
        folder(name).chmod(0o500)
        sync_dir(ROOT / "generations")
        state.update(previous=state["current"], current=name, effects=effects, game=build)
        state["failed"].pop(attempt_id(build, effects), None)
        atomic_json(ROOT / "state.json", state)
    clear_hints(effects)
    evict()
    return name


async def review(engine, vm, variant):
    """Draw one variant at its fixed place. Return the picture and the guest's report."""
    async with asyncio.timeout(30), slipstream.tunnel(engine, vm) as link:
        link.stdin.write(struct.pack("<II", variant, REVIEW))
        await link.stdin.drain()
        settled = 0
        while settled < 6:
            row = [int(x) for x in (await link.stdout.readline()).split()]
            if len(row) != 14:
                raise RuntimeError("Slipstream ended during its shader check")
            settled += row[10] == variant
        return hidden(await engine.screen(vm)), row


async def pictures(engine, vm, mask):
    """Compare every variant, and return the ones this guest had to compile now."""
    found, seen = 0, {}
    for i, name in enumerate(VARIANTS):
        if mask >> i & 1:
            seen[name], row = await review(engine, vm, i + 1)
            found |= bits(row[11])
    return seen, found


async def produce(effects, expected):
    """Reproduce the variants in clean VMs. The captured one never opens its input."""
    async with flight_worker(flight_cache.RENDERER) as home, Virtax(home) as engine:
        await engine.check_room(1, captures=1)
        reference = await slipstream.boot(engine, library=True, effects=0)
        first = await engine.screen(reference)
        expected_pictures, found = await pictures(engine, reference, effects)
        if found != effects or len(set(expected_pictures.values())) != len(expected_pictures):
            raise RuntimeError("The clean builder could not reproduce these variants")
        await engine.remove(reference)
        vm = await slipstream.boot(engine, library=True, effects=effects)
        opening = await engine.screen(vm)
        if slipstream.serial(opening) or opening != first:
            raise RuntimeError("Preparing shaders changed the opening frame")
        name, _ = await engine.capture(vm)
        return await asyncio.to_thread(
            save, home / "points" / name, name, opening, effects, expected, expected_pictures
        )


async def rehearse(path, expected):
    """Two forks on separate networks must start clean and draw without compiling."""
    generation = Generation.open(path, expected)
    async with flight_worker(flight_cache.RENDERER, point=generation) as home:
        async with Virtax(home) as first, Virtax(home) as second:
            await first.check_room(2)
            seen = []
            for engine in (first, second):
                vm = engine.reserve("s")
                await generation.clone(engine, vm)
                seen.append((engine, vm))
            draws = [await engine.script(vm, "head -c 32 /dev/urandom | sha256sum") for engine, vm in seen]
            if draws[0] == draws[1]:
                raise RuntimeError("Two forks shared their random state")
            for engine, vm in seen:
                drawn, found = await pictures(engine, vm, generation.effects)
                if drawn != generation.pictures or found:
                    raise RuntimeError("A fork did not restore every shared shader")


def wanted():
    """The next set to build, or None. Never forget a set validated for this game."""
    state = load_state()
    build = game_build()
    known = state["effects"] if state["game"] == build else 0
    found, first = pending()
    with pinned() as current:
        if current and current.effects | known | found == current.effects:
            return None
    mask = known | found
    if mask and state["failed"].get(attempt_id(build, mask), 0) >= ATTEMPTS:
        mask = known
        if current and current.effects == mask:
            return None
        if state["failed"].get(attempt_id(build, mask), 0) >= ATTEMPTS:
            return None
    # The first generation can be a startup-only one. It gives players the
    # fast start, and later generations an opening frame to compare with.
    return (mask, first) if mask or not current else None


def attempt_id(build, mask):
    return f"{build[:16]}-{mask}"


def block(state, name, count):
    """Count failures for the last few sets, so a bad variant cannot loop forever."""
    count += state["failed"].pop(name, 0)
    state["failed"] = dict([*state["failed"].items(), (name, count)][-8:])


def check_resources():
    if shutil.disk_usage(ROOT).free < FREE_DISK or available_mib() < FREE_MEMORY_MIB:
        raise RuntimeError("Not enough free disk or memory to prepare shared shaders")
    if len(generations()) >= LIMIT:
        raise RuntimeError("Active games still use the older generations")


async def build():
    """Build at most one generation. Return its name and timings, or None."""
    prepare_root()
    with (ROOT / "build.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise InUse("Shared shaders are already being prepared.") from exc
        sweep()
        evict()
        if not (work := wanted()):
            return None
        effects, first = work
        check_resources()
        release, expected = game_build(), key(identity())
        start = time.monotonic()
        try:
            async with asyncio.timeout(BUILD_SECONDS):
                path = await produce(effects, expected)
                built = time.monotonic()
                await rehearse(path, expected)
        except Exception:
            with catalog():
                state = load_state()
                block(state, attempt_id(release, effects), 1)
                atomic_json(ROOT / "state.json", state)
            sweep()
            raise
        checked = time.monotonic()
        name = publish(path, expected, effects, release)
        return {
            "generation": name,
            "effects": names(effects),
            "buildSeconds": round(built - start, 2),
            "checkSeconds": round(checked - built, 2),
            "publishSeconds": round(time.monotonic() - checked, 2),
            "delaySeconds": round(time.time() - first, 2) if first else None,
            "bytes": usage(folder(name)),
        }


def usage(path):
    return sum(p.stat().st_blocks * 512 for p in path.rglob("*") if p.is_file())


def rollback():
    with catalog():
        state = load_state()
        if not state["current"]:
            raise RuntimeError("There is no shared shader generation")
        blocked = state["current"]
        block(state, attempt_id(state["game"], state["effects"]), ATTEMPTS)
        retire(state, "requested by the host")
        return blocked, state["current"]


def clear():
    """Forget every generation, hint and result. Active sessions keep their own files."""
    prepare_root()
    with (ROOT / "build.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with catalog():
            (ROOT / "state.json").unlink(missing_ok=True)
        for path in (ROOT / "hints").iterdir():
            path.unlink()
        sweep()
        evict()


def status():
    prepare_root()
    state = load_state()
    with pinned() as current:
        return {
            "current": current.folder.name if current else None,
            "ready": names(current.effects) if current else [],
            "previous": state["previous"],
            "waiting": names(pending()[0]),
            "blocked": state["blocked"],
            "generations": len(generations()),
            "bytes": usage(ROOT),
        }


def main():
    parser = argparse.ArgumentParser(description="Manage Slipstream's shared shader starts")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--status", action="store_true")
    action.add_argument("--build", action="store_true", help="Prepare the waiting variants on an idle host")
    action.add_argument("--rollback", action="store_true", help="Return to the previous generation")
    action.add_argument("--clear", action="store_true", help="Delete all shared starts and hints")
    args = parser.parse_args()
    os.umask(0o077)
    if args.build:
        from tools.launcher.vm_demo import check_idle

        check_idle()
        print(json.dumps(asyncio.run(build()) or {"generation": None, "message": "Nothing to prepare"}))
    elif args.rollback:
        old, new = rollback()
        print(f"Blocked {old}. New games use {new or 'an ordinary start'}.")
    elif args.clear:
        clear()
    else:
        print(json.dumps(status(), indent=2))


if __name__ == "__main__":
    sys.exit(main())
