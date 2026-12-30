"""Explicit, lightweight playtest collections. Only fixtures cross the download boundary."""

import hashlib
import io
import json
import re
import shutil
import zipfile
from datetime import UTC, datetime
from pathlib import Path

from tools.stage import WINDOW_RUNTIMES

from . import cases, replay
from .admission import Refused
from .bundle import MAX_PATH, REPLAY, STATE, Bundle, observation
from .library import StorageFull, fingerprint
from .storage import LOCAL, atomic_json, directory, gib_setting, locked_dir, record_count, regular, sync_dir

FOLDER = LOCAL / "results"
FORMAT = "moment.results/v1"
SUITE = "moment.selection/v1"  # Temporary, never written to the results directory.
TRACE = "moment.inputs/v1"
KEY = r"[a-f0-9]{16}"
MAX_SETS = 256
MAX_SIZE = 96 << 10
NAMES = {cases.SCHEMA: "neon-quay", replay.FORMAT: "replay", TRACE: "inputs"}
VERDICTS = ("untested", "fixed", "failed", "diverged", "reproduced")


def pack_json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def identity(data):
    return hashlib.sha256(pack_json(data)).hexdigest()[:16]


def verdict(report, game):
    if report.final_verdict:
        return report.final_verdict
    original = report.results.get("original", {})
    patch = report.results.get("patched", {})
    if report.results.get("diverged"):
        return "diverged"
    if game and original.get("passed"):
        return "reproduced"
    if patch.get("tested"):
        return "fixed" if patch.get("passed") and patch["blocked"] == patch["tested"] else "failed"
    return "untested"


def describe(report, game):
    return {
        "id": report.id,
        "author": report.author,
        "note": report.note,
        "when": report.when,
        "verification": verdict(report, game),
    }


def capture(room, request, *, final=False):
    """Take a consistent, detached copy before yielding to the filesystem."""
    if (
        not room
        or room.closed
        or room.preparing
        or (not final and not room.active)
        or request.get("room") != room.access.id
    ):
        raise Refused("Choose the current playtest first.")
    if not room.reports:
        raise Refused("Wait for a player to send a run.")
    if room.pending or request.get("reports") != list(reversed(room.reports)):
        raise Refused("The returns changed. Check the latest reports before saving.")
    game = room.engine.bundle
    return batch(
        game,
        room.point,
        ((describe(r, game), r.point) for r in room.reports.values()),
        engine=room.engine.label,
        prompt=room.prompt,
        joined=room.count,
        runs=room.runs,
    )


def batch(game, start, reports, *, engine, prompt, joined, runs):
    """Use the same fixture conversion for a live room and a stopped recovery."""
    rows = []
    for info, point in reports:
        try:
            if not game:
                fixture = cases.export(start, point)
            elif game.replay:
                fixture = replay.export(game, start, point)
            else:
                fixture = cases.trace(start, point)
        except (KeyError, TypeError, ValueError) as exc:
            raise Refused(
                "Could not validate a return. Its playable copy is still available.", 503
            ) from exc
        rows.append({**info, "fixture": fixture})
    return {
        "title": game.title if game else "Neon Quay",
        "controls": list(game.controls) if game else [],
        **({"window": game.window} if game and game.window else {}),
        **({"tap": True} if game and game.tap else {}),
        **({"drag": True} if game and game.drag else {}),
        "prompt": prompt,
        "engine": engine,
        "joined": joined,
        "runs": runs,
        "reports": rows,
    }


def check_trace(data, pack):
    if set(data) != {"format", "game_sha256", "start", "steps", "observed", "pixels"}:
        raise ValueError("Invalid input trace")
    steps = data["steps"]
    tick = data["start"]["tick"]
    if (
        type(tick) is not int
        or not 0 <= tick
        or not isinstance(steps, list)
        or not 1 <= len(steps) <= MAX_PATH
        or not observation(data["start"], tick)
        or not observation(data["observed"], tick + len(steps))
        or set(data["start"]) != set(STATE)
        or set(data["observed"]) != set(STATE)
        or set(data["pixels"]) != {"start", "observed"}
        or not all(re.fullmatch("[0-9a-f]{64}", v) for v in (data["game_sha256"], *data["pixels"].values()))
    ):
        raise ValueError("Invalid input trace")
    for offset, step in enumerate(steps):
        if (
            set(step) not in ({"at", "button"}, {"at", "tap"}, {"at", "drag"})
            or type(step["at"]) is not int
            or step["at"] != tick + offset
            or pack.read_move(step) is None
        ):
            raise ValueError("Invalid input trace")


