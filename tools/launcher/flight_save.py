"""One explicit Slipstream save per invited player and game build.

The account server alone opens the save directory. The game receives a
fixed-size flight, never a user ID, path, account secret or guest filesystem.
"""

import asyncio
import fcntl
import hashlib
import os
import re
import secrets
import struct
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from tools import slipstream
from tools.launcher import identity
from tools.launcher.local_files import directory, private, private_bytes, publish

# examples/slipstream/flight_state.h, little endian. No native struct padding.
FLIGHT = struct.Struct("<7f3Id16s")
RECORD = struct.Struct("<Q8s64s32s")
BUILD = re.compile("[a-f0-9]{64}")
REVISION = re.compile("[a-f0-9]{16}")
MAX_FILES = 16  # Eight builds with two generations each, plus one staging file.
STAGING = ".flight-next"  # Legacy staging name, with no build or slot.
FILENAME = re.compile(r"slipstream-([a-f0-9]{64})-([1-3])\.([01]|next)")
ENV = "VIRTAX_FLIGHT_SAVE_BUILD"


def build_id():
    """Only the built-in, save-aware game and its exact course are compatible."""
    (binary, _), (course, _) = slipstream.LIBRARY_GAME
    game = (slipstream.GAME / binary).read_bytes()
    if b"(flight-save-v1)" not in game:
        return None
    shader = (slipstream.GAME / course).read_bytes()
    return hashlib.sha256(hashlib.sha256(game).digest() + hashlib.sha256(shader).digest()).hexdigest()


async def verify_guest(engine, vm, expected):
    # LIBRARY_RUNTIME renames the binary to flight. The file called game is a launcher.
    report = await engine.script(vm, "cd /opt/quay && sha256sum flight flight.frag", timeout=3)
    lines = re.fullmatch(r"([a-f0-9]{64})  flight\n([a-f0-9]{64})  flight\.frag\n", report)
    if not lines or hashlib.sha256(bytes.fromhex("".join(lines.groups()))).hexdigest() != expected:
        raise ValueError("The flight build changed")


async def exchange(link, *, play=False, restore=b""):
    """Read back the guest's entire state at a tick boundary, outside video."""
    if restore:
        validate(restore)
    op = len(restore) if restore else int(play)
    async with asyncio.timeout(2):
        link.stdin.write(struct.pack("<II", op, 0x80000040) + restore)
        await link.stdin.drain()
        # A few previously produced HUDs can be in flight after detach.
        for _ in range(256):
            row = await link.stdout.readline()
            if row == b"VXF1 \n":
                return None
            if re.fullmatch(rb"VXF1 [a-f0-9]{128}\n", row):
                data = bytes.fromhex(row[5:-1].decode("ascii"))
                validate(data)
                return data
            if not row or len(row) > 200 or not row[:1].isdigit():
                break
    raise ConnectionError("Missing flight state")


def validate(data):
    if not isinstance(data, bytes) or len(data) != FLIGHT.size:
        raise ValueError("Incomplete flight")
    x, y, z, vx, vy, flash, speed, gates, hits, mask, elapsed, marker = FLIGHT.unpack(data)
    if not (
        gates <= 24
        and hits == mask.bit_count()
        and mask < 1 << gates
        and 0 < elapsed < 60
        and -8 <= x <= 8
        and 1.5 <= y <= 10
        and 0 < z < 1323
        and gates * 55 <= z < (gates + 1) * 55
        and abs(vx) <= 13
        and abs(vy) <= 9
        and abs(flash) <= 1
        and 0 < speed <= 48
        and any(marker)
    ):
        raise ValueError("Invalid flight")
    return {"gates": gates, "hits": hits}


@dataclass(frozen=True)
class Record:
    number: int
    revision: str
    data: bytes = field(repr=False)
    index: int


