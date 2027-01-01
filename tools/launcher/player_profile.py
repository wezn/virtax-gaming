"""One offline, simulated launcher for the built-in Slipstream guest.

Only a synthetic account marker and a count of successful boots persist.
No passwords, store tokens, executable paths or guest directories are inputs.
"""

import fcntl
import hashlib
import os
import re
import struct
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from tools.launcher import identity
from tools.launcher.local_files import directory, private, private_bytes, publish

NAME = "simulated-slipstream"
GAME = "slipstream"
LABEL = "Offline simulated launcher"
ENV = "VIRTAX_PLAYER_LAUNCHER"
STORAGE = "VIRTAX_PLAYER_STORAGE"
FILE = NAME + ".bin"
STAGING = ".launcher-next"
BODY = struct.Struct("<32sI")
SIZE = BODY.size + 32
LIMIT = 2_147_483_647
GUEST = "/run/virtax-simulated"
SETUP = "umask 077; mkdir -m 700 /run/virtax-simulated"
RECEIPT = f"cd {GUEST} && head -c 78 receipt && rm receipt"

# This script is a fixed part of the guest launch. Never interpolate an
# account, browser field or host path into it. The ordinary Mesa wrapper
# becomes 'play' and can run only after a valid simulated launcher receipt.
WRAPPER = r"""
cd /opt/quay
chmod 700 game
mv game play
cat > game <<'LAUNCHER'
#!/bin/sh
set -eu
umask 077
profile=/run/virtax-simulated
chmod 600 "$profile/request"
read -r account count < "$profile/request"
rm "$profile/request"
if test "$account" = new && test "$count" = 0; then
    account=$(od -An -v -N32 -tx1 /dev/urandom | tr -d ' \n')
else
    case "$count" in ''|*[!0-9]*) exit 1;; esac
    test "$count" -gt 0 && test "$count" -lt 2147483647 || exit 1
fi
case "$account" in *[!a-f0-9]*) exit 1;; esac
test "$(printf '%s' "$account" | wc -c)" -eq 64
printf '%s %d\n' "$account" "$((count + 1))" > "$profile/receipt"
unset account count profile
exec ./play "$@"
LAUNCHER
"""


def configured(value):
    if value == "off":
        return None
    if value != NAME:
        raise ValueError(
            "Unsupported player launcher. Only the offline Slipstream simulation is available."
        )
    return NAME


@dataclass(frozen=True, repr=False)
class Record:
    marker: bytes
    launches: int

    def __post_init__(self):
        if len(self.marker) != 32 or not any(self.marker) or not 1 <= self.launches <= LIMIT:
            raise ValueError("Invalid simulated launcher receipt")

    def encode(self, player):
        body = BODY.pack(self.marker, self.launches)
        domain = f"virtax/{NAME}/v1/{identity.check(player)}/".encode()
        return body + hashlib.sha256(domain + body).digest()


def decode(raw, player):
    if len(raw) == SIZE:
        record = Record(*BODY.unpack_from(raw))
        if record.encode(player) == raw:
            return record
    raise ValueError("Damaged or mismatched simulated launcher profile")


def read(folder, player):
    raw = private_bytes(folder, FILE, SIZE)
    return None if raw is None else decode(raw, player)


def validate_files(folder, player):
    if set(os.listdir(folder)) - {FILE, STAGING}:
        raise ValueError("Unexpected profile data. Inspect it privately.")
    # An interrupted write can leave a prefix. A complete staging file
    # must belong to this player too, but is never promoted on restart.
    staged = private_bytes(folder, STAGING, SIZE)
    if staged and len(staged) == SIZE:
        decode(staged, player)
    return read(folder, player)


