"""Opt-in retention of completed studio checks. Saved batches still own all feedback and inputs."""

import hashlib
import json
import re
import shutil
from datetime import datetime

from . import cases, results
from .admission import Refused
from .bundle import MAX_PATH, MAX_SOURCE, STATE, observation, valid_field, valid_score
from .game import WORLD
from .library import StorageFull, fingerprint
from .storage import atomic_json, directory, gib_setting, locked_dir, regular, sync_dir

FORMAT = "moment.check/v1"
MAX_RUNS = 128
MAX_SIZE = 256 << 10
COMPLETED = ("passed", "failed", "error")
FIELDS = {
    "id",
    "result_id",
    "batches",
    "build",
    "recorded",
    "title",
    "total",
    "strict_pixels",
    "status",
    "elapsed_ms",
    "cases",
    "passed",
    "failed",
    "errors",
    "started",
    "engine",
    "case_ids",
}
COMMON = {"engine", "same_build", "initial_frame_equal"}
REPLAY = COMMON | {
    "game",
    "setup_moves",
    "tested",
    "observed",
    "expected",
    "frame_equal",
    "strict_pixels",
    "passed",
    "mismatches",
    "elapsed_ms",
}
DASH = {*WORLD, "rule", "frame", "blocked", "tested", "passed", "elapsed_ms"}


def case_ids(fixtures):
    """Use the complete canonical input, assertions and image hashes. ZIP order can vary."""
    return [hashlib.sha256(raw).hexdigest() for raw in fixtures]


def folder():
    # Retention, deletion and backup all take the parent results lock.
    return directory(directory(results.FOLDER) / "checks")


def key(value):
    if not isinstance(value, str) or not re.fullmatch(results.KEY, value):
        raise ValueError("Choose an ID from ptm history")
    return value


def valid_result(item, run):
    """Keep only the known replay measurements in retained records and JUnit."""
    if item["status"] == "error":
        return "result" not in item
    value = item.get("result")
    if (
        not isinstance(value, dict)
        or value.get("engine") != run["engine"]
        or type(value.get("same_build")) is not bool
        or type(value.get("initial_frame_equal")) is not bool
    ):
        return False
    passed = item["status"] == "passed"
    if item["name"].startswith("neon-quay-"):
        if set(value) != COMMON | {"original", "patched"} or run["strict_pixels"]:
            return False
        for mode in ("original", "patched"):
            result = value[mode]
            expected = DASH | {"frame_equal"} if mode == "original" else DASH
            if (
                set(result) != expected
                or not valid_field(result["field"])
                or not re.fullmatch("[a-f0-9]{64}", result["frame"])
                or result["outcome"] not in ("escaped", "blocked")
                or result["rule"] not in ("swept", "discrete")
                or type(result["passed"]) is not bool
                or any(
                    type(result[k]) is not int
                    for k in DASH - {"field", "outcome", "rule", "frame", "passed"}
                )
            ):
                return False
        patch = value["patched"]
        return type(value["original"]["frame_equal"]) is bool and passed == (
            patch["passed"] and patch["blocked"] == patch["tested"]
        )
    if set(value) != REPLAY or value["game"] != run["title"]:
        return False
    want = value["expected"]
    got = value["observed"]
    if (
        type(value["setup_moves"]) is not int
        or not 0 <= value["setup_moves"] <= MAX_SOURCE
        or type(value["tested"]) is not int
        or not 1 <= value["tested"] <= MAX_PATH
        or type(value["elapsed_ms"]) is not int
        or value["elapsed_ms"] < 0
        or type(value["frame_equal"]) is not bool
        or value["strict_pixels"] is not run["strict_pixels"]
        or not observation(got, value["setup_moves"] + value["tested"])
        or set(got) != set(STATE)
        or not isinstance(want, dict)
        or not want
        or not want.keys() <= {"score", "field", "outcome"}
        or ("score" in want and not valid_score(want["score"]))
        or ("field" in want and not valid_field(want["field"]))
        or ("outcome" in want and want["outcome"] not in ("ready", "won", "over"))
    ):
        return False
    different = {k for k in want if want[k] != got[k]}
    if run["strict_pixels"]:
        if not value["initial_frame_equal"]:
            different.add("start_pixels")
        if not value["frame_equal"]:
            different.add("return_pixels")
    return (
        value["passed"] is passed
        and passed == (not different)
        and isinstance(value["mismatches"], list)
        and set(value["mismatches"]) == different
        and len(value["mismatches"]) == len(different)
    )


def validate(run, expected):
    if (
        set(run) != FIELDS
        or key(run["id"]) != expected
        or run["status"] not in COMPLETED
        or not isinstance(run["title"], str)
        or not run["title"].strip()
        or not run["title"].isprintable()
        or len(run["title"]) > 42
        or run["engine"] not in ("Virtax GPU", "Software replay")
        or datetime.fromisoformat(run["started"]).tzinfo is None
        or type(run["strict_pixels"]) is not bool
        or any(
            type(run[k]) is not int or run[k] < 0
            for k in ("total", "passed", "failed", "errors", "batches", "elapsed_ms")
        )
        or not 1 <= run["total"] <= cases.MAX_CASES
        or not 1 <= run["batches"] <= cases.MAX_CASES
        or not isinstance(run["cases"], list)
        or not isinstance(run["case_ids"], list)
        or len(run["cases"]) != run["total"]
        or len(run["case_ids"]) != run["total"]
        or len(set(run["case_ids"])) != run["total"]
        or not all(
            re.fullmatch("[a-f0-9]{64}", item) for item in (run["recorded"], run["build"], *run["case_ids"])
        )
    ):
        raise ValueError("Invalid saved test report")
    batches = run["result_id"].split(",")
    if len(batches) != run["batches"] or len({key(item) for item in batches}) != run["batches"]:
        raise ValueError("Invalid saved batch references")
    counts = dict.fromkeys(COMPLETED, 0)
    for number, item in enumerate(run["cases"], 1):
        status = item["status"]
        if (
            status not in COMPLETED
            or not re.fullmatch(rf"(neon-quay|replay)-{number:02d}\.json", item["name"])
            or set(item) - {"name", "status", "message", "result", "elapsed_ms"}
            or type(item["elapsed_ms"]) is not int
            or item["elapsed_ms"] < 0
            or (status != "passed" and not isinstance(item.get("message"), str))
            or not valid_result(item, run)
        ):
            raise ValueError("Invalid saved test case")
        counts[status] += 1
    if counts != {"passed": run["passed"], "failed": run["failed"], "error": run["errors"]} or run[
        "status"
    ] != ("error" if counts["error"] else "failed" if counts["failed"] else "passed"):
        raise ValueError("Invalid saved outcomes")


