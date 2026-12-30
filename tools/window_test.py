"""Compare five ordinary Linux game loops against the same expected monitor pixels."""

import argparse
import asyncio
import hashlib
import logging
import os
import subprocess
import tempfile
from pathlib import Path

from PIL import Image

from serve import window
from serve.game import PPM_HEADER, ROOT
from serve.preview import Preview
from serve.verification import certify
from serve.virtax import Virtax
from tools.prove import ensure, save

SOURCES = ROOT / "tools/window_fixtures"
LIBS = {"sdl2": ["-lSDL2"], "glfw": ["-lglfw", "-l:libOpenGL.so.0"]}
FRAMEWORKS = (*window.ENTRIES, *LIBS)
DELTAS = ((-1, 0), (0, -1), (1, 0), (0, 1))


def expected(x, y):
    # Independent of any game code. The 640x360 window scales exactly 2x.
    image = Image.new("RGB", (1280, 720), (16, 32, 48))
    left, top = 616 + x * 64, 336 + y * 64
    image.paste((240, 192, 64), (left, top, left + 48, top + 48))
    return hashlib.sha256(PPM_HEADER + image.tobytes()).hexdigest()


def prepare(name, work):
    root = SOURCES / name
    extra = []
    if name in LIBS:
        root = work / name
        root.mkdir()
        subprocess.run(
            [
                os.getenv("CC", "cc"),
                "-O2",
                "-Wall",
                "-Wextra",
                "-Werror",
                SOURCES / f"{name}.c",
                "-o",
                root / "play",
                *LIBS[name],
            ],
            check=True,
        )
        extra = ["--entry", "play"]
    if name == "godot3":
        extra = ["--startup-ms", "950"]
    parser = argparse.ArgumentParser()
    window.arguments(parser, Path)
    return window.build(parser.parse_args([str(root), str(work / "bundle"), *extra]))


async def check(name, engine, out):
    with tempfile.TemporaryDirectory() as tmp:
        bundle = await asyncio.to_thread(prepare, name, Path(tmp))
        async with engine(bundle=bundle) as runtime:
            report, case = await certify(runtime, moves=(3, 4))
        ensure(case is None, "A window cannot promise a portable replay")
        ensure(report["start"] == expected(0, 0), f"{name} opening pixels differ")
        for probe, (dx, dy) in zip(report["buttons"], DELTAS, strict=True):
            ensure(probe["sha"] == expected(dx, dy), f"{name} incorrect pixels on {probe['control']}")
        ensure(report["returned"] == expected(1, 1), f"{name} handback pixels differ")
        ensure(report["continued"] and report["snapshot_replay"] and report["source_unchanged"], name)
        report.update(framework=name, exact_frames=6)
        save(out / f"{name}.json", report)
        print(f"{name} passed all six pixel checks, handback, continuation and replay", flush=True)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hardware", action="store_true")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--frameworks", nargs="+", choices=FRAMEWORKS, default=FRAMEWORKS)
    args = parser.parse_args()
    out = args.out or ROOT / (".build/windows-gpu" if args.hardware else ".build/windows-preview")
    out.mkdir(parents=True, exist_ok=True)
    for name in args.frameworks:
        await check(name, Virtax if args.hardware else Preview, out)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