@dataclass(frozen=True)
class Slot:
    storage: Path = field(repr=False)
    player: str = field(repr=False)
    build: str
    slot: int = 1

    def __post_init__(self):
        if (
            self.storage.name != identity.check(self.player)
            or not BUILD.fullmatch(self.build)
            or type(self.slot) is not int
            or not 1 <= self.slot <= 3
        ):
            raise ValueError("Invalid flight slot")

    @property
    def key(self):
        return f"slipstream-{self.build}-{self.slot}"

    @property
    def staging(self):
        # Even a crash on the first write must leave enough information
        # to verify the complete record before removal.
        return f"{self.key}.next"

    @contextmanager
    def _folder(self, *, write=False):
        with identity.verified(self.storage, self.player, game="slipstream") as owner:
            if write:
                try:
                    os.mkdir("saves", 0o700, dir_fd=owner)
                except FileExistsError:
                    pass
                os.fsync(owner)
            else:
                try:
                    os.stat("saves", dir_fd=owner, follow_symlinks=False)
                except FileNotFoundError:
                    yield None
                    return
            with directory("saves", parent=owner) as folder:
                info = private(folder)
                fcntl.flock(folder, (fcntl.LOCK_EX if write else fcntl.LOCK_SH) | fcntl.LOCK_NB)
                if info.st_dev != os.fstat(owner).st_dev or not os.path.samestat(
                    info, os.stat("saves", dir_fd=owner, follow_symlinks=False)
                ):
                    raise PermissionError("Unexpected save directory")
                yield folder

    def _digest(self, body):
        # Bind the whole record to its namespace even if a file is copied.
        prefix = f"flight-v1/{self.player}/{self.key}/".encode("ascii")
        return hashlib.sha256(prefix + body).digest()

    def _read(self, folder, index):
        raw = private_bytes(folder, f"{self.key}.{index}", RECORD.size)
        if raw is None:
            return None
        if len(raw) != RECORD.size:
            raise ValueError("Incomplete save")
        number, revision, data, checksum = RECORD.unpack(raw)
        if not number or checksum != self._digest(raw[:-32]):
            raise ValueError("Damaged save")
        validate(data)
        return Record(number, revision.hex(), data, index)

    def _latest(self, folder):
        best = None
        damaged = False
        if folder is not None:
            for index in (0, 1):
                try:
                    record = self._read(folder, index)
                except ValueError:
                    damaged = True
                    continue
                if record and (not best or record.number > best.number):
                    best = record
        return best, damaged

    def describe(self):
        """Public capabilities contain only score and a random stale-claim guard."""
        try:
            with self._folder() as folder:
                record, damaged = self._latest(folder)
                if folder is not None and not record and not damaged:
                    with os.scandir(folder) as files:
                        for count, entry in enumerate(files):
                            if count > MAX_FILES:
                                return {"status": "unavailable"}
                            if re.fullmatch(rf"slipstream-[a-f0-9]{{64}}-{self.slot}\.[01]", entry.name):
                                return {"status": "incompatible", "revision": ""}
        except OSError:
            return {"status": "unavailable"}
        if not record:
            return {"status": "damaged" if damaged else "empty", "revision": ""}
        return {
            "status": "backup" if damaged else "saved",
            "revision": record.revision,
            **validate(record.data),
        }

    @contextmanager
    def pinned(self, revision):
        """Keep the verified save current until the service accepts a handoff."""
        with self._folder() as folder:
            record, _ = self._latest(folder)
            if not record or revision != record.revision:
                raise ValueError("The saved flight changed. Refresh the library.")
            yield record.data

    def load(self, revision):
        with self.pinned(revision) as data:
            return data

    def save(self, data, expected):
        validate(data)
        with self._folder(write=True) as folder:
            current, damaged = self._latest(folder)
            if (not current and damaged) or expected != (current.revision if current else ""):
                raise ValueError("The saved flight changed. Refresh the library.")
            if current and current.data == data and not damaged:
                # A prior rename may have succeeded before a failed directory sync.
                os.fsync(folder)
                return current.revision
            # Always replace the other generation. Even a damaged newer file
            # can never displace the only valid copy on a failed write.
            index = 1 - current.index if current else 0
            name = f"{self.key}.{index}"
            files, staged = checked_files(self.storage, self.player, folder, writing=self)
            if name not in files and len(files) >= MAX_FILES:
                raise OSError("Player save directory is full")
            number = current.number + 1 if current else 1
            body = struct.pack("<Q8s64s", number, secrets.token_bytes(8), data)
            raw = body + self._digest(body)
            # Bound interrupted writes to one file even across build changes.
            if staged and staged != self.staging:
                os.unlink(staged, dir_fd=folder)
            publish(folder, name, self.staging, raw)
            verified = self._read(folder, index)
            if not verified or verified.data != data or verified.number != number:
                raise OSError("Could not verify flight")
            return verified.revision


def checked_files(storage, player, folder, *, writing=None):
    """Check the locked directory before a new write or a confirmed purge.

    A moved saves directory might contain only *other* builds. A new slot
    must not write alongside them until their player bindings are verified.
    """
    files = []
    staged = stage_slot = None
    known = {writing} if writing else set()
    with os.scandir(folder) as entries:
        for entry in entries:
            name = entry.name
            if name == STAGING:
                slot = None
            else:
                match = FILENAME.fullmatch(name)
                if not match:
                    raise ValueError("Unexpected file in private saves.")
                build, number, index = match.groups()
                slot = Slot(storage, player, build, int(number))
                if index != "next":
                    # The caller already checked its own generations with
                    # _latest, which permits repairing one damaged copy.
                    if slot != writing and not slot._read(folder, int(index)):
                        raise ValueError("A saved flight changed during inspection.")
                    files.append(name)
                    known.add(slot)
                    if len(files) > MAX_FILES:
                        raise OSError("Player save directory is full")
                    continue
            if staged is not None:
                raise ValueError("Unexpected staging files in private saves.")
            staged, stage_slot = name, slot
    if staged:
        raw = private_bytes(folder, staged, RECORD.size)
        if raw is None:
            raise ValueError("A staged flight changed during inspection.")
        # Never load a staging file. A complete one must match its owner,
        # including old unnamed writes for which we still know the build.
        candidates = (stage_slot,) if stage_slot else known
        if len(raw) == RECORD.size and not any(slot._digest(raw[:-32]) == raw[-32:] for slot in candidates):
            raise ValueError("Damaged or mismatched staged flight")
    return files, staged