def validate(meta, key):
    try:
        if (
            meta["format"] != FORMAT
            or not re.fullmatch(KEY, key)
            or meta["metadata_sha256"] != fingerprint(meta)
            or identity(meta["data"]) != key
        ):
            raise ValueError("Playtest checksum mismatch")
        datetime.fromisoformat(meta["saved"])
        data = meta["data"]
        rows = data["reports"]
        if (
            not isinstance(rows, list)
            or not 1 <= len(rows) <= 6
            or not all(isinstance(data[k], str) for k in ("title", "prompt", "engine"))
            or not all(type(data[k]) is int and data[k] >= 0 for k in ("runs", "joined"))
            or not isinstance(data["controls"], list)
            or len(data["controls"]) > 6
            or not all(isinstance(c, str) for c in data["controls"])
        ):
            raise ValueError("Invalid playtest")
        example = rows[0]["fixture"]
        kind = example["format"]
        tap = data.get("tap", False)
        if type(tap) is not bool or (tap and (kind != TRACE or data.get("window") not in WINDOW_RUNTIMES)):
            raise ValueError("Invalid playtest controls")
        drag = data.get("drag", False)
        if type(drag) is not bool or (drag and not tap):
            raise ValueError("Invalid playtest controls")
        game = Bundle(
            Path("."),
            data["title"],
            data["prompt"],
            tuple(data["controls"]),
            (),
            replay=REPLAY if kind == replay.FORMAT else None,
            window=data.get("window"),
            tap=tap,
            drag=drag,
        )
        for row in rows:
            item = row["fixture"]
            if (
                not re.fullmatch("[0-9a-f]{10}", row["id"])
                or not isinstance(row["note"], str)
                or len(row["note"]) > 240
                or not isinstance(row["author"], str)
                or type(row["when"]) is not int
                or row["verification"] not in VERDICTS
                or item["format"] != kind
                or item["game_sha256"] != example["game_sha256"]
                or item["start"] != example["start"]
                or len(pack_json(item)) > 8192
            ):
                raise ValueError("Invalid result")
            if kind == cases.SCHEMA:
                cases.validate(item)
            elif kind == replay.FORMAT:
                replay.validate(game, item)
            elif kind == TRACE:
                check_trace(item, game)
            else:
                raise ValueError("Unknown fixture type")
    except (KeyError, TypeError, IndexError, AttributeError, RecursionError) as exc:
        raise ValueError("Incomplete playtest results") from exc


def path_for(key):
    if not isinstance(key, str) or not re.fullmatch(KEY, key):
        raise ValueError("Choose a result ID from ptm results")
    return directory(FOLDER) / (key + ".json")


def read_file(path):
    if (
        not regular(path)
        or path.stat().st_size > MAX_SIZE
        or path.stat().st_mode & 0o077
        or not re.fullmatch(KEY + r"\.json", path.name)
    ):
        raise ValueError("Unexpected results file")
    try:
        meta = json.loads(path.read_bytes())
        validate(meta, path.stem)
    except RecursionError as exc:
        raise ValueError("Malformed results file") from exc
    return meta


def read(key):
    return read_file(path_for(key))


