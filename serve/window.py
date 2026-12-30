"""Package a trusted game directory for an isolated Linux game window."""

import argparse
import contextlib
import os
import platform
import re
import shlex
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

from tools.stage import WEB_RUNTIMES, WINDOW_RUNTIMES

from .bundle import ARROWS, MAX_BYTES, Bundle, window_key
from .game import ROOT

ENTRIES = {"pygame": "main.py", "love": "main.lua", "godot3": "project.godot", "web": "index.html"}
HTML = (".html", ".htm")
SKIP = {"__pycache__", ".git", ".hg", ".svn"}
WINDOWS_ERROR = "Windows executable. Export for Linux ARM64 or use an offline web build."
DEFAULTS = {
    "runtime": None,
    "entry": None,
    "title": None,
    "challenge": "Explore the game and send back your run.",
    "webgl": False,
    "tap": False,
    "drag": False,
    "controls": None,
    "press_ms": 45,
    "step_ms": None,
    "settle_ms": 0,
    "startup_ms": None,
}
EXAMPLES = {
    "bankshot": {
        "title": "Bankshot",
        "challenge": "Collect all three gold rings. Swipe to set shot power, tap to aim, or use the arrows.",
        "drag": True,
        "controls": [f"{key}={key}" for key in ARROWS],
        "press_ms": 100,
        "step_ms": 620,
        "settle_ms": 90,
        "startup_ms": 880,
    },
    "beacon-bay": {
        "title": "Beacon Bay",
        "challenge": "Turn the dials to light all three lighthouses. Tap a dial to rotate it clockwise.",
        "tap": True,
        "press_ms": 12,
        "step_ms": 950,
        "settle_ms": 84,
        "startup_ms": 950,
    },
}


def arguments(parser, user_path):
    parser.add_argument("directory", type=user_path, help="Trusted game folder or .love archive")
    parser.add_argument("output", type=user_path, help="New bundle outside the game folder")
    settings(parser)
    parser.set_defaults(**DEFAULTS)


def studio_arguments(parser, user_path):
    game = parser.add_mutually_exclusive_group()
    game.add_argument("--game", type=user_path, help="Trusted local moment.game/v1 directory")
    game.add_argument("--example", choices=("neon-quay", "startrail", *EXAMPLES), help="Bundled game")
    game.add_argument(
        "--window",
        type=user_path,
        metavar="FOLDER",
        help="Open a trusted Linux or HTML5 folder or .love archive",
    )
    # Distinguish an absent option from an explicit value, even when the value
    # is the default. Never silently drop settings for an already built game.
    settings(parser.add_argument_group("Settings for --window", argument_default=argparse.SUPPRESS))


def settings(parser):
    parser.add_argument(
        "--runtime", choices=tuple(WINDOW_RUNTIMES), help="Default is inferred from the entry"
    )
    parser.add_argument(
        "--entry", help="Relative path to a Linux executable, Python script, .love archive or HTML page"
    )
    parser.add_argument("--title", help="Default is the folder name")
    parser.add_argument("--challenge", help="What the player should try")
    parser.add_argument(
        "--webgl",
        action="store_true",
        help="Enable WebGL for an offline HTML5 build. Automatic for Godot 4 web exports.",
    )
    parser.add_argument(
        "--tap",
        action="store_true",
        help="Click or tap the game directly. Add --control for keyboard buttons.",
    )
    parser.add_argument(
        "--drag",
        action="store_true",
        help="Allow a straight drag as one move. Includes clicks and taps.",
    )
    parser.add_argument(
        "--control",
        dest="controls",
        action="append",
        metavar="LABEL=KEY",
        help="Repeat for up to six buttons. Defaults to four arrows unless --tap or --drag is used.",
    )
    parser.add_argument("--press-ms", type=int, help="Time to hold a key or mouse button (default 45 ms)")
    parser.add_argument(
        "--step-ms", type=int, help="Time per move (260 ms, 360 for WebGL or Godot 4, 500 for Godot Web)"
    )
    parser.add_argument(
        "--settle-ms",
        type=int,
        help="End a move early after a visible response stays still this long (off by default)",
    )
    parser.add_argument(
        "--startup-ms", type=int, help="Time after opening (550 ms, 2100 for WebGL or Godot 4)"
    )


