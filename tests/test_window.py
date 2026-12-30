"""Optional Linux window profiles must not change the native SDK or guest trust boundary."""

import argparse
import hashlib
import json
import os
import tarfile
from pathlib import Path

import pytest

from sdk.web import ORIGIN, asset, entry_uri
from serve import cases, results, sources, window
from serve.bundle import Bundle, check_reply
from serve.game import ROOT, Frame, Point, build_id
from serve.library import Archive, describe, point_from
from serve.verification import route
from tools.stage import LAYERS, WEB_RUNTIMES, WINDOW_RUNTIMES, verify_windows

GAME = {"title": "Example", "challenge": "Explore", "controls": ["Left", "Right"]}


def options(tmp_path, *args):
    root = tmp_path / "game"
    root.mkdir(exist_ok=True)
    (root / "main.py").write_text("pass\n")
    parser = argparse.ArgumentParser()
    window.arguments(parser, Path)
    return parser.parse_args([str(root), str(tmp_path / "bundle"), *args])


def stub_adapter(filename, *, tap=False):
    filename.write_bytes(b"adapter")
    filename.chmod(0o700)


def studio_options(*args):
    parser = argparse.ArgumentParser()
    window.studio_arguments(parser, Path)
    return parser.parse_args(args)


def test_studio_wraps_the_same_private_build_for_the_session(tmp_path, monkeypatch):
    monkeypatch.setattr(window, "compile_adapter", stub_adapter)
    flags = ("--control", "Left=a", "--drag", "--press-ms", "100", "--step-ms", "620", "--settle-ms", "90")
    request = options(tmp_path, *flags)
    persistent = window.build(request)
    direct = studio_options("--window", str(request.directory), *flags)
    with window.studio_game(direct) as path:
        game = Bundle.read(path)
        assert game.drag and game.tap and game.keys == ("a",)
        assert build_id(game) == build_id(persistent)
        assert not path.is_relative_to(request.directory)
        (request.directory / "main.py").write_text("print('a new version')\n")
        assert build_id(game) == build_id(persistent)
    assert not path.exists() and persistent.root.is_dir()
    assert {p.name for p in request.directory.iterdir()} == {"main.py"}


@pytest.mark.parametrize("name", ["bankshot", "beacon-bay"])
def test_window_examples_use_their_own_controls_and_cleanup_on_error(monkeypatch, name):
    monkeypatch.setattr(window, "compile_adapter", stub_adapter)
    with pytest.raises(RuntimeError, match="studio failed"):
        with window.studio_game(studio_options("--example", name)) as path:
            game = Bundle.read(path)
            assert game.tap
            if name == "bankshot":
                assert game.window == "pygame" and game.drag
                assert game.keys == ("Left", "Up", "Right", "Down")
            else:
                assert game.window == "web" and not game.keys and not game.drag
            raise RuntimeError("studio failed")
    assert not path.exists()


def test_studio_examples_and_explicit_builds_are_unambiguous(tmp_path):
    for args, expected in (
        ([], None),
        (["--example", "neon-quay"], None),
        (["--example", "startrail"], ROOT / ".build/startrail"),
        (["--game", str(tmp_path)], tmp_path),
    ):
        with window.studio_game(studio_options(*args)) as result:
            assert result == expected
    for flags in (
        ["--example", "bankshot", "--tap"],
        ["--game", str(tmp_path), "--press-ms", "45"],
        ["--drag"],
    ):
        with (
            pytest.raises(ValueError, match="require --window"),
            window.studio_game(studio_options(*flags)),
        ):
            pytest.fail("A window option was ignored")
    with pytest.raises(SystemExit):
        studio_options("--game", str(tmp_path), "--window", str(tmp_path))
    with pytest.raises(SystemExit):
        studio_options("--example", "startrail", "--window", str(tmp_path))