def selection(identifier):
    """Read one immutable set, or assemble a temporary suite of explicitly selected sets."""
    if not isinstance(identifier, str) or "," not in identifier:
        return read(identifier)
    keys = identifier.split(",")
    if (
        len(keys) > cases.MAX_CASES
        or any(not re.fullmatch(KEY, key) for key in keys)
        or len(set(keys)) != len(keys)
    ):
        raise Refused(f"Choose up to {cases.MAX_CASES} different saved batches.", 400)
    records = [read(key) for key in sorted(keys)]
    header = records[0]["data"]
    example = header["reports"][0]["fixture"]
    if example["format"] == TRACE:
        raise Refused("Only runnable tests can be combined.")
    reports = {}
    batches = []
    for meta in records:
        data = meta["data"]
        first = data["reports"][0]["fixture"]
        if (
            data["title"] != header["title"]
            or data["controls"] != header["controls"]
            or first["format"] != example["format"]
            or first["game_sha256"] != example["game_sha256"]
        ):
            raise Refused("Choose test batches recorded on the same game build.")
        summary = view(meta)
        batches.append({k: summary[k] for k in ("id", "prompt", "reports", "tests", "saved")})
        for row in data["reports"]:
            # A manual save and a later full batch can contain the same report
            # with a different verification status. Count the submission once.
            mark = (row["id"], row["when"], row["author"], row["note"], pack_json(row["fixture"]))
            reports.setdefault(mark, {**row, "prompt": data["prompt"]})
    combined = {
        "format": SUITE,
        "data": {**header, "reports": list(reports.values())},
        "batches": batches,
        "selection": ",".join(sorted(keys)),
    }
    if len(fixtures(combined)) > cases.MAX_CASES:
        raise Refused(f"Choose fewer batches. A suite holds up to {cases.MAX_CASES} distinct tests.")
    return combined


def save(data):
    key = identity(data)
    path = path_for(key)
    with locked_dir(FOLDER):
        if path.exists() or path.is_symlink():
            if read_file(path)["data"] != data:
                raise ValueError("These results conflict with an existing file")
            # The preceding attempt may have renamed the file successfully
            # but failed its directory fsync. Retry that barrier before use.
            sync_dir(FOLDER)
            return key
        if record_count(FOLDER) >= MAX_SETS:
            raise StorageFull("Results storage is full. Remove a saved set before saving another.")
        if shutil.disk_usage(FOLDER).free < gib_setting("PTM_RESERVE_GIB", 4) + MAX_SIZE:
            raise StorageFull("Not enough free disk space for these results.")
        meta = {"format": FORMAT, "saved": datetime.now(UTC).isoformat(), "data": data}
        meta["metadata_sha256"] = fingerprint(meta)
        validate(meta, key)
        if len(pack_json(meta)) > MAX_SIZE:
            raise ValueError("Result set too large")
        atomic_json(path, meta)
    return key


def save_verified(data):
    """A destructive operation must see the original reports back from disk first."""
    key = save(data)
    if read(key)["data"] != data:
        raise ValueError("Saved results changed before confirmation")
    return key


def forget(key, confirm):
    path = path_for(key)
    if key != confirm:
        raise Refused("Confirm the results to remove.", 400)
    with locked_dir(FOLDER):
        read_file(path)
        path.unlink()
        sync_dir(FOLDER)


def fixtures(meta):
    # Identical test cases run once in CI. Their individual reports remain private.
    return list(dict.fromkeys(pack_json(row["fixture"]) for row in meta["data"]["reports"]))


def one_fixture(meta, number):
    tests = fixtures(meta)
    if type(number) is not int or not 1 <= number <= len(tests):
        raise Refused("No saved test with this number.", 404)
    return tests[number - 1]


def move_labels(data, case):
    labels = []
    for step in case.get("steps", []):
        if "drag" in step:
            x, y, end_x, end_y = step["drag"]
            labels.append(f"Drag {x}, {y} → {end_x}, {end_y}")
        elif "tap" in step:
            labels.append(f"Tap {step['tap'][0]}, {step['tap'][1]}")
        else:
            labels.append(data["controls"][step["button"] - 1])
    return labels


def feedback(meta, number):
    """Map the one-based ZIP and JUnit test number back to its private submissions."""
    selected = one_fixture(meta, number)
    data = meta["data"]
    case = json.loads(selected)
    return {
        "test": number,
        "power": case["observed"].get("power"),
        "moves": move_labels(data, case),
        "reports": [
            {
                "author": row["author"],
                "note": row["note"],
                "when": row["when"],
                "prompt": row.get("prompt", data["prompt"]),
            }
            for row in data["reports"]
            if pack_json(row["fixture"]) == selected
        ],
    }


