"""Optional Linux window profiles must not change the native SDK or guest trust boundary."""

import argparse
import hashlib
import json
import os
import tarfile
from pathlib import Path

import pytest

from serve import window
from serve.bundle import Bundle
from serve.library import Archive
from tools.stage import LAYERS, WINDOW_RUNTIMES, verify_windows

GAME = {"title": "Example", "challenge": "Explore", "controls": ["Left", "Right"]}


def options(tmp_path, *args):
    root = tmp_path / "game"
    root.mkdir(exist_ok=True)
    (root / "main.py").write_text("pass\n")
    parser = argparse.ArgumentParser()
    window.arguments(parser, Path)
    return parser.parse_args([str(root), str(tmp_path / "bundle"), *args])


def stub_adapter(filename):
    filename.write_bytes(b"adapter")
    filename.chmod(0o700)


def test_wrap_keeps_relative_assets_and_builds_a_fixed_argv(tmp_path, monkeypatch):
    monkeypatch.setattr(window, "compile_adapter", stub_adapter)
    args = options(tmp_path, "--control", "Move=a", "--control", "Hop=space", "--entry", "art/a b.py")
    for folder in ["art", ".git", "__pycache__"]:
        (args.directory / folder).mkdir()
        (args.directory / folder / "a b.py").write_bytes(b"data")
    bundle = window.build(args)
    assert bundle.window == "pygame"
    assert bundle.controls == ("Move", "Hop")
    assert bundle.public()["keys"] == ("a", "space")
    assert Archive(tmp_path, {"game": bundle.public()}).bundle().keys == bundle.keys
    assert bundle.files == ("game", "moment.json", "app.tar", "window.cfg")
    with tarfile.open(bundle.root / "app.tar") as tar:
        assert tar.getnames() == ["art", "main.py", "art/a b.py"]
        assert tar.extractfile("art/a b.py").read() == b"data"
    assert (bundle.root / "window.cfg").read_text() == "2 45 260 550\na\nspace\npython3\n-s\n./art/a b.py\n"
    with pytest.raises(ValueError, match="new output"):
        window.build(args)


def test_infer_launch_and_avoid_command_interpretation(tmp_path):
    with pytest.raises(ValueError, match="runtime"):
        window.launch(tmp_path, None, None)
    for runtime, file in window.ENTRIES.items():
        source = tmp_path / file
        source.touch()
        assert window.launch(tmp_path, None, None)[0] == runtime
        source.unlink()
    exe = tmp_path / "-board;echo"
    exe.touch()
    with pytest.raises(ValueError, match="executable"):
        window.launch(tmp_path, "native", exe.name)
    exe.chmod(0o700)
    assert window.launch(tmp_path, None, exe.name) == ("native", ["./-board;echo"])
    for file in ["main.py", "main.lua"]:
        (tmp_path / file).touch()
    with pytest.raises(ValueError, match="runtime"):
        window.launch(tmp_path, None, None)
    assert window.launch(tmp_path, "love", None) == ("love", ["love", "."])


@pytest.mark.parametrize(
    "bad",
    [
        ["--control", "Jump=Left\nq"],
        ["--control", "Run=F12"],
        ["--control", "Hop=Left", "--control", "Run=Left"],
        ["--control", "Hop=Left", "--control", "hop=Right"],
        ["--control", "Dash"],
        ["--control", "=a"],
        ["--entry", ""],
        ["--entry", "/bin/true"],
        ["--entry", "main.py\n"],
        ["--entry", "../game/main.py"],
        ["--entry", "__pycache__/entry.py"],
        ["--runtime", "native"],
        ["--press-ms", "0"],
        ["--press-ms", "260"],
        ["--step-ms", "2001"],
        ["--startup-ms", "5001"],
    ],
)
def test_bad_arguments_rejected_before_a_build(tmp_path, bad):
    args = options(tmp_path, *bad)
    (args.directory / "__pycache__").mkdir()
    (args.directory / "__pycache__/entry.py").touch()
    with pytest.raises(ValueError):
        window.build(args)
    assert not args.output.exists()


def test_wrap_rejects_links_and_hidden_files_without_leaving_a_bundle(tmp_path, monkeypatch):
    args = options(tmp_path)
    for name, method in [
        ("asset", lambda path: path.symlink_to(args.directory / "main.py")),
        ("folder", lambda path: path.symlink_to(tmp_path, target_is_directory=True)),
        (".env", Path.touch),
        ("a\nb", Path.touch),
        ("fifo", os.mkfifo),
    ]:
        path = args.directory / name
        method(path)
        with pytest.raises(ValueError):
            window.build(args)
        path.unlink()
        assert list(tmp_path.iterdir()) == [args.directory]
    monkeypatch.setattr(window, "MAX_BYTES", 3)
    with pytest.raises(ValueError, match="96 MiB"):
        window.build(args)
    args.output = args.directory / "build"
    with pytest.raises(ValueError, match="outside"):
        window.build(args)


def test_window_profile_is_optional_closed_and_survives_a_save(tmp_path):
    assert "window" not in Bundle.description(tmp_path, GAME).public()
    for name in WINDOW_RUNTIMES:
        game = Bundle.description(tmp_path, GAME | {"window": name})
        assert Archive(tmp_path, {"game": game.public()}).bundle() == game
    for fields in [
        {"window": "native --other"},
        {"window": ["pygame"]},
        {"window": "pygame", "turn_limit": 1},
        {"window": "native", "replay": "variant-v1"},
        {"keys": ["a", "d"]},
        {"window": "native", "keys": ["a", "a"]},
        {"window": "native", "keys": ["Left"]},
        {"window": "native", "keys": ["<b>", "d"]},
        {"window": "native", "keys": [[], "d"]},
    ]:
        with pytest.raises(ValueError, match=r"[Ww]indow"):
            Bundle.description(tmp_path, GAME | fields)


@pytest.mark.parametrize("layer", LAYERS)
def test_optional_packages_require_the_same_index_dependencies_and_bytes(tmp_path, layer):
    base = tmp_path / "manifest.json"
    base.write_text(json.dumps({"guest_sha256": "base"}))
    tar = tmp_path / f"{layer}.tar"
    tar.write_bytes(b"optional")
    manifest = tmp_path / f"{layer}.json"
    config = {
        "base_sha256": "base",
        "requested": LAYERS[layer],
        "sha256": hashlib.sha256(tar.read_bytes()).hexdigest(),
    }
    other = "web" if layer == "windows" else "windows"
    for bad in (
        None,
        {},
        config | {"requested": LAYERS[other]},
        config | {"requested": []},
        config | {"base_sha256": "changed"},
    ):
        manifest.write_text(json.dumps(bad))
        with pytest.raises(RuntimeError, match=f"setup --{layer}"):
            verify_windows(tmp_path, layer=layer)
    manifest.write_text(json.dumps(config))
    assert verify_windows(tmp_path, layer=layer) == tar
    tar.write_bytes(b"modified")
    with pytest.raises(RuntimeError, match=f"setup --{layer}"):
        verify_windows(tmp_path, layer=layer)