def test_tap_only_or_mixed_control_wrappers(tmp_path, monkeypatch):
    monkeypatch.setattr(window, "compile_adapter", stub_adapter)
    game = window.build(options(tmp_path, "--tap"))
    assert game.tap and not game.controls and not game.keys
    assert game.public()["tap"] is True and not game.accepts(1)
    assert (game.root / "window.cfg").read_text().startswith("0 45 260 550\npython3\n")
    assert Archive(tmp_path, {"game": game.public()}).bundle().tap
    args = options(tmp_path, "--tap", "--control", "Move=a")
    args.output = tmp_path / "mixed"
    mixed = window.build(args)
    assert mixed.tap and mixed.controls == ("Move",) and mixed.keys == ("a",)
    assert mixed.read_move({"button": 1}) == 1
    assert mixed.read_move({"tap": [479, 359]}, (480, 360)) == (479, 359)
    assert mixed.read_move({"tap": [0, 0]}, (480, 360)) == (0, 0)
    assert mixed.read_move({"tap": [479, 359], "button": 1}) is None
    for invalid in ([], 1, None, True, [1], [1, 2, 3], [-1, 0], [480, 0], [0, 360], [True, 0], [1, 2.0]):
        assert mixed.read_move({"tap": invalid}, (480, 360)) is None
    assert mixed.read_move({"button": [1, 1]}) is None
    assert route("0x0,1,1279x719", mixed) == ((0, 0), 1, (1279, 719))
    for invalid in ("-1x0", "1280x0", "0x720", "1.2x4", "1x0,2", "1x2,1,", "6", "X"):
        with pytest.raises(ValueError):
            route(invalid, mixed)
    ordinary = Bundle.description(tmp_path, GAME | {"window": "native"})
    assert ordinary.read_move({"tap": [25, 12]}) is None
    with pytest.raises(ValueError):
        route("15x15", ordinary)
    for invalid in ({"tap": True}, {"window": "native", "tap": 1}, {"window": "web", "controls": []}):
        with pytest.raises(ValueError):
            Bundle.description(tmp_path, GAME | invalid)


def test_window_tap_size_cannot_drift(tmp_path):
    game = Bundle.description(tmp_path, GAME | {"window": "web", "tap": True})
    state = {"tick": 1, "field": "0" * 16, "score": 0, "outcome": "ready", "window_size": [480, 360]}
    check_reply(game, state, 1, {})
    for size in (None, 1, [], [640, 360], [1281, 359], [100, 1], [480.0, 360], [480, 360, 1]):
        with pytest.raises(RuntimeError, match="window size"):
            check_reply(game, state | {"window_size": size}, 1, state)


def test_drag_is_opt_in_and_validates_both_endpoints(tmp_path, monkeypatch):
    monkeypatch.setattr(window, "compile_adapter", stub_adapter)
    game = window.build(options(tmp_path, "--drag"))
    assert game.drag and game.tap and not game.controls
    assert Archive(tmp_path, {"game": game.public()}).bundle().drag
    size = (480, 360)
    drag = (479, 359, 0, 0)
    assert game.read_move({"drag": list(drag)}, size) == drag
    assert game.read_move({"tap": [0, 1]}, size) == (0, 1)
    assert route("479x359-0x0,15x8", game) == (drag, (15, 8))
    for move in (
        {"drag": [0, 0]},
        {"drag": [1, 1, 1, 1]},
        {"drag": [True, 0, 4, 2]},
        {"drag": [[0, 0], [3, 6]]},
        {"drag": [0, 0, 480, 0]},
        {"drag": [0, 360, 0, 0]},
        {"drag": [0, -1, 1, 1]},
        {"drag": [0, 0, 2, 1.0]},
        {"tap": drag},
        {"tap": [0, 1], "drag": drag},
        {"drag": drag, "button": 1},
    ):
        assert game.read_move(move, size) is None
    for value in ("0x0-0x0", "0x0-1280x0", "0x0-1x720", "0x0-1x1-2x2", "0x0--1x0"):
        with pytest.raises(ValueError):
            route(value, game)
    simple = Bundle.description(tmp_path, GAME | {"window": "web", "tap": True})
    assert simple.read_move({"drag": drag}, size) is None
    with pytest.raises(ValueError):
        route("2x3-4x5", simple)
    for fields in ({"drag": True}, {"drag": 1, "tap": True}):
        with pytest.raises(ValueError):
            Bundle.description(tmp_path, GAME | {"window": "native"} | fields)


