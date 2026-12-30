"""The operator supplies a local, trusted build. Browsers see only the short game description."""

import json
import os
import re
from dataclasses import dataclass, replace
from pathlib import Path

from tools.stage import WINDOW_RUNTIMES

STATE = ("tick", "field", "score", "outcome")
REPLAY = "variant-v1"
MAX_SOURCE = 12
MAX_PATH = 16
MAX_PLAY = 32
MAX_REVIEW = 12
MAX_BYTES = 96 << 20
Move = int | tuple[int, int] | tuple[int, int, int, int]
MONITOR = (1280, 720)
ARROWS = ("Left", "Up", "Right", "Down")
KEYS = {*ARROWS, "space", "Return", "Tab", "Escape", "BackSpace", "Shift_L", "Control_L"}
RESERVED = {
    "game",
    "moment.json",
    "request",
    "reply",
    "reply.next",
    "start",
    "tmp",
    "next",
    "game.tar",
    "screen.ppm",
    "screen.tmp",
}


def window_key(key):
    return isinstance(key, str) and (key in KEYS or re.fullmatch("[a-z0-9]", key) is not None)


def move_fields(move: Move):
    if type(move) is int:
        return {"button": move}
    return {"tap" if len(move) == 2 else "drag": list(move)}


@dataclass(frozen=True)
class Bundle:
    root: Path
    title: str
    challenge: str
    controls: tuple[str, ...]
    files: tuple[str, ...]
    replay: str | None = None
    turn_limit: int | None = None
    window: str | None = None
    keys: tuple[str, ...] = ()
    tap: bool = False
    drag: bool = False

    def accepts(self, n, size=MONITOR):
        if type(n) is int:
            return 1 <= n <= len(self.controls)
        if not self.tap or not isinstance(n, (list, tuple)):
            return False
        if len(n) == 4 and self.drag and n[:2] != n[2:]:
            size = (*size, *size)
        elif len(n) != 2:
            return False
        return len(size) == len(n) and all(
            type(c) is int and 0 <= c < limit for c, limit in zip(n, size, strict=True)
        )

    def read_move(self, data, size=MONITOR) -> Move | None:
        """Allow one named input, with coordinates in the game's own window."""
        keys = data.keys() & {"button", "tap", "drag"}
        if len(keys) != 1:
            return None
        key = keys.pop()
        value = data[key]
        if key == "button":
            return value if type(value) is int and self.accepts(value) else None
        if not isinstance(value, (tuple, list)) or len(value) != (2 if key == "tap" else 4):
            return None
        return tuple(value) if self.accepts(value, size) else None

    def public(self):
        return {
            "title": self.title,
            "challenge": self.challenge,
            "controls": self.controls,
            "replay": self.replay,
            "turn_limit": self.turn_limit,
            **({"window": self.window} if self.window else {}),
            **({"keys": self.keys} if self.keys else {}),
            **({"tap": True} if self.tap else {}),
            **({"drag": True} if self.drag else {}),
            "source_limit": MAX_SOURCE,
            "path_limit": MAX_PATH,
            "review_limit": MAX_REVIEW,
        }

    @classmethod
    def description(cls, root, data):
        """Validated labels and replay contract with no executable files."""
        if not isinstance(data, dict):
            raise ValueError("Expected a game description")

        def label(value, cap):
            if (
                not isinstance(value, str)
                or not value.strip()
                or len(value) > cap
                or not value.isprintable()
            ):
                raise ValueError(f"Expected a label of 1 to {cap} printable characters")
            return value.strip()

        title = label(data.get("title"), 42)
        challenge = label(data.get("challenge"), 112)
        controls = data.get("controls")
        tap = data.get("tap", False)
        if type(tap) is not bool or (tap and not data.get("window")):
            raise ValueError("Tap input requires a game window")
        drag = data.get("drag", False)
        if type(drag) is not bool or (drag and not tap):
            raise ValueError("Drag input requires a tap-enabled game window")
        if not isinstance(controls, list) or not (0 if tap else 1) <= len(controls) <= 6:
            raise ValueError("Define one to six controls")
        controls = tuple(label(key, 16) for key in controls)
        if data.get("replay") not in (None, REPLAY):
            raise ValueError("Unknown replay contract")
        turns = data.get("turn_limit")
        if turns is not None and (type(turns) is not int or not 1 <= turns < 1 << 31):
            raise ValueError("Expected a positive integer turn_limit")
        if len({key.lower() for key in controls}) != len(controls):
            raise ValueError("Use distinct control names")
        window = data.get("window")
        if window is not None:
            if not isinstance(window, str) or window not in WINDOW_RUNTIMES:
                raise ValueError("Unknown game window runtime")
            if data.get("replay") or turns is not None:
                raise ValueError("Window capture cannot report a game variant or a turn limit")
        keys = data.get("keys", ())
        if "keys" in data and (
            not window
            or not isinstance(keys, (list, tuple))
            or len(keys) != len(controls)
            or not all(map(window_key, keys))
            or len(set(keys)) != len(keys)
        ):
            raise ValueError("Use a distinct window key for each control")
        return cls(
            root, title, challenge, controls, (), data.get("replay"), turns, window, tuple(keys), tap, drag
        )

    @classmethod
    def read(cls, folder):
        root = Path(folder).resolve()
        manifest = root / "moment.json"
        if manifest.is_symlink() or not manifest.is_file() or manifest.stat().st_size > 8192:
            raise ValueError("Supply a game directory with a small moment.json")
        data = json.loads(manifest.read_bytes())
        if not isinstance(data, dict) or data.get("format") != "moment.game/v1":
            raise ValueError("Expected moment.game/v1")
        game = cls.description(root, data)
        assets = data.get("assets", [])
        if not isinstance(assets, list) or len(assets) > 96:
            raise ValueError("Expected a list of up to 96 assets")
        for name in assets:
            if (
                not isinstance(name, str)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", name)
                or name in RESERVED
            ):
                raise ValueError("Assets need unique, unreserved filenames inside the build directory")
        if len(assets) != len(set(assets)):
            raise ValueError("Repeated asset")
        files = ("game", "moment.json", *assets)
        size = 0
        for filename in files:
            path = root / filename
            if path.is_symlink() or not path.is_file():
                raise ValueError(f"Expected a regular file named {filename}")
            size += path.stat().st_size
        if size > MAX_BYTES or not os.access(root / "game", os.X_OK):
            raise ValueError("Expected a runnable game and at most 96 MiB of files")
        return replace(game, files=files)


