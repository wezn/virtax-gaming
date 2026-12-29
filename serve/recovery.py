"""Recover immutable moments from a stopped GPU studio without persisting browser credentials."""

import asyncio
import contextlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from . import results
from .bundle import Bundle
from .game import build_id
from .library import KEY, describe, fingerprint, point_from
from .storage import atomic_json, regular, sync_dir

FORMAT = "moment.room/v1"
# Older releases must refuse to open this as a playable room after a rollback.
FINAL = "moment.room-final/v1"
LEASE = r"ptm-[0-9a-f]{10}"


class UncertainWrite(OSError):
    """A rename may have completed before the final directory sync failed."""


def record(point):
    return describe(point) | {"name": point.name}


@dataclass(frozen=True)
class Snapshot:
    path: Path
    meta: dict

    @property
    def prefix(self):
        return self.path.stem

    @property
    def final(self):
        return self.meta["format"] == FINAL

    @property
    def points(self):
        names = [self.meta["begin"]["name"], self.meta["point"]["name"]]
        names.extend(r["point"]["name"] for r in self.meta["reports"])
        return set(names)

    @classmethod
    def read(cls, path):
        if (
            not re.fullmatch(LEASE + r"\.room", path.name)
            or not regular(path)
            or path.stat().st_size > 12 << 20
            or path.stat().st_mode & 0o077
        ):
            raise ValueError("Invalid room recovery file")
        try:
            state = json.loads(path.read_bytes())
            if (
                not isinstance(state, dict)
                or state.get("format") not in (FORMAT, FINAL)
                or state.get("metadata_sha256") != fingerprint(state)
                or state.get("prefix") != path.stem
            ):
                raise ValueError(f"Cannot verify recovery record {path.name}")
            item = cls(path, state)
            if (
                type(state["port"]) is not int
                or not 1024 <= state["port"] <= 65535
                or not all(type(state[k]) is int and state[k] >= 0 for k in ("joined", "runs"))
                or type(state.get("auto_collect", False)) is not bool
                or state.get("engine", "Virtax GPU") not in ("Virtax GPU", "Software replay")
                or not isinstance(state["prompt"], str)
                or not isinstance(state["home"], str)
                or ("switched_from" in state and not re.fullmatch("[a-f0-9]{64}", state["switched_from"]))
                or not isinstance(state["reports"], list)
                or len(state["reports"]) > 6
                or len(item.points) != 2 + len(state["reports"])
                or any(not re.fullmatch(item.prefix + "-p[0-9a-f]{6}", name) for name in item.points)
                or any(not re.fullmatch(KEY, r["id"]) for r in state["reports"])
                or len({r["id"] for r in state["reports"]}) != len(state["reports"])
                or any(
                    not isinstance(r["note"], str)
                    or len(r["note"]) > 240
                    or not isinstance(r["author"], str)
                    or type(r["when"]) is not int
                    for r in state["reports"]
                )
                or any(r.get("verification", "untested") not in results.VERDICTS for r in state["reports"])
                or (
                    item.final
                    and (not state["reports"] or any("verification" not in r for r in state["reports"]))
                )
            ):
                raise ValueError("Unexpected points or reports in recovery")
            build = state["point"]["build"]
            points = [state["begin"], state["point"], *(r["point"] for r in state["reports"])]
            if not re.fullmatch("[a-f0-9]{64}", build) or any(
                p["build"] != build or not isinstance(p["state"], dict) for p in points
            ):
                raise ValueError("Inconsistent game build or state in recovery")
            if "game" in state:
                item.description()
            datetime.fromisoformat(state["saved"])
        except (KeyError, TypeError, IndexError, AttributeError, RecursionError) as exc:
            raise ValueError("Malformed room recovery file") from exc
        return item

    async def check_game(self, bundle):
        actual = await asyncio.to_thread(build_id, bundle)
        if actual != self.meta["point"]["build"] or actual != self.meta["begin"]["build"]:
            raise ValueError(
                "Saved room belongs to a different game build. Use the original --game directory."
            )

    def extract(self, game):
        """Rebuild a data-only test batch without opening or changing the worker."""
        meta = self.meta
        if not meta["reports"]:
            raise ValueError("This protected room has no submitted runs")
        try:
            start = point_from(meta["point"], meta["point"]["name"])
            reports = []
            for row in meta["reports"]:
                point = point_from(row["point"], row["point"]["name"])
                # Explicit allowlist. Never pass journal records, worker names,
                # monitor JPEGs or the VM metadata into Results.
                info = {key: row[key] for key in ("id", "author", "note", "when")}
                info["verification"] = row.get("verification", "untested")
                reports.append((info, point))
            return results.batch(
                game,
                start,
                reports,
                engine=meta.get("engine", "Virtax GPU"),
                prompt=meta["prompt"],
                joined=meta["joined"],
                runs=meta["runs"],
            )
        except (IndexError, KeyError, TypeError, AttributeError) as exc:
            raise ValueError("Incomplete protected playtest") from exc

    def description(self):
        if self.meta["game"] is None:
            return None
        return Bundle.description(self.path.parent, self.meta["game"])