def test_window_taps_survive_saves_traces_and_feedback(tmp_path):
    game = Bundle.description(tmp_path, GAME | {"window": "pygame", "tap": True, "drag": True})

    def point(*moves):
        state = {
            "tick": len(moves),
            "field": "a" * 16,
            "score": 0,
            "outcome": "ready",
            "window_size": [480, 360],
        }
        frame = Frame("a" * 64, b"poster")
        return Point("saved", state, frame, tuple(("move", m) for m in moves), 0, "b" * 64)

    start = point((0, 1))
    attempt = point((0, 1), 2, (479, 359), (479, 359, 12, 1))
    item = json.loads(json.dumps(describe(attempt)))
    assert sources.playable(game, item["state"], item["commands"])
    assert not sources.playable(game, item["state"], [*item["commands"][:3], ["move", [480, 1]]])
    assert point_from(item, "saved") == attempt
    trace = cases.trace(start, point_from(item, "saved"))
    assert trace["steps"] == [
        {"at": 1, "button": 2},
        {"at": 2, "tap": [479, 359]},
        {"at": 3, "drag": [479, 359, 12, 1]},
    ]
    results.check_trace(trace, game)
    data = {"controls": list(game.controls), "reports": [{"fixture": trace}]}
    assert results.move_labels(data, trace) == ["Right", "Tap 479, 359", "Drag 479, 359 → 12, 1"]
    for bad in (
        {"tap": [1, -1]},
        {"tap": 1},
        {"button": 2, "tap": [0, 0]},
        {"button": [1, 2]},
        {"drag": [0, 0, 0, 720]},
        {"drag": [10, 10, 2, 3], "tap": [0, 0]},
    ):
        broken = trace | {"steps": [*trace["steps"][:2], {"at": 3, **bad}]}
        with pytest.raises(ValueError, match="Invalid input trace"):
            results.check_trace(broken, game)


def test_html5_launcher_serves_only_the_trusted_game(tmp_path, monkeypatch):
    monkeypatch.setattr(window, "compile_adapter", stub_adapter)
    args = options(tmp_path, "--runtime", "web")
    folder = args.directory
    (folder / "main.py").unlink()
    (folder / "index.html").write_text("<canvas></canvas>")
    (folder / "media").mkdir()
    image = folder / "media/tile 1.png"
    image.write_bytes(b"tile")
    game = window.build(args)
    assert game.window == "web" and "web.py" in game.files
    assert (game.root / "window.cfg").read_text().endswith("/usr/bin/python3\n-I\n../web.py\n")
    assert asset(folder, ORIGIN + "media/tile%201.png?v=2") == image
    outside = tmp_path / "secret"
    outside.write_text("not a game asset")
    (folder / "linked").symlink_to(outside)
    for uri in (
        ORIGIN + "linked",
        ORIGIN + "../secret",
        ORIGIN + "%2e%2e/secret",
        ORIGIN + "%00",
        ORIGIN + ".env",
        ORIGIN + "missing.js",
        ORIGIN + str(outside),
        "ptm://game.invalid/index.html",
        "file://" + str(outside),
        "https://game/index.html",
    ):
        assert asset(folder, uri) is None


def test_named_html_export_and_nested_pages_keep_their_own_origin(tmp_path, monkeypatch):
    monkeypatch.setattr(window, "compile_adapter", stub_adapter)
    page = "Board #1?.html"
    args = options(tmp_path, "--entry", f"site/{page}", "--webgl")
    root = args.directory
    (root / "main.py").unlink()
    (root / page).touch()
    assert window.launch(root, None, None) == (
        "web",
        ["/usr/bin/python3", "-I", "../web.py", "--entry", f"./{page}"],
    )
    (root / "another.htm").touch()
    with pytest.raises(ValueError, match="--entry"):
        window.launch(root, None, None)
    (root / "index.html").touch()
    assert window.launch(root, None, None)[1][-1] == "../web.py"
    (root / "site").mkdir()
    nested = root / "site" / page
    nested.touch()
    build = window.build(args)
    assert build.window == "web"
    assert (build.root / "window.cfg").read_text().endswith(f"--entry\n./site/{page}\n--webgl\n")
    uri = entry_uri(f"./site/{page}")
    assert uri == ORIGIN + "site/Board%20%231%3F.html"
    assert asset(root, uri) == nested
    assert asset(root, entry_uri("../index.html")) is None
    (root / "text").touch()
    with pytest.raises(ValueError, match="HTML page"):
        window.launch(root, "web", "text")