@contextlib.contextmanager
def studio_game(args):
    """Keep the exact same private build available for the lifetime of the studio."""
    options = {key: value for key, value in vars(args).items() if key in DEFAULTS}
    if options and not args.window:
        raise ValueError("Window settings require --window FOLDER")
    if args.example in EXAMPLES:
        directory = ROOT / "examples" / args.example
        options = EXAMPLES[args.example]
    elif args.window:
        directory = args.window
    else:
        yield ROOT / ".build/startrail" if args.example == "startrail" else args.game
        return
    with tempfile.TemporaryDirectory(prefix="ptm-window-") as tmp:
        request = argparse.Namespace(directory=directory, output=Path(tmp) / "game", **(DEFAULTS | options))
        game = build(request)
        print(f"Prepared {game.title} ({game.window}) for this studio.", flush=True)
        yield game.root


def header(path, size):
    if path.is_symlink() or not path.is_file():
        return b""
    with path.open("rb") as stream:
        return stream.read(size)


def native_entry(root):
    """Only infer an executable in an otherwise unambiguous Linux build."""
    choices = []
    windows = False
    for path in root.iterdir():
        if path.name.startswith(".") or re.search(r"\.so(?:\.\d+)*$", path.name):
            continue
        if path.suffix.lower() == ".exe" and header(path, 2) == b"MZ":
            windows = True
        elif os.access(path, os.X_OK) and header(path, 4) == b"\x7fELF":
            choices.append(path.name)
    if len(choices) == 1:
        return choices[0]
    if choices:
        raise ValueError("Multiple Linux executables found. Select one with --entry FILENAME")
    if windows:
        raise ValueError(WINDOWS_ERROR)
    raise ValueError("Choose --runtime or specify the native executable with --entry")


def godot4_pack(path):
    # A Godot pack starts with GDPC, a format version and the engine major version.
    data = header(path, 12)
    return data[:4] == b"GDPC" and data[8:] == b"\x04\0\0\0"


def package_entry(root, runtime):
    default = ENTRIES[runtime]
    extensions = HTML if runtime == "web" else (".love",)
    if (root / default).is_file():
        return default
    choices = [
        path.name
        for path in root.iterdir()
        if path.suffix.lower() in extensions
        and not path.name.startswith(".")
        and not path.is_symlink()
        and path.is_file()
    ]
    if len(choices) > 1:
        kind = "HTML pages" if runtime == "web" else "LÖVE archives"
        raise ValueError(f"Multiple {kind} found. Select the game with --entry FILENAME")
    return choices[0] if choices else None


def profile(root, entry):
    if entry is not None:
        if Path(entry).suffix.lower() in HTML:
            return "web"
        if Path(entry).suffix.lower() == ".love":
            return "love"
        fallback = "pygame" if entry.endswith(".py") else "native"
        return next((k for k, file in ENTRIES.items() if Path(entry) == Path(file)), fallback)
    candidates = [name for name, filename in ENTRIES.items() if (root / filename).is_file()]
    if len(candidates) > 1:
        raise ValueError("Multiple game profiles found. Choose one with --runtime")
    if candidates:
        return candidates[0]
    matches = [name for name in ("web", "love") if package_entry(root, name)]
    if len(matches) > 1:
        raise ValueError("Multiple game profiles found. Choose one with --runtime")
    return matches[0] if matches else "native"


