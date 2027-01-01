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

import json
import os
import re
from pathlib import Path

from tools.launcher.library import ID

ENV = "VIRTAX_PLAYER_ID"
PLAYER = re.compile("u[0-9a-f]{12}")
PREFIX = "virtax-player-"
FILE = "identity.json"


def check(player):
    if not isinstance(player, str) or not PLAYER.fullmatch(player):
        raise ValueError("Invalid player ID")
    return player


def unit(player, game):
    """The persistent unit name for this player and game."""
    if not isinstance(game, str) or not ID.fullmatch(game):
        raise ValueError("Invalid game ID")
    return f"{PREFIX}{check(player)}-{game}"


def trial_unit(player, game):
    """Disjoint from real player units, even for identical test and real IDs."""
    if game not in ("range", "slipstream"):
        raise ValueError("Expected a built-in game")
    return f"virtax-{game}-test-player-{check(player)}"


def owner(name):
    """The player who owns a unit or runtime directory name, or None for the host."""
    if not name.startswith(PREFIX):
        return None
    # Malformed names still count as a player's, so callers never mistake them for the host's.
    return name.removeprefix(PREFIX).split("-", 1)[0]


def from_environment(directory, game, environ=os.environ):
    """Return the player this VM service runs for, or None for the host owner.

    A disposable test identity also requires the capacity mode and its
    owner process. Both forms require the matching game and exact player ID.
    """
    player = environ.get(ENV) or None
    name = Path(directory).name
    if re.match("virtax-(?:range|slipstream)-test-player-", name):
        # Only the bounded test runner can use a disposable player unit.
        # Never make a persistent player unit follow a test process.
        owner = environ.get("VIRTAX_GAME_TEMPORARY_OWNER", "")
        if (
            environ.get("VIRTAX_CAPACITY_TRIAL") != "1"
            or not owner.isdecimal()
            or int(owner) <= 1
            or name != trial_unit(player, game)
        ):
            raise ValueError("Expected a disposable player trial")
        return player
    if player is None:
        if name.startswith(PREFIX):
            raise ValueError("A player's VM unit needs its player ID")
        return None
    if name != unit(player, game):
        raise ValueError("A player's VM must run in its own unit")
    return player


def write(storage, contract):
    """Publish a player's contract (player, role, games) in their protected storage."""
    check(contract.get("player"))
    path = Path(storage) / FILE
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(contract))
    tmp.chmod(0o600)
    os.replace(tmp, path)


def read(storage):
    data = json.loads((Path(storage) / FILE).read_text())
    check(data.get("player"))
    return data