@pytest.mark.parametrize(
    ("flags", "timing"),
    [([], "360 2100"), (["--step-ms", "480", "--startup-ms", "0"], "480 0")],
)
def test_webgl_is_opt_in_and_preserves_explicit_timing(tmp_path, monkeypatch, flags, timing):
    monkeypatch.setattr(window, "compile_adapter", stub_adapter)
    args = options(tmp_path, "--tap", "--webgl", *flags)
    (args.directory / "main.py").unlink()
    (args.directory / "index.html").write_text("<canvas></canvas>")
    game = window.build(args)
    assert game.window == "web" and game.tap
    assert (game.root / "window.cfg").read_text() == (
        f"0 45 {timing}\n/usr/bin/python3\n-I\n../web.py\n--webgl\n"
    )


def test_wrap_keeps_relative_assets_and_builds_a_fixed_argv(tmp_path, monkeypatch):
    monkeypatch.setattr(window, "compile_adapter", stub_adapter)
    args = options(
        tmp_path,
        "--control",
        "Move=a",
        "--control",
        "Hop=space",
        "--entry",
        "art/a b.py",
        "--settle-ms",
        "85",
    )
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
    assert (
        bundle.root / "window.cfg"
    ).read_text() == "2 45 260 550 85\na\nspace\npython3\n-s\n./art/a b.py\n"
    with pytest.raises(ValueError, match="new output"):
        window.build(args)


def test_infer_launch_and_avoid_command_interpretation(tmp_path):
    with pytest.raises(ValueError, match="runtime"):
        window.launch(tmp_path, None, None)
    for runtime, file in window.ENTRIES.items():
        source = tmp_path / file
        source.touch()
        assert window.launch(tmp_path, None, None)[0] == runtime
        assert window.launch(tmp_path, None, file)[0] == runtime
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


def executable(path, machine=183):
    path.write_bytes(b"\x7fELF\x02\x01" + bytes(12) + machine.to_bytes(2, "little"))
    path.chmod(0o755)
    return path


def test_linux_auto_entry_ignores_libraries_and_never_guesses_between_games(tmp_path):
    board = executable(tmp_path / "My Board")
    executable(tmp_path / "libboard.so.1.2")
    (tmp_path / "link").symlink_to(board)
    assert window.launch(tmp_path, None, None) == ("native", ["./My Board"])
    executable(tmp_path / "other")
    with pytest.raises(ValueError, match="--entry"):
        window.launch(tmp_path, None, None)
    assert window.launch(tmp_path, None, board.name) == ("native", ["./My Board"])
    (tmp_path / "nested").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError, match="regular file"):
        window.launch(tmp_path, None, "nested/other")


def test_wrong_platform_at_wrap_time(tmp_path, monkeypatch):
    monkeypatch.setattr(window.platform, "machine", lambda: "aarch64")
    (tmp_path / "board.exe").write_bytes(b"MZ")
    for entry in (None, "board.exe"):
        with pytest.raises(ValueError, match="Windows executable"):
            window.launch(tmp_path, None, entry)
    executable(tmp_path / "board.x86_64", 62)
    with pytest.raises(ValueError, match="Linux ARM64"):
        window.launch(tmp_path, None, None)


def test_godot4_export_uses_its_own_engine_and_overrides_are_respected(tmp_path, monkeypatch):
    monkeypatch.setattr(window, "compile_adapter", stub_adapter)
    args = options(tmp_path)
    root = args.directory
    (root / "main.py").unlink()
    binary = executable(root / "My Board.arm64")
    pack = binary.with_suffix(".pck")
    pack.write_bytes(b"GDPC" + (3).to_bytes(4, "little") + (4).to_bytes(4, "little"))
    game = window.build(args)
    assert game.window == "godot4" and game.keys == window.ARROWS
    assert (game.root / "window.cfg").read_text().splitlines() == [
        "4 45 360 2100",
        *window.ARROWS,
        "./My Board.arm64",
        "--display-driver",
        "x11",
        "--rendering-method",
        "gl_compatibility",
        "--audio-driver",
        "Dummy",
        "--windowed",
    ]
    assert window.launch(root, None, binary.name)[0] == "godot4"
    assert window.launch(root, "native", None) == ("native", ["./My Board.arm64"])
    pack.write_bytes(b"GDPC" + bytes(4) + (3).to_bytes(4, "little"))
    assert window.launch(root, None, None)[0] == "native"
    pack.unlink()
    assert window.launch(root, "godot4", None)[0] == "godot4"
    (root / "project.godot").write_text("; Godot\nconfig_version = 5\n")
    with pytest.raises(ValueError, match="exported Linux ARM64"):
        window.launch(root, None, None)