def launch(root, runtime, entry):
    infer = runtime is None
    if infer:
        runtime = profile(root, entry)
    if runtime not in WINDOW_RUNTIMES:
        raise ValueError("Unknown game window runtime")
    filename = entry
    if filename is None:
        if runtime in WEB_RUNTIMES or runtime == "love":
            filename = package_entry(root, "love" if runtime == "love" else "web")
        else:
            filename = ENTRIES.get(runtime) or native_entry(root)
    if not filename or len(filename.encode()) > 512 or not filename.isprintable():
        raise ValueError("Supply a relative --entry filename")
    path = Path(filename)
    if (
        path.is_absolute()
        or any(part.startswith(".") or part in SKIP for part in path.parts)
        or any((root / p).is_symlink() for p in path.parents)
        or (root / path).is_symlink()
        or not (root / path).is_file()
    ):
        raise ValueError("The entry must be a regular file inside the game folder")
    if runtime == "godot3" and str(path) != ENTRIES[runtime]:
        raise ValueError(f"Use the folder containing {ENTRIES[runtime]}")
    relative = "./" + path.as_posix()
    if runtime in ("native", "godot4"):
        binary = root / path
        magic = header(binary, 20)
        if magic[:2] == b"MZ":
            raise ValueError(WINDOWS_ERROR)
        if (
            magic[:4] == b"\x7fELF"
            and platform.machine() in ("aarch64", "arm64")
            and (magic[4:6] != b"\x02\x01" or magic[18:20] != b"\xb7\x00")
        ):
            raise ValueError("Wrong CPU for this worker. Choose a Linux ARM64 executable or a web build.")
        if not os.access(binary, os.X_OK):
            raise ValueError("The native entry must be executable")
        if infer and godot4_pack(binary.with_suffix(".pck")):
            runtime = "godot4"
        if runtime == "godot4":
            return runtime, [
                relative,
                "--display-driver",
                "x11",
                "--rendering-method",
                "gl_compatibility",
                "--audio-driver",
                "Dummy",
                "--windowed",
            ]
        return runtime, [relative]
    if runtime == "pygame":
        return runtime, ["python3", "-s", relative]
    if runtime == "love":
        if str(path) == ENTRIES["love"]:
            return runtime, ["love", "."]
        if path.suffix.lower() != ".love" or header(root / path, 4) != b"PK\x03\x04":
            raise ValueError("Use the folder containing main.lua or select a .love ZIP archive")
        return runtime, ["love", relative]
    if runtime in WEB_RUNTIMES:
        if path.suffix.lower() not in HTML:
            raise ValueError("Select an HTML page with --entry")
        command = ["/usr/bin/python3", "-I", "../web.py"]
        if path.as_posix() != ENTRIES["web"]:
            command.extend(["--entry", relative])
        page = root / path
        if (
            infer
            and godot4_pack(page.with_suffix(".pck"))
            and header(page.with_suffix(".wasm"), 4) == b"\0asm"
        ):
            runtime = "godot4-web"
        if runtime == "godot4-web":
            if re.search(rb"\bGODOT_THREADS_ENABLED\s*=\s*true\b", header(page, 65536)):
                raise ValueError(
                    "Export Godot Web with thread support disabled, or use a Linux ARM64 export."
                )
            command.append("--godot4")
        return runtime, command
    if re.search(rb"(?m)^\s*config_version\s*=\s*5\s*$", header(root / path, 8192)):
        raise ValueError(
            "Godot 4 project. Wrap its exported Linux ARM64 or single-threaded Web folder. "
            "The project.godot runner is for Godot 3."
        )
    return runtime, ["godot3-runner", "--path", ".", "--audio-driver", "Dummy", "--video-driver", "GLES2"]


def controls(spec):
    labels, keys = [], []
    for item in spec or [f"{key}={key}" for key in ARROWS]:
        label, _, key = item.partition("=")
        if not window_key(key):
            raise ValueError("Use LABEL=KEY with an arrow, a lowercase letter, a digit or a named key")
        if key in keys:
            raise ValueError("Choose a different key for each control")
        labels.append(label)
        keys.append(key)
    return labels, keys


def payload(root, target, *, single=None):
    # The archive preserves relative asset paths and is only unpacked inside
    # a fresh game directory. Exclude VCS data and reject external references.
    size = 0
    with tarfile.open(target, "w") as tar:
        entries = [(root, [], [single])] if single else os.walk(root, onerror=raise_error)
        for folder, dirs, files in entries:
            dirs[:] = sorted(d for d in dirs if d not in SKIP)
            for name in [*dirs, *sorted(files)]:
                if tar.offset >= MAX_BYTES:
                    raise ValueError("Game archive exceeds the 96 MiB bundle limit")
                path = Path(folder) / name
                if name.startswith(".") or path.is_symlink() or not name.isprintable():
                    raise ValueError(f"Use a clean game folder without links or hidden files ({name!r})")
                if not path.is_dir() and not path.is_file():
                    raise ValueError("Only ordinary game assets are supported")
                info = tarfile.TarInfo(path.relative_to(root).as_posix())
                if path.is_dir():
                    info.type, info.mode = tarfile.DIRTYPE, 0o755
                    tar.addfile(info)
                    continue
                info.size = path.stat().st_size
                size += info.size
                if size > MAX_BYTES:
                    raise ValueError("Game assets exceed the 96 MiB bundle limit")
                info.mode = 0o755 if os.access(path, os.X_OK) else 0o644
                with path.open("rb") as stream:
                    tar.addfile(info, stream)
    if target.stat().st_size > MAX_BYTES:
        raise ValueError("Game archive exceeds the 96 MiB bundle limit")