def read_file(path):
    if (
        not regular(path)
        or path.stat().st_mode & 0o077
        or path.stat().st_size > MAX_SIZE
        or not re.fullmatch(results.KEY + r"\.json", path.name)
    ):
        raise ValueError("Expected a private report file")
    try:
        meta = json.loads(path.read_bytes())
        if (
            meta["format"] != FORMAT
            or set(meta) != {"format", "metadata_sha256", "run"}
            or meta["metadata_sha256"] != fingerprint(meta)
        ):
            raise ValueError("Test report checksum mismatch")
        validate(meta["run"], path.stem)
        return meta["run"]
    except (AttributeError, KeyError, TypeError, RecursionError) as exc:
        raise ValueError("Incomplete test report") from exc


def read(identifier):
    name = key(identifier)
    return read_file(folder() / (name + ".json"))


def save(run):
    """Only server-generated completed cases. No notes, prompts, variants or player identities."""
    if not run or run["status"] not in COMPLETED:
        raise Refused("Finish the entire test run before saving its report.")
    name = key(run["id"])
    validate(run, name)
    target = folder() / (name + ".json")
    with locked_dir(results.FOLDER):
        if target.exists() or target.is_symlink():
            if read_file(target) != run:
                raise ValueError("Saved test ID already in use")
            sync_dir(target.parent)
            return name
        if sum(1 for _ in target.parent.glob("*.json")) >= MAX_RUNS:
            raise StorageFull("Test history is full. Remove an old report before saving another.")
        if shutil.disk_usage(target.parent).free < gib_setting("PTM_RESERVE_GIB", 4) + MAX_SIZE:
            raise StorageFull("Not enough space above the disk reserve for this test report.")
        meta = {"format": FORMAT, "run": run}
        meta["metadata_sha256"] = fingerprint(meta)
        if len(results.pack_json(meta)) > MAX_SIZE:
            raise ValueError("Test report too large")
        atomic_json(target, meta)
        if read_file(target) != run:
            raise ValueError("Could not verify the saved test report")
        sync_dir(results.FOLDER)
    return name


def forget(identifier, confirm):
    name = key(identifier)
    if confirm != name:
        raise Refused("Confirm the report to remove.", 400)
    target = folder() / (name + ".json")
    with locked_dir(results.FOLDER):
        read_file(target)
        target.unlink()
        sync_dir(target.parent)


def summary(run):
    return {k: v for k, v in run.items() if k in FIELDS - {"cases", "case_ids", "result_id"}}


def comparable(left, right):
    return (
        left["id"] != right["id"]
        and left["strict_pixels"] == right["strict_pixels"]
        and left["recorded"] == right["recorded"]
        and left["engine"] == right["engine"]
        and set(left["case_ids"]) == set(right["case_ids"])
    )


def catalogue(reference=None):
    entries, damaged = [], []
    for path in folder().glob("*.json"):
        if not re.fullmatch(results.KEY, path.stem):
            continue
        try:
            run = read_file(path)
            if reference is None or comparable(run, reference):
                entries.append(summary(run))
        except (ValueError, OSError):
            damaged.append(path.stem)
    entries.sort(key=lambda r: (r["started"], r["id"]), reverse=True)
    return {"runs": entries, "unreadable": sorted(damaged), "limit": MAX_RUNS}


def detail(identifier, baseline=None):
    run = read(identifier)
    try:
        record = results.selection(run["result_id"])
        linked = case_ids(results.fixtures(record)) == run["case_ids"]
    except (Refused, OSError, ValueError):
        linked = False
    view = {**run, "retained": True, "linked": linked, "comparisons": catalogue(run)["runs"]}
    if baseline is not None:
        other = read(baseline)
        if not comparable(run, other):
            raise Refused("Compare the same tests, renderer mode and image requirements.")
        index = dict(zip(other["case_ids"], other["cases"], strict=True))
        view["baseline"] = summary(other)
        view["before"] = [index[item]["status"] for item in run["case_ids"]]
    return view


def comparison(identifier, baseline):
    run = detail(identifier, baseline)
    return {
        "current": summary(run),
        "baseline": run["baseline"],
        "tests": [
            {"name": case["name"], "before": before, "after": case["status"]}
            for case, before in zip(run["cases"], run["before"], strict=True)
        ],
    }


def listing():
    data = catalogue()
    for run in data["runs"]:
        print(
            f"{run['id']}  {run['started'][:16]} UTC  {run['title']}  {run['build'][:12]}  "
            f"{run['passed']}/{run['total']} passed  {run['failed']} failed  {run['errors']} errors"
        )
    for name in data["unreadable"]:
        print(f"{name}  Unreadable test report. Check the private history on the host.")