@pytest.mark.parametrize("flags", [(), ("--webgl",), ("--runtime", "godot4-web")])
def test_godot4_web_selects_webkit_and_waits_for_engine_start(tmp_path, monkeypatch, flags):
    monkeypatch.setattr(window, "compile_adapter", stub_adapter)
    args = options(tmp_path, *flags)
    root = args.directory
    (root / "main.py").unlink()
    page = root / "Board.html"
    page.write_text("const GODOT_THREADS_ENABLED = false;")
    page.with_suffix(".pck").write_bytes(b"GDPC" + bytes(4) + (4).to_bytes(4, "little"))
    assert window.launch(root, None, None)[0] == "web"
    page.with_suffix(".wasm").write_bytes(b"\0asm")
    game = window.build(args)
    assert game.window == "godot4-web" and "web.py" in game.files
    assert WEB_RUNTIMES[game.window] == WINDOW_RUNTIMES["web"]
    assert set(WEB_RUNTIMES[game.window]).isdisjoint(LAYERS["windows"])
    assert (game.root / "window.cfg").read_text().splitlines() == [
        "4 45 500 2100",
        *window.ARROWS,
        "/usr/bin/python3",
        "-I",
        "../web.py",
        "--entry",
        "./Board.html",
        "--godot4",
        "--webgl",
    ]
    assert window.launch(root, "web", page.name)[0] == "web"
    page.write_text("const GODOT_THREADS_ENABLED = true;")
    with pytest.raises(ValueError, match="thread support disabled"):
        window.launch(root, None, None)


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
        ["--webgl"],
        ["--step-ms", "0"],
        ["--settle-ms", "-1"],
        ["--settle-ms", "49"],
        ["--settle-ms", "216"],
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


def test_love_archive_selection(tmp_path):
    import zipfile

    with zipfile.ZipFile(tmp_path / "My Game.love", "w") as archive:
        archive.writestr("main.lua", "function love.draw() end")
    expected = ("love", ["love", "./My Game.love"])
    assert window.launch(tmp_path, None, None) == expected
    (tmp_path / "old.love").write_bytes(b"wrong")
    with pytest.raises(ValueError, match="Multiple LÖVE"):
        window.launch(tmp_path, None, None)
    assert window.launch(tmp_path, None, "My Game.love") == expected
    with pytest.raises(ValueError, match="ZIP archive"):
        window.launch(tmp_path, "love", "old.love")
    (tmp_path / "main.lua").touch()
    assert window.launch(tmp_path, None, None) == ("love", ["love", "."])
    (tmp_path / "main.lua").unlink()
    (tmp_path / "old.love").unlink()
    (tmp_path / "board.html").touch()
    with pytest.raises(ValueError, match="Multiple game profiles"):
        window.launch(tmp_path, None, None)
    assert window.launch(tmp_path, "love", None) == expected
    (tmp_path / "build").mkdir()
    (tmp_path / "My Game.love").rename(tmp_path / "build/game.love")
    assert window.launch(tmp_path, None, "build/game.love") == ("love", ["love", "./build/game.love"])


def test_standalone_love_never_packages_siblings(tmp_path, monkeypatch):
    import zipfile

    args = options(tmp_path)
    args.directory = tmp_path / "Board Game.love"
    with zipfile.ZipFile(args.directory, "w") as archive:
        archive.writestr("main.lua", "function love.draw() end")
    (tmp_path / "private.txt").write_text("unrelated")
    monkeypatch.setattr(window, "compile_adapter", stub_adapter)
    game = window.build(args)
    assert game.title == "Board Game" and game.window == "love"
    with tarfile.open(game.root / "app.tar") as archive:
        assert archive.getnames() == ["Board Game.love"]
        assert archive.extractfile("Board Game.love").read() == args.directory.read_bytes()
    args.entry = "private.txt"
    with pytest.raises(ValueError, match="without --entry"):
        window.build(args)
    args.entry = None
    link = tmp_path / "link.love"
    link.symlink_to(args.directory)
    args.directory = link
    with pytest.raises(ValueError, match=r"regular \.love"):
        window.build(args)
