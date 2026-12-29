"""The operator supplies a local, trusted build. Browsers see only the short game description."""

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

STATE = ("tick", "field", "score", "outcome")
MAX_SOURCE = 12
MAX_PATH = 16
MAX_PLAY = 32
MAX_REVIEW = 12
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


@dataclass(frozen=True)
class Bundle:
    root: Path
    title: str
    challenge: str
    controls: tuple[str, ...]
    files: tuple[str, ...]

    def accepts(self, n):
        return type(n) is int and 1 <= n <= len(self.controls)

    def public(self):
        return {
            "title": self.title,
            "challenge": self.challenge,
            "controls": self.controls,
            "source_limit": MAX_SOURCE,
            "path_limit": MAX_PATH,
            "review_limit": MAX_REVIEW,
        }

    @classmethod
    def read(cls, folder):
        root = Path(folder).resolve()
        manifest = root / "moment.json"
        if manifest.is_symlink() or not manifest.is_file() or manifest.stat().st_size > 8192:
            raise ValueError("Supply a game directory with a small moment.json")
        data = json.loads(manifest.read_bytes())
        if not isinstance(data, dict) or data.get("format") != "moment.game/v1":
            raise ValueError("Expected moment.game/v1")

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
        if not isinstance(controls, list) or not 1 <= len(controls) <= 6:
            raise ValueError("Define one to six controls")
        controls = tuple(label(key, 16) for key in controls)
        if len({key.lower() for key in controls}) != len(controls):
            raise ValueError("Use distinct control names")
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
        if size > 96 * 1024 * 1024 or not os.access(root / "game", os.X_OK):
            raise ValueError("Expected a runnable game and at most 96 MiB of files")
        return cls(root, title, challenge, controls, files)
