"""The player identity contract shared by accounts, libraries, VM units and vm_service.

A player is known everywhere by one stable internal ID from tools.launcher.accounts.
Provider issuers, subjects, names and email addresses never leave the accounts
database. Each layer checks the same facts:

- accounts issues IDs matching PLAYER and writes identity.json into the player's
  protected storage for their library instance
- standby names the player's VM unit unit(player, game) and passes ENV
- vm_service refuses to run a player VM outside that unit's runtime directory
  and records the ID in state.json
- the library offers a VM only when its state.json names the same player

Guests and the GPU worker receive no identity. Player VMs start from shared,
read-only builder images that never accepted input, and get a new disk, so no
progress, store session or profile crosses between players.
"""

import fcntl
import json
import os
import re
from contextlib import contextmanager
from pathlib import Path

from tools.launcher.library import ID
from tools.launcher.local_files import directory, private, private_bytes, publish

ENV = "VIRTAX_PLAYER_ID"
PLAYER = re.compile("u[0-9a-f]{12}")
PREFIX = "virtax-player-"
FILE = "identity.json"
STAGING = "identity.tmp"


def check(player):
    if not isinstance(player, str) or not PLAYER.fullmatch(player):
        raise ValueError("Invalid player ID")
    return player


def unit(player, game):
    """The only unit name a player's VM for this game may use."""
    if not isinstance(game, str) or not ID.fullmatch(game):
        raise ValueError("Invalid game ID")
    return f"{PREFIX}{check(player)}-{game}"


def owner(name):
    """The player who owns a unit or runtime directory name, or None for the host."""
    if not name.startswith(PREFIX):
        return None
    # Malformed names still count as a player's, so callers never mistake them for the host's.
    return name.removeprefix(PREFIX).split("-", 1)[0]


def from_environment(directory, game, environ=os.environ):
    """Return the player this VM service runs for, or None for the host owner.

    Raise when a player ID is present but the runtime directory is not that
    player's own unit, so a VM never starts without isolation.
    """
    player = environ.get(ENV) or None
    name = Path(directory).name
    if player is None:
        if name.startswith(PREFIX):
            raise ValueError("A player's VM unit needs its player ID")
        return None
    if name != unit(player, game):
        raise ValueError("A player's VM must run in its own unit")
    return player


def validate(data, player):
    if (
        not isinstance(data, dict)
        or set(data) != {"player", "role", "games"}
        or data["role"] != "player"
        or data["player"] != check(player)
        or not isinstance(data["games"], list)
        or not 1 <= len(data["games"]) <= 64
        or not all(isinstance(game, str) and ID.fullmatch(game) for game in data["games"])
    ):
        raise ValueError("Invalid player contract")
    return data


@contextmanager
def locked(storage, player, *, exclusive=False):
    """Keep the exact player directory in use until its last reader exits."""
    path = Path(storage)
    if path.name != check(player):
        raise ValueError("Wrong player directory")
    with directory(path.parent) as parent, directory(player, parent=parent) as folder:
        root = private(parent)
        current = private(folder)
        fcntl.flock(folder, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        entry = os.stat(player, dir_fd=parent, follow_symlinks=False)
        if root.st_dev != current.st_dev or not os.path.samestat(current, entry):
            raise PermissionError("Player directory changed")
        yield parent, folder


def contract_at(folder, player):
    raw = private_bytes(folder, FILE, 8192)
    if raw is None:
        # Older registrations created an empty directory before the first visit.
        if os.listdir(folder):
            raise ValueError("Missing player contract")
        return None
    return validate(json.loads(raw), player)


def publish_contract(folder, contract):
    player = check(contract["player"])
    validate(contract, player)
    if contract_at(folder, player) != contract:
        publish(folder, FILE, STAGING, json.dumps(contract).encode())


def provision(root, contract):
    """Reserve a new namespace. Never adopt an existing directory on a collision."""
    player = check(contract["player"])
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with directory(root) as parent:
        private(parent)
        os.mkdir(player, 0o700, dir_fd=parent)
        with directory(player, parent=parent) as folder:
            info = private(folder)
            try:
                publish_contract(folder, contract)
                os.fsync(parent)
            except BaseException:
                # This bound descriptor refers to the new directory even on
                # failure. Never reopen a replaced path to clean up.
                try:
                    os.unlink(FILE, dir_fd=folder)
                except FileNotFoundError:
                    pass
                entry = os.stat(player, dir_fd=parent, follow_symlinks=False)
                if os.path.samestat(info, entry):
                    os.rmdir(player, dir_fd=parent)
                raise


def write(storage, contract):
    """Publish a player's contract in their protected storage."""
    with locked(storage, contract["player"]) as (_, folder):
        publish_contract(folder, contract)


def read(storage):
    player = Path(storage).name
    with locked(storage, player) as (_, folder):
        if not (contract := contract_at(folder, player)):
            raise ValueError("Missing player contract")
        return contract
