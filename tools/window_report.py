"""Compare matching software and Virtax runs, rejecting stale or incomplete evidence."""

import argparse
import json
import re
from pathlib import Path

from serve.game import ROOT
from tools.prove import ensure
from tools.window_test import ALL_FRAMEWORKS, references, validate


def compare(preview, hardware):
    def files(folder):
        return {p.stem: p for p in folder.glob("*.json")}

    local, gpu = files(preview), files(hardware)
    ensure(local and local.keys() == gpu.keys(), "Supply the same nonempty set of probes on each side")
    ensure(local.keys() <= set(ALL_FRAMEWORKS), "Choose directories with only window probe reports")
    frames = references()
    checks = {}
    result = {"width": 1280, "height": 720}
    for name in sorted(local):
        pair = []
        for paths, engine, key in (
            (local, "Software replay", "preview_renderer"),
            (gpu, "Virtax GPU", "virtax_renderer"),
        ):
            report = json.loads(paths[name].read_bytes())
            ensure(report["format"] == "moment.certification/v1", f"Unknown {name} report format")
            ensure(report["framework"] == name and report["engine"] == engine, f"Wrong {name} report")
            ensure(re.fullmatch("[0-9a-f]{64}", report["game_sha256"]), f"Invalid {name} build hash")
            ensure(report["exact_frames"] == len(frames), f"Incomplete {name} report")
            renderer = result.setdefault(key, report["renderer"])
            ensure(report["renderer"] == renderer, f"Mixed renderers for {engine}")
            validate(name, report, frames)
            pair.append(report)
        first, second = pair
        for field in ("window", "game_sha256"):
            ensure(first[field] == second[field], f"{name} differs between runs at {field}")
        checks[name] = {
            "window": second["window"],
            "game_sha256": second["game_sha256"],
            "preview_exact_frames": first["exact_frames"],
            "virtax_exact_frames": second["exact_frames"],
            **{key: second[key] for key in ("snapshot_replay", "continued", "source_unchanged")},
            "virtax_boot_ms": second["boot_ms"],
            "virtax_takeover_ms": second["takeover_ms"],
        }
    return {**result, "frames": frames, "checks": checks}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preview", type=Path, default=ROOT / ".build/windows-preview")
    parser.add_argument("--hardware", type=Path, default=ROOT / ".build/windows-gpu")
    parser.add_argument("--revision", help="Application revision used to build the probes")
    parser.add_argument("--worker", help="Worker revision used to run the probes")
    args = parser.parse_args()
    try:
        metadata = {k: vars(args)[k] for k in ("revision", "worker") if vars(args)[k]}
        print(json.dumps({**metadata, **compare(args.preview, args.hardware)}, indent=2))
    except (KeyError, OSError, RuntimeError, TypeError, ValueError) as exc:
        parser.error(str(exc))