class Profile:
    """One permission-checked profile lease for the lifetime of a player service."""

    def __init__(self, storage, player):
        self.storage = Path(storage)
        self.player = identity.check(player)
        if not self.storage.is_absolute() or self.storage.name != player or ".." in self.storage.parts:
            raise ValueError("Expected this player's private directory")
        self.root = self.folder = self.current = self.pending = None

    def environment(self, player, game):
        if player != self.player or game != GAME:
            raise ValueError("A simulated launcher needs its own player and game")
        return {ENV: NAME, STORAGE: self.storage}

    @contextmanager
    def locked(self):
        if self.folder is not None:
            raise ValueError("Profile already open")
        with identity.locked(self.storage, self.player) as (_, root):
            contract = identity.contract_at(root, self.player)
            if not contract or GAME not in contract["games"]:
                raise ValueError("No grant for this private launcher")
            try:
                os.mkdir("profiles", 0o700, dir_fd=root)
                os.fsync(root)
            except FileExistsError:
                pass
            with directory("profiles", parent=root) as folder:
                if private(folder).st_dev != os.fstat(root).st_dev:
                    raise PermissionError("Unexpected profile directory")
                fcntl.flock(folder, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.current = validate_files(folder, self.player)
                self.root, self.folder = root, folder
                try:
                    yield self
                finally:
                    self.root = self.folder = self.current = self.pending = None

    def verify_lease(self):
        # A new guest may be created long after the first boot. Do not send
        # or publish a record if its player root, directory or grant changed.
        with identity.locked(self.storage, self.player) as (_, root):
            if (
                not os.path.samestat(os.fstat(self.root), os.fstat(root))
                or not os.path.samestat(
                    private(self.folder), os.stat("profiles", dir_fd=root, follow_symlinks=False)
                )
                or GAME not in (identity.contract_at(root, self.player) or {}).get("games", ())
                or validate_files(self.folder, self.player) != self.current
            ):
                raise ValueError("The private launcher profile changed during boot")

    async def stage(self, engine, vm):
        if self.folder is None or self.pending is not None:
            raise ValueError("Missing exclusive profile lease")
        try:
            # The worker reports the serial on the network, and its name on
            # the machine. Require a dedicated catalog in a single inventory.
            inventory = await engine.api()
            # The local worker also creates an unused offline "lab" network.
            (network,) = [n for n in inventory["networks"] if n["name"] == engine.prefix]
            (machine,) = inventory["machines"]
            (disk,) = inventory["disks"]
            if (
                not engine.net_serial
                or machine["network"] != engine.prefix
                or machine["name"] != vm
                or machine["disk"] != vm
                or machine["data"] is not None
                or disk["name"] != vm
                or disk["machine"] != vm
                or inventory["points"] != []
                or network["serial"] != engine.net_serial
                or any(n["internet"] is not False for n in inventory["networks"])
            ):
                raise ValueError
            await engine.script(vm, SETUP)
            self.verify_lease()
            raw = b"new 0\n"
            if self.current:
                raw = f"{self.current.marker.hex()} {self.current.launches}\n".encode("ascii")
            # No profile bytes in argv, environment, logs or host scratch files.
            with os.fdopen(os.memfd_create("simulated-launch"), "wb") as source:
                source.write(raw)
                source.flush()
                path = Path(f"/proc/{os.getpid()}/fd/{source.fileno()}")
                await engine.send(vm, path, GUEST + "/request")
        except Exception:
            raise RuntimeError("Could not prepare the offline simulation") from None
        return WRAPPER

    async def receive(self, engine, vm):
        if self.folder is None or self.pending is not None:
            raise ValueError("Missing exclusive profile lease")
        try:
            reply = await engine.script(vm, RECEIPT, timeout=3)
            match = re.fullmatch(r"([0-9a-f]{64}) ([1-9][0-9]{0,9})\n", reply)
            if not match:
                raise ValueError
            record = Record(bytes.fromhex(match[1]), int(match[2]))
            if self.current:
                if record.marker != self.current.marker or record.launches != self.current.launches + 1:
                    raise ValueError
            elif record.launches != 1:
                raise ValueError
            self.pending = record
        except Exception:
            raise RuntimeError("The simulated launcher could not verify this profile") from None

    def commit(self):
        if self.folder is None or not self.pending:
            raise ValueError("Missing verified launcher receipt")
        self.verify_lease()
        publish(self.folder, FILE, STAGING, self.pending.encode(self.player))
        if read(self.folder, self.player) != self.pending:
            raise ValueError("Could not verify the private launcher profile")
        self.current, self.pending = self.pending, None


def from_environment(player, game, environ):
    name = environ.pop(ENV, None)
    storage = environ.pop(STORAGE, None)
    if name is None and storage is None:
        return None
    if name != NAME or not storage or not player or game != GAME:
        raise ValueError("Unsupported private launcher configuration")
    return Profile(storage, player)