def view(meta, *, detail=False):
    data = meta["data"]
    first = data["reports"][0]["fixture"]
    unique = fixtures(meta)
    if meta["format"] == SUITE:
        return {
            "id": meta["selection"],
            "suite_id": identity(meta["selection"]),
            "batches": meta["batches"],
            "title": data["title"],
            "build": first["game_sha256"],
            "runnable": True,
            "supports_pixels": first["format"] == replay.FORMAT,
            "reports": len(data["reports"]),
            "tests": len(unique),
        }
    result = {k: data[k] for k in ("title", "prompt", "engine", "runs", "joined")}
    result.update(
        id=identity(data),
        saved=meta["saved"],
        build=first["game_sha256"],
        tick=first["start"]["tick"],
        reports=len(data["reports"]),
        tests=len(unique),
        runnable=first["format"] != TRACE,
    )
    if detail:
        result["supports_pixels"] = first["format"] == replay.FORMAT
        result["items"] = []
        for report in data["reports"]:
            case = report["fixture"]
            observed = case["observed"]
            item = {k: report[k] for k in ("id", "author", "note", "when", "verification")}
            item.update(
                test=unique.index(pack_json(case)) + 1,
                outcome=observed["outcome"],
                power=observed.get("power"),
                score=None if data.get("window") else observed.get("score"),
                moves=move_labels(data, case),
            )
            result["items"].append(item)
    return result


def records(damaged):
    for path in directory(FOLDER).glob("*.json"):
        if not re.fullmatch(KEY, path.stem):
            continue
        try:
            yield read_file(path)
        except (ValueError, OSError):
            damaged.append(path.stem)


def catalogue():
    damaged = []
    entries = [view(meta) for meta in records(damaged)]
    entries.sort(key=lambda x: x["saved"], reverse=True)
    return {"sets": entries, "unreadable": sorted(damaged), "limit": MAX_SETS}


def feedback_index():
    """Group by exact exported inputs. Never store an additional copy of the notes on disk."""
    damaged, groups = [], {}
    for meta in records(damaged):
        batch = view(meta, detail=True)
        tests = fixtures(meta)
        for row in batch["items"]:
            key = hashlib.sha256(tests[row["test"] - 1]).digest()
            if key not in groups:
                groups[key] = {
                    "fixture": key.hex(),
                    **{k: batch[k] for k in ("title", "build", "tick", "runnable")},
                    **{k: row[k] for k in ("moves", "outcome", "power", "score")},
                    "reports": {},
                }
            reports = groups[key]["reports"]
            # A creator can save a partial inbox and save it again after
            # more submissions arrive. Show that submission only once.
            identity = (row["id"], row["when"])
            if identity in reports and reports[identity]["saved"] >= batch["saved"]:
                continue
            reports[identity] = {
                **{k: row[k] for k in ("test", "author", "note", "when", "verification")},
                **{k: batch[k] for k in ("saved", "prompt", "engine")},
                "batch": batch["id"],
            }
    for group in groups.values():
        group["reports"] = sorted(
            group["reports"].values(), key=lambda r: (r["when"], r["batch"]), reverse=True
        )
    return {"groups": list(groups.values()), "unreadable": sorted(damaged)}


def listing():
    items = catalogue()
    for item in items["sets"]:
        reports = "report" if item["reports"] == 1 else "reports"
        kind = ("test" if item["runnable"] else "trace") + ("" if item["tests"] == 1 else "s")
        print(
            f"{item['id']}  {item['saved'][:16]} UTC  {item['title']}  "
            f"{item['reports']} {reports}  {item['tests']} {kind}"
        )
    for key in items["unreadable"]:
        print(f"{key}  Unreadable. Check the private results directory.")


def archive(meta):
    """Deterministic ZIP, data only. No private note, session metadata or guest files."""
    data = io.BytesIO()
    prefix = NAMES[meta["data"]["reports"][0]["fixture"]["format"]]
    with zipfile.ZipFile(data, "w") as dest:
        for number, raw in enumerate(fixtures(meta), start=1):
            dest.writestr(zipfile.ZipInfo(f"{prefix}-{number:02}.json"), raw)
    return data.getvalue()
