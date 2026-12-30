"""Create a standalone SDK game from bundled, reviewed source files."""

import json
import shlex
import tempfile
from pathlib import Path

from . import replay
from .bundle import Bundle
from .game import ROOT

EXAMPLES = {"signal-cove": "harbor.json", "startrail": "center.json"}
RUNTIME = ("sdk/runner.c", "sdk/moment.h", "sdk/screen.h", "game/platform.c", "game/platform.h")
TEMPLATE = ("Makefile", "README.md")
NOTICES = ("LICENSE", "NOTICE")


def sources():
    """The offline release must contain everything needed for every starter."""
    yield from NOTICES
    yield from RUNTIME
    for name in TEMPLATE:
        yield "sdk/template/" + name
    for example, test in EXAMPLES.items():
        for name in ("game.c", "board.frag", "moment.json", "tests/" + test):
            yield f"examples/{example}/{name}"


def create(path, example, title=None):
    if example not in EXAMPLES:
        raise ValueError("Choose a bundled example")
    if path.exists() or path.is_symlink():
        raise ValueError("Choose a new directory. Existing projects are never overwritten.")
    if not path.parent.is_dir():
        raise ValueError("Create the parent directory before starting a project")
    source = ROOT / "examples" / example
    test = "tests/" + EXAMPLES[example]
    manifest = json.loads((source / "moment.json").read_bytes())
    fixture = json.loads((source / test).read_bytes())
    if title is not None:
        manifest["title"] = title
    description = Bundle.description(path, manifest)
    # Titles enter only the two JSON documents. Build instructions are static.
    manifest["title"] = fixture["title"] = description.title
    replay.validate(description, fixture)
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=".ptm-game-") as work:
        folder = Path(work)
        (folder / "runtime").mkdir()
        (folder / "tests").mkdir()
        for name in NOTICES:
            (folder / name).write_bytes((ROOT / name).read_bytes())
        for name in RUNTIME:
            (folder / "runtime" / Path(name).name).write_bytes((ROOT / name).read_bytes())
        for name in TEMPLATE:
            (folder / name).write_bytes((ROOT / "sdk/template" / name).read_bytes())
        for name in ("game.c", "board.frag"):
            (folder / name).write_bytes((source / name).read_bytes())
        for name, data in (("moment.json", manifest), (test, fixture)):
            (folder / name).write_text(json.dumps(data, indent=2) + "\n")
        (folder / ".gitignore").write_text("/build/\n")
        # Reserve the name exclusively, including against simultaneous creators.
        path.mkdir(mode=0o700)
        try:
            folder.rename(path)
        except OSError:
            path.rmdir()
            raise
    return description


def scaffold(path, example, title):
    game = create(path, example, title)
    checkout = (ROOT / "ptm").is_file()
    launcher = (ROOT if checkout else ROOT.parent.parent) / "ptm"
    print(f"Created {game.title}. Read {path / 'README.md'}")
    print(shlex.join(["make", "-C", str(path), "check", f"PTM={launcher}"]))
    if checkout:
        print(shlex.join([str(launcher), "preview", "--game", str(path / "build")]))
    else:
        print("With the installed studio running, stage the tested build.")
        print(shlex.join([str(launcher), "stage-game", str(path / "build")]))
