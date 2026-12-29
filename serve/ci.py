"""Run local test files against an explicitly chosen, trusted build. Emit JSON and JUnit."""

import json
import re
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import aiohttp

from . import cases, replay
from .bundle import Bundle
from .game import milliseconds
from .preview import Preview
from .storage import atomic_bytes
from .verification import certify, route
from .virtax import Virtax

MAX_CASES = 64


def files(folder):
    if not folder.is_dir():
        raise ValueError("Choose a folder of JSON test cases")
    selected = []
    for path in folder.glob("*.json"):
        if len(selected) >= MAX_CASES:
            raise ValueError(f"Split the suite into groups of at most {MAX_CASES} tests")
        if not path.is_file() or path.is_symlink():
            raise ValueError("Test directories must contain ordinary JSON files")
        selected.append(path)
    if not selected:
        raise ValueError("No JSON test cases in this directory")
    return sorted(selected)


def xml_text(value):
    return re.sub(r"[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]", "?", value)


def junit(path, report):
    root = ET.Element(
        "testsuite",
        name="Play This Moment",
        tests=str(len(report["cases"])),
        failures=str(report["failed"]),
        errors=str(report["errors"]),
        time=f"{report['elapsed_ms'] / 1000:.3f}",
    )
    for item in report["cases"]:
        node = ET.SubElement(
            root,
            "testcase",
            name=xml_text(item["name"]),
            classname="ptm.game",
            time=f"{item['elapsed_ms'] / 1000:.3f}",
        )
        if item["status"] != "passed":
            message = xml_text(item["message"])
            kind = "error" if item["status"] == "error" else "failure"
            ET.SubElement(node, kind, message=message).text = message
        if "result" in item:
            ET.SubElement(node, "system-out").text = json.dumps(item["result"], sort_keys=True)
    ET.indent(root)
    atomic_bytes(path, ET.tostring(root, encoding="utf-8", xml_declaration=True))


async def one(path: Path, bundle, args):
    case = replay.read(path, bundle) if bundle else cases.read(path)
    async with (Preview if args.preview else Virtax)(bundle=bundle) as engine:
        if bundle:
            result = await replay.run(engine, case, strict_pixels=args.strict_pixels)
            failed = ", ".join(result["mismatches"])
            return result, ("Mismatch in " + failed) if failed else ""
        rule = args.rule or "compare"
        result = await cases.check_case(engine, case, rule)
        selected = "original" if rule == "original" else "patched"
        trial = result[selected]
        if not trial["passed"] or (selected == "patched" and trial["blocked"] != trial["tested"]):
            return result, f"The {selected} rule did not block the dash as expected"
        return result, ""


async def run(args):
    bundle = Bundle.read(args.game) if args.game else None
    if args.mode == "certify":
        setup = route(args.setup, bundle, setup=True)
        moves = route(args.moves, bundle)
        if args.out:
            if not bundle.replay:
                raise ValueError("Saving a portable test requires a variant-v1 game")
            if args.out.suffix != ".json" or args.out.exists() or args.out.is_symlink():
                raise ValueError("Choose a new .json file for the test")
        async with (Preview if args.preview else Virtax)(bundle=bundle) as engine:
            report, fixture = await certify(engine, setup, moves)
        if args.out:
            with args.out.open("x") as dest:
                json.dump(fixture, dest, indent=2)
                dest.write("\n")
        print(json.dumps(report, indent=2))
        return 0
    if bundle and args.rule:
        raise ValueError("--rule only applies to Neon Quay tests")
    if not bundle and args.strict_pixels:
        raise ValueError("--strict-pixels requires an SDK game test and --game")
    single = args.mode == "check"
    paths = [args.file] if single else files(args.directory)
    if args.junit and (
        args.junit.suffix.lower() != ".xml"
        or args.junit.is_symlink()
        or any(p.resolve() == args.junit.resolve() for p in paths)
    ):
        raise ValueError("Choose a separate .xml file for the JUnit report")
    begin = time.monotonic()
    items = []
    for path in paths:
        start = time.monotonic()
        item = {"name": path.name}
        try:
            result, failure = await one(path, bundle, args)
            item.update(status="failed" if failure else "passed", result=result)
            if failure:
                item["message"] = failure
        except (ValueError, OSError, RuntimeError, aiohttp.ClientError) as exc:
            item.update(status="error", message=str(exc)[:512] or type(exc).__name__)
        item["elapsed_ms"] = milliseconds(start)
        items.append(item)
    report = {
        "format": "moment.suite/v1",
        "elapsed_ms": milliseconds(begin),
        "passed": sum(t["status"] == "passed" for t in items),
        "failed": sum(t["status"] == "failed" for t in items),
        "errors": sum(t["status"] == "error" for t in items),
        "cases": items,
    }
    if args.junit:
        junit(args.junit, report)
    if single and report["errors"]:
        print("ptm: " + items[0]["message"], file=sys.stderr)
    else:
        print(json.dumps(items[0]["result"] if single else report, indent=2))
    return 2 if report["errors"] else 1 if report["failed"] else 0
