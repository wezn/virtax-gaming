"""Choose among trusted local builds without giving a browser access to filesystem paths."""

import asyncio
import re
import secrets
from dataclasses import dataclass

from .admission import Refused
from .bundle import Bundle
from .game import ROOT, build_id

MAX_GAMES = 8


@dataclass(frozen=True)
class Catalogue:
    default: str
    builds: dict[str, Bundle | None]
    staged: frozenset[str] = frozenset()

    @classmethod
    def load(cls, primary, extras):
        """The operator declares directories at startup. Freeze their identities for this process."""
        if len(extras) > MAX_GAMES:
            raise ValueError(f"Choose at most {MAX_GAMES} games including the examples")
        default = build_id(primary)
        builds = {default: primary}
        for pack in (None, Bundle.read(ROOT / ".build/startrail"), *(Bundle.read(p) for p in extras)):
            builds.setdefault(build_id(pack), pack)
        if len(builds) > MAX_GAMES:
            raise ValueError(f"Choose at most {MAX_GAMES} games including the examples")
        return cls(default, builds)

    def initial(self, snapshot):
        current = self.default
        if snapshot and snapshot.meta.get("switched_from") == self.default:
            current = snapshot.meta["point"]["build"]
            if current not in self.builds:
                raise ValueError(
                    "The protected game is unavailable. Restore its original build and configuration."
                )
        return self.builds[current]

    def choices(self):
        return [
            {
                "build": key,
                "title": pack.title if pack else "Neon Quay",
                "controls": list(pack.controls) if pack else ["Stir tide", "Dash"],
                "replay": bool(not pack or pack.replay),
                "default": key == self.default,
                "staged": key in self.staged,
            }
            for key, pack in self.builds.items()
        ]

    def verified(self, key):
        if not isinstance(key, str) or key not in self.builds:
            raise Refused("Choose a game from this studio.", 400)
        candidate = self.builds[key]
        try:
            if candidate and Bundle.read(candidate.root) != candidate:
                raise ValueError("Game description changed")
            if build_id(candidate) != key:
                raise ValueError("Game files changed")
        except (ValueError, OSError) as exc:
            raise Refused("The game changed on disk. Check its files and restart the studio.") from exc
        return candidate


def choices(state):
    if state.get("room") or state.get("archived"):
        raise ValueError("End the room and close any saved review before choosing a game.")
    if state.get("stage") == "error":
        raise ValueError("The game failed to start. Check the studio and ptm health.")
    if state.get("stage") != "ready" or not state.get("games"):
        raise ValueError("The game is starting. Wait for ptm health to report ready, then retry.")
    return state["games"]


def request(state, prefix):
    matches = [g["build"] for g in choices(state) if g["build"].startswith(prefix)]
    if not re.fullmatch(r"[0-9a-f]{8,64}", prefix) or len(matches) != 1:
        raise ValueError("Choose at least eight unique build digits from ptm games.")
    return {
        "op": "switch-game",
        "build": matches[0],
        "version": state["source_version"],
        "source": state["source"]["sha"],
        "tick": state["source"]["tick"],
    }


async def switch(studio, body):
    """Keep the current source and OBS frame live until the new game has a verified first capture."""
    if not studio.games or studio.room or studio.inspection or studio.saved_session or studio.archived:
        raise Refused("End the room and close any saved review before choosing a game.")
    current = studio.source
    if (
        type(body.get("version")) is not int
        or body["version"] != studio.source_version
        or type(body.get("tick")) is not int
        or body["tick"] != current.state["tick"]
        or body.get("source") != current.frame.sha
    ):
        raise Refused("The source changed. Choose a game again.")
    key = body.get("build")
    new_board = body.get("op") == "new-board"
    if new_board:
        if key != current.build or not getattr(studio.engine, "fresh_boards", False):
            raise Refused("Open the current Startrail challenge to choose a new board.")
    elif key == current.build:
        raise Refused("This game is already open. Use Restart to reset it.")
    pack = await asyncio.to_thread(studio.games.verified, key)
    engine = studio.engine
    before = engine.bundle
    candidate = None
    # No room exists and creator actions are serialized. An engine only needs
    # its new bundle while starting the candidate. Views still use studio.bundle.
    engine.bundle = pack
    try:
        if new_board:
            # Startrail uses the two low bits for the outer stars. Change
            # at least one even if the random terrain would look similar.
            layout = (current.state["variant"] & 3) ^ (1 + secrets.randbelow(3))
            candidate = await engine.start(variant=(secrets.randbits(30) << 2) | layout)
        else:
            candidate = await engine.start()
        if candidate.build != key or candidate.state["outcome"] != "ready":
            raise Refused("The selected build did not start at a playable position.")
        initial = await candidate.capture()
    except BaseException:
        engine.bundle = before
        if candidate:
            await candidate.retire()
        raise
    old = (studio.begin, studio.previous)
    studio.bundle = pack
    studio.source = candidate
    studio.begin = initial
    studio.previous = None
    if not new_board:
        studio.check_run = None
    studio.source_version += 1
    candidate.changed = studio.notify
    studio.notify()
    await current.retire()
    for point in old:
        if point:
            await engine.retired.abandon(point.name, checkpoint=True)
