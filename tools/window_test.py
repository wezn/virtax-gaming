"""Compare ordinary game loops against the same expected monitor pixels."""

import argparse
import asyncio
import hashlib
import logging
import os
import shutil
import subprocess
import tempfile
import zipfile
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
FRAMEWORKS = (*window.ENTRIES, *LIBS, "webgl")
PHASER = ("phaser", "phaser-webgl")
THREE = ("three.module.js", "three.core.js")
GODOT4 = {"godot4": "linux", "godot4-web": "web"}
DELTAS = ((-1, 0), (0, -1), (1, 0), (0, 1))
ALL_FRAMEWORKS = (*FRAMEWORKS, *PHASER, "three", "wasm", "love-archive", *GODOT4)


def expected(x, y):
    # The 640x360 windows scale exactly 2x. The HTML5 probes draw at native size.
    image = Image.new("RGB", (1280, 720), (16, 32, 48))
    left, top = 616 + x * 64, 336 + y * 64
    image.paste((240, 192, 64), (left, top, left + 48, top + 48))
    return hashlib.sha256(PPM_HEADER + image.tobytes()).hexdigest()


def references():
    labels = ("start", "left", "up", "right", "down", "returned", "continued")
    positions = ((0, 0), *DELTAS, (1, 1), (0, 1))
    return {key: expected(x, y) for key, (x, y) in zip(labels, positions, strict=True)}


def validate(name, report, frames):
    probes = report["buttons"]
    ensure([p["button"] for p in probes] == [1, 2, 3, 4], f"{name} missing button probes")
    ensure([p["control"] for p in probes] == list(window.ARROWS), f"{name} unexpected button order")
    ensure(report["moves"] == [3, 4] and not report["setup"], f"{name} unexpected route")
    for key in ("passed", "continued", "snapshot_replay", "source_unchanged"):
        ensure(report[key] is True, f"{name} failed {key}")
    observed = {
        "start": report["start"],
        **{p["control"].lower(): p["sha"] for p in probes},
        "returned": report["returned"],
        "continued": report["continued_sha"],
    }
    for key, sha in frames.items():
        ensure(observed.get(key) == sha, f"{name} incorrect pixels at {key}")


def prepare(name, work, *, phaser_js=None, three_build=None, godot4_exports=None):
    root = SOURCES / name
    extra = []
    if name == "love-archive":
        root = work / name
        root.mkdir()
        with zipfile.ZipFile(root / "Board Game.love", "w") as archive:
            for filename in ("conf.lua", "main.lua"):
                # Fixed timestamps keep separate probe builds byte-identical.
                archive.writestr(zipfile.ZipInfo(filename), (SOURCES / "love" / filename).read_bytes())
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
    if name in GODOT4:
        # Reuse the same exported game for both backends. The editor and
        # third-party engine templates stay outside the release.
        root = godot4_exports / GODOT4[name]
        extra = ["--title", "Godot 4 probe"]
    if name == "webgl":
        extra = ["--webgl"]
    if name == "wasm":
        root = shutil.copytree(root, work / name)
        linker = shutil.which("wasm-ld")
        subprocess.run(
            [
                os.getenv("CLANG", "clang"),
                "--target=wasm32",
                *([f"-fuse-ld={linker}"] if linker else []),
                "-nostdlib",
                "-Oz",
                "-Wl,--no-entry",
                "-Wl,--strip-all",
                SOURCES / "wasm.c",
                "-o",
                root / "board.wasm",
            ],
            check=True,
        )
        extra = ["--startup-ms", "950"]
    if name == "three":
        root = shutil.copytree(root, work / name)
        for filename in THREE:
            shutil.copyfile(three_build / filename, root / filename)
        extra = ["--webgl"]
    if name in PHASER:
        # Use a local copy of the operator's library. Nothing is downloaded or
        # written into the installed fixtures when running a compatibility test.
        root = shutil.copytree(SOURCES / "phaser", work / name)
        shutil.copyfile(phaser_js, root / "phaser.min.js")
        if name == "phaser-webgl":
            index = root / "index.html"
            html = index.read_text()
            ensure('data-renderer="canvas"' in html, "Missing Phaser renderer selector")
            index.write_text(html.replace('data-renderer="canvas"', 'data-renderer="webgl"'))
            extra = ["--webgl"]
        else:
            extra = ["--startup-ms", "950", "--step-ms", "300"]
    parser = argparse.ArgumentParser()
    window.arguments(parser, Path)
    game = window.build(parser.parse_args([str(root), str(work / "bundle"), *extra]))
    if name in GODOT4:
        ensure(game.window == name, f"Expected a {name} export in {root}")
    return game


async def check(name, engine, out, **assets):
    with tempfile.TemporaryDirectory() as tmp:
        bundle = await asyncio.to_thread(prepare, name, Path(tmp), **assets)
        async with engine(bundle=bundle) as runtime:
            report, case = await certify(runtime, moves=(3, 4))
        ensure(case is None, "A window cannot promise a portable replay")
        frames = references()
        validate(name, report, frames)
        report.update(framework=name, exact_frames=len(frames))
        save(out / f"{name}.json", report)
        print(f"{name} passed all seven pixel checks, handback, continuation and replay", flush=True)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hardware", action="store_true")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--frameworks", nargs="+", choices=ALL_FRAMEWORKS)
    parser.add_argument("--phaser-js", type=Path, help="Include a trusted local Phaser 3 browser build")
    parser.add_argument("--three-build", type=Path, help="Include a trusted local Three.js build directory")
    parser.add_argument(
        "--godot4-exports", type=Path, help="Folder containing the probe's linux and/or web exports"
    )
    args = parser.parse_args()
    frameworks = args.frameworks or list(FRAMEWORKS)
    if args.phaser_js and not args.frameworks:
        frameworks.extend(PHASER)
    if args.three_build and not args.frameworks:
        frameworks.append("three")
    if args.godot4_exports and not args.frameworks:
        frameworks.extend(GODOT4)
    for name, folder in GODOT4.items():
        if name in frameworks and not (args.godot4_exports and (args.godot4_exports / folder).is_dir()):
            parser.error(f"Pass --godot4-exports with the parent of the probe's {folder} folder")
    if set(PHASER).intersection(frameworks) and not (args.phaser_js and args.phaser_js.is_file()):
        parser.error("Pass --phaser-js with the path to your Phaser 3 dist/phaser.min.js")
    if "three" in frameworks and (
        not args.three_build or not all((args.three_build / file).is_file() for file in THREE)
    ):
        parser.error("Pass --three-build with the folder containing three.module.js and three.core.js")
    if "wasm" in frameworks and not shutil.which(os.getenv("CLANG", "clang")):
        parser.error("Install Clang and its wasm-ld linker to build the WebAssembly probe")
    out = args.out or ROOT / (".build/windows-gpu" if args.hardware else ".build/windows-preview")
    out.mkdir(parents=True, exist_ok=True)
    for name in frameworks:
        await check(
            name,
            Virtax if args.hardware else Preview,
            out,
            phaser_js=args.phaser_js,
            three_build=args.three_build,
            godot4_exports=args.godot4_exports,
        )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