def raise_error(error):
    raise error


def compile_adapter(output, *, tap=False):
    command = [
        os.getenv("CC", "cc"),
        "-std=gnu11",
        "-O2",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-I",
        ROOT / "game",
        "-I",
        ROOT / "sdk",
        "-DMOMENT_ANIMATION_STEPS=1",
        "-DMOMENT_WINDOW",
        *(["-DMOMENT_TAPS"] if tap else []),
        ROOT / "sdk/runner.c",
        ROOT / "game/platform.c",
        ROOT / "sdk/window.c",
        "-l:libEGL.so.1",
        "-l:libOpenGL.so.0",
        "-l:libgbm.so.1",
        "-lz",
        "-lX11",
        "-l:libXtst.so.6",
        "-o",
        output,
    ]
    if subprocess.run(command).returncode:
        raise RuntimeError("Window adapter build failed. Check the SDK and X11 development packages.")


def build(args):
    import json

    root = args.directory.resolve()
    path = args.output
    single = None
    title = root.name
    if args.directory.suffix.lower() == ".love" and args.directory.is_file():
        if args.directory.is_symlink() or args.entry is not None or args.runtime not in (None, "love"):
            raise ValueError("Select a regular .love archive without --entry or a different runtime")
        single, title, root = root.name, root.stem, root.parent
    elif not root.is_dir() or path.resolve().is_relative_to(root):
        raise ValueError("Choose a game directory and an output folder outside it")
    if path.exists() or path.is_symlink() or not path.parent.is_dir():
        raise ValueError("Choose a new output directory under an existing parent")
    runtime, command = launch(root, args.runtime, single or args.entry)
    graphics = args.webgl or runtime in ("godot4", "godot4-web")
    step = args.step_ms
    if step is None:
        step = 500 if runtime == "godot4-web" else (360 if graphics else 260)
    startup = args.startup_ms if args.startup_ms is not None else (2100 if graphics else 550)
    if not 1 <= args.press_ms < step <= 2000 or not 0 <= startup <= 5000:
        raise ValueError("Use 1 ≤ press < step ≤ 2000 and 0 ≤ startup ≤ 5000 milliseconds")
    if args.settle_ms and not 50 <= args.settle_ms <= step - args.press_ms:
        raise ValueError("Use at least 50 ms of stillness within the time left after release")
    if args.webgl or runtime == "godot4-web":
        if runtime not in WEB_RUNTIMES:
            raise ValueError("--webgl requires an HTML5 build")
        command.append("--webgl")
    tap = args.tap or args.drag
    labels, keys = ([], []) if tap and not args.controls else controls(args.controls)
    manifest = {
        "format": "moment.game/v1",
        "title": args.title if args.title is not None else title,
        "controls": labels,
        "challenge": args.challenge,
        "window": runtime,
        "keys": keys,
        "assets": ["app.tar", "window.cfg"],
    }
    if runtime in WEB_RUNTIMES:
        manifest["assets"].append("web.py")
    if tap:
        manifest["tap"] = True
    if args.drag:
        manifest["drag"] = True
    Bundle.description(path, manifest)
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=".ptm-window-") as work:
        build = Path(work)
        payload(root, build / "app.tar", single=single)
        if runtime in WEB_RUNTIMES:
            shutil.copyfile(ROOT / "sdk/web.py", build / "web.py")
        (build / "moment.json").write_text(json.dumps(manifest, indent=2) + "\n")
        timing = f"{len(keys)} {args.press_ms} {step} {startup}"
        if args.settle_ms:
            timing += f" {args.settle_ms}"
        (build / "window.cfg").write_text("\n".join([timing, *keys, *command]) + "\n")
        compile_adapter(build / "game", tap=tap)
        Bundle.read(build)
        path.mkdir(mode=0o700)
        try:
            build.rename(path)
        except OSError:
            path.rmdir()
            raise
    return Bundle.read(path)


def wrap(args):
    game = build(args)
    cli = (ROOT if (ROOT / "ptm").exists() else ROOT.parent.parent) / "ptm"
    print(f"Prepared {game.title} ({game.window}) in {game.root}")
    check = [str(cli), "certify", str(game.root), "--require-change"]
    print(shlex.join([*check, "--preview"]))
    print(shlex.join(check))