def variant_args(bundle, variant):
    if variant is None:
        return []
    if not bundle or bundle.replay != REPLAY or type(variant) is not int or not 0 <= variant <= 0xFFFFFFFF:
        raise ValueError("Expected a variant-v1 game and an unsigned 32-bit variant")
    return ["--variant", str(variant)]


def valid_field(value):
    return isinstance(value, str) and bool(re.fullmatch("[a-f0-9]{16}", value))


def valid_score(value):
    return type(value) is int and -(1 << 31) <= value < (1 << 31)


def observation(data, tick):
    return (
        isinstance(data, dict)
        and type(data.get("tick")) is int
        and data["tick"] == tick
        and valid_field(data.get("field"))
        and valid_score(data.get("score"))
        and data.get("outcome") in ("ready", "won", "over")
    )


def check_reply(bundle, state, tick, previous):
    if not observation(state, tick):
        raise RuntimeError("Game returned an invalid move count, score, phase or fingerprint.")
    if bundle.tap:
        size = state.get("window_size")
        if (
            not isinstance(size, list)
            or len(size) != 2
            or not all(type(n) is int and 32 <= n <= cap for n, cap in zip(size, MONITOR, strict=True))
            or (previous and size != previous.get("window_size"))
        ):
            raise RuntimeError("Missing or changed game window size.")
    if bundle.turn_limit is not None and (
        tick > bundle.turn_limit or (tick == bundle.turn_limit and state["outcome"] == "ready")
    ):
        raise RuntimeError("Game continued past the turn_limit declared in moment.json.")
    if bundle.replay:
        variant = state.get("variant")
        if (
            type(variant) is not int
            or not 0 <= variant <= 0xFFFFFFFF
            or (previous and variant != previous.get("variant"))
        ):
            raise RuntimeError("Game variant missing or changed. Check the variant-v1 SDK runner.")