def available(owners):
    if owners.is_symlink():
        raise ValueError("Unexpected worker state directory")
    for path in sorted(owners.glob("ptm-*.room")):
        yield Snapshot.read(path)


def for_port(owners, port):
    matches = [x for x in available(owners) if x.meta["port"] == port]
    if len(matches) > 1:
        raise RuntimeError("More than one saved room for this studio port. Check ./ptm recoveries.")
    return matches[0] if matches else None


def listing(owners):
    for item in available(owners):
        m = item.meta
        status = "  expired, awaiting final save" if item.final else ""
        print(
            f"{item.prefix}  port {m['port']}  {m['saved'][:16]} UTC  {len(m['reports'])} reports{status}"
        )


class Journal:
    def __init__(self, path, port):
        self.path = path
        self.port = port

    async def write(self, room, reports, *, auto_collect=None, final=False):
        """Called under the room's handback lock, before acknowledging a return."""
        game = getattr(room.engine, "bundle", None)
        state = {
            "format": FINAL if final else FORMAT,
            "port": self.port,
            "saved": datetime.now(UTC).isoformat(),
            "prefix": room.engine.prefix,
            "home": str(room.engine.home),
            "game": game.public() if game else None,
            "engine": getattr(room.engine, "label", "Virtax GPU"),
            "prompt": room.prompt,
            "joined": room.count,
            "runs": room.runs,
            "begin": record(room.studio.begin),
            "point": record(room.point),
            "reports": [results.describe(r, game) | {"point": record(r.point)} for r in reports],
        }
        if final and (not state["reports"] or room.active):
            raise ValueError("Only an expired playtest with pending reports can be finalized")
        if auto_collect is None:
            auto_collect = getattr(room, "collection", None) and room.collection.enabled
        if auto_collect:
            state["auto_collect"] = True
        if room.studio.games and room.studio.games.default != room.point.build:
            state["switched_from"] = room.studio.games.default
        state["metadata_sha256"] = fingerprint(state)

        def commit():
            try:
                atomic_json(self.path, state)
            except OSError as exc:
                # If the rename already happened, do not discard any points it
                # references. A second successful directory sync confirms it.
                try:
                    if (
                        self.path.exists()
                        and Snapshot.read(self.path).meta["metadata_sha256"] == state["metadata_sha256"]
                    ):
                        sync_dir(self.path.parent)
                        return
                except (OSError, ValueError) as check:
                    raise UncertainWrite("Cannot confirm the recovery journal on disk") from check
                raise exc

        writing = asyncio.create_task(asyncio.to_thread(commit))
        try:
            await asyncio.shield(writing)
        except asyncio.CancelledError:
            # Keep the handback lock until the writer has finished. A late
            # rename must never resurrect a room after clear().
            with contextlib.suppress(Exception):
                await writing
            raise

    def clear(self):
        if self.path.exists():
            self.path.unlink()
            sync_dir(self.path.parent)
