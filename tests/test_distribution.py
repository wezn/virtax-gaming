"""Platform selection, reproducible offline packages and installed verification."""

import hashlib
import io
import json
import platform
import shutil
import subprocess
import sys
import tarfile
import tomllib
from copy import deepcopy

import pytest
from packaging.requirements import Requirement
from packaging.tags import Tag, sys_tags

from deploy import launcher
from deploy.launcher import verify
from serve.__main__ import PORT_MODES
from serve.game import ROOT
from tools import wheels
from tools.upgrade_test import unpack

TAGS = [Tag("cp312", "cp312", "linux_aarch64"), Tag("py3", "none", "any")]
PAYLOAD = b"locked wheel content"
SHA = hashlib.sha256(PAYLOAD).hexdigest()
BASE = "https://files.pythonhosted.org/packages/12/34/aa/"


@pytest.mark.parametrize("command", ["play", "preview", "new-game"])
def test_first_run_guide_and_local_commands_install_only_runtime_dependencies(tmp_path, command):
    project = tmp_path / "fresh copy"
    project.mkdir()
    script = shutil.copy(ROOT / "ptm", project)
    for argv in ([], ["--help"], ["-h"]):
        help_text = subprocess.check_output([script, *argv], text=True, cwd=tmp_path)
        assert f"./ptm {command}" in help_text and "Try as player" in help_text
        assert "Virtax Gaming" in help_text and "./ptm doctor --local" in help_text
    assert not (project / ".venv").exists()

    # Record the shell dispatch without needing a package index or a display.
    fake = tmp_path / "bin"
    fake.mkdir()
    for name, body in {
        "uv": 'echo "uv $UV_PROJECT_ENVIRONMENT $*"; mkdir -p .venv/bin; ln -sf /bin/echo .venv/bin/python',
        "make": 'echo "make $*"',
    }.items():
        tool = fake / name
        tool.write_text("#!/bin/sh\nset -eu\n" + body + "\n")
        tool.chmod(0o700)
    for first in (True, False):
        lines = subprocess.check_output(
            [script, command, "--port", "7890"],
            cwd=tmp_path,
            text=True,
            env={"PATH": f"{fake}:/usr/bin:/bin"},
        ).splitlines()
        if first:
            assert lines.pop(0) == "make -s check-local"
        assert lines.pop(0) == "uv .venv sync --frozen --no-dev --inexact --quiet"
        if command != "new-game":
            assert lines.pop(0) == "make -s game"
        assert lines == [f"-m serve {command} --port 7890"]


def test_retry_bootstrap_after_uv_left_an_empty_venv(tmp_path):
    script = shutil.copy(ROOT / "ptm", tmp_path)
    (tmp_path / ".venv/bin").mkdir(parents=True)
    (tmp_path / ".venv/bin/python").symlink_to("/bin/echo")
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "uv").symlink_to("/bin/false")
    (fake / "make").symlink_to("/bin/true")
    env = {"PATH": f"{fake}:/usr/bin:/bin", "UV_PROJECT_ENVIRONMENT": "/unrelated"}

    def launch():
        return subprocess.run([script, "play"], env=env, text=True, capture_output=True)

    failed = launch()
    assert failed.returncode == 2 and "retry ./ptm play" in failed.stderr
    (fake / "uv").unlink()
    (fake / "uv").symlink_to("/bin/true")
    retried = launch()
    assert retried.returncode == 0 and retried.stdout.strip() == "-m serve play"


def test_local_doctor_checks_graphics_without_installing_or_starting_a_studio(tmp_path):
    project = tmp_path / "fresh copy"
    project.mkdir()
    script = shutil.copy(ROOT / "ptm", project)
    fake = tmp_path / "bin"
    fake.mkdir()
    for name in ("dirname", "realpath", "uname", "cat"):
        (fake / name).symlink_to(shutil.which(name))

    def run(*args):
        return subprocess.run(
            [script, *args], cwd=tmp_path, env={"PATH": str(fake)}, text=True, capture_output=True
        )

    missing = run("doctor", "--local")
    assert missing.returncode == 2 and "Missing uv" in missing.stderr
    (fake / "uv").symlink_to("/bin/false")
    make = fake / "make"
    make.write_text("#!/bin/sh\nexit 1\n")
    make.chmod(0o700)
    failed = run("play")
    assert failed.returncode == 2 and "libegl-dev" in failed.stderr
    make.write_text('#!/bin/sh\n[ "$*" = "-s check-local" ]\n')
    passed = run("doctor", "--local")
    assert passed.returncode == 0 and "./ptm play" in passed.stdout
    assert run("doctor", "--local", "--seats", "1").returncode == 2
    assert not (project / ".venv").exists()


def test_installed_commands_follow_the_configured_port(tmp_path, monkeypatch):
    assert PORT_MODES == launcher.PORT_MODES
    settings = {
        "port": 27462,
        "library_gib": 8,
        "reserve_gib": 1,
        "worker_home": "/worker",
        "mesa_dir": "/mesa",
        "image": "ubuntu",
    }
    monkeypatch.setattr(launcher, "profile", lambda _: settings)
    with pytest.raises(ValueError, match="Use ptm start"):
        launcher.invoke(tmp_path, tmp_path / "release", ["play"])
    with pytest.raises(ValueError, match="source checkout"):
        launcher.invoke(tmp_path, tmp_path / "release", ["vm-games"])
    for mode in sorted(PORT_MODES):
        args, _ = launcher.invoke(tmp_path, tmp_path / "release", [mode])
        assert args[-3:] == [mode, "--port", "27462"]
        for flag in (["--port", "30123"], ["--port=30123"]):
            args, _ = launcher.invoke(tmp_path, tmp_path / "release", [mode, *flag])
            assert args[3:] == [mode, *flag]


@pytest.mark.parametrize(
    "name",
    [
        "other/installer",
        "play-this-moment/../escaped",
        "/absolute",
        "play-this-moment/link",
        "virtax-gaming/second",
    ],
)
def test_upgrade_drill_verifies_archive_before_extracting(tmp_path, name):
    path = tmp_path / "old.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        good = tarfile.TarInfo("play-this-moment/first")
        archive.addfile(good)
        entry = tarfile.TarInfo(name)
        if name.endswith("/link"):
            entry.type = tarfile.SYMTYPE
            entry.linkname = "first"
        archive.addfile(entry)
    target = tmp_path / "stage"
    with pytest.raises(ValueError, match="checksum"):
        unpack(path, SHA, target)
    with pytest.raises(ValueError, match="Unexpected file"):
        unpack(path, hashlib.sha256(path.read_bytes()).hexdigest(), target)
    assert not target.exists()


@pytest.mark.parametrize("prefix", ["play-this-moment", "virtax-gaming"])
def test_upgrade_accepts_old_and_new_release_names(tmp_path, prefix):
    path = tmp_path / "bundle.tar.gz"
    manifest = b'{"wheel_python": "3.12"}'
    with tarfile.open(path, "w:gz") as archive:
        info = tarfile.TarInfo(f"{prefix}/release.json")
        info.size = len(manifest)
        archive.addfile(info, io.BytesIO(manifest))
    target = tmp_path / "stage"
    assert unpack(path, hashlib.sha256(path.read_bytes()).hexdigest(), target) == target / prefix


NATIVE = "example-1.0-cp312-cp312-linux_aarch64.whl"
PORTABLE = "example-1.0-py3-none-any.whl"
SPEC = {
    "name": "example",
    "version": "1.0",
    "source": {"registry": "https://pypi.org/simple"},
    "wheels": [
        {"hash": f"sha256:{SHA}", "size": len(PAYLOAD), "url": BASE + name} for name in (PORTABLE, NATIVE)
    ],
}


def test_distribution_uses_the_locked_runtime_only():
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    selected = wheels.select(lock, wheels.requirements(), sys_tags())
    assert {"aiohttp", "pillow", "segno", "prometheus-client", "yarl"} < set(selected)
    assert not {"pytest", "packaging", "playwright", "ruff"}.intersection(selected)
    # The locked HTTP stack depends on anyio outside Emscripten. That
    # brings in typing-extensions even on Python 3.13.
    expected = sys.version_info < (3, 13) or sys.platform != "emscripten"
    assert ("typing-extensions" in selected) == expected


def test_preferred_tag_markers_and_hashed_requirements(tmp_path, monkeypatch):
    deps = [Requirement("example==1.0"), Requirement("other==1.0 ; python_version < '2'")]
    lock = {"package": [SPEC]}
    assert wheels.select(lock, deps, TAGS)["example"][1] == NATIVE
    assert wheels.select(lock, deps, TAGS[1:])["example"][1] == PORTABLE
    monkeypatch.setattr(wheels, "requirements", lambda: deps)
    monkeypatch.setattr(wheels, "sys_tags", lambda: TAGS)
    monkeypatch.setattr(wheels, "tomllib", type("Lock", (), {"loads": lambda _: lock}))
    monkeypatch.setattr(wheels, "urlopen", lambda url, timeout: io.BytesIO(PAYLOAD))
    bundle = wheels.bundle(b"", tmp_path)
    assert bundle == {
        "wheelhouse/" + NATIVE: PAYLOAD,
        "wheelhouse/requirements.txt": f"example==1.0 --hash=sha256:{SHA}\n".encode(),
    }
    monkeypatch.setattr(wheels, "urlopen", lambda *a, **kw: pytest.fail("unexpected network"))
    assert wheels.bundle(b"", tmp_path, download=False) == bundle
    (tmp_path / NATIVE).write_bytes(b"X" * len(PAYLOAD))
    with pytest.raises(ValueError, match="verification failed"):
        wheels.bundle(b"", tmp_path)


@pytest.mark.parametrize(
    "changes",
    [
        {"url": "https://example.invalid/" + NATIVE},
        {"url": BASE + "../" + NATIVE},
        {"url": BASE + NATIVE.replace("1.0", "1.1")},
        {"url": BASE + NATIVE.replace("example", "another")},
        {"hash": "sha256:123"},
        {"size": 0},
        {"size": 129 << 20},
    ],
)
def test_bad_wheel_metadata(changes):
    spec = deepcopy(SPEC)
    spec["wheels"][1].update(changes)
    with pytest.raises(ValueError):
        wheels.select({"package": [spec]}, [Requirement("example==1.0")], TAGS)


def test_unsupported_or_ambiguous_wheels():
    dep = [Requirement("example==1.0")]
    with pytest.raises(ValueError, match="No compatible"):
        wheels.select({"package": [SPEC]}, dep, [Tag("cp311", "cp311", "win_amd64")])
    for packages in ([], [SPEC, SPEC], [SPEC | {"source": {"path": "./local"}}]):
        with pytest.raises(ValueError, match="Expected one"):
            wheels.select({"package": packages}, dep, TAGS)


def test_cache_is_verified_before_and_after_download(tmp_path, monkeypatch):
    wheel = SPEC["wheels"][1]
    with pytest.raises(ValueError, match="Missing cached"):
        wheels.fetch(tmp_path, NATIVE, wheel, False)
    monkeypatch.setattr(wheels, "urlopen", lambda url, timeout: io.BytesIO(PAYLOAD + b"x"))
    with pytest.raises(ValueError, match="verification failed"):
        wheels.fetch(tmp_path, NATIVE, wheel, True)
    assert not list(tmp_path.iterdir())
    (tmp_path / NATIVE).symlink_to("missing")
    with pytest.raises(ValueError, match="Symlink"):
        wheels.fetch(tmp_path, NATIVE, wheel, True)


def test_installer_rejects_wrong_python_and_unlisted_or_changed_wheels(tmp_path):
    folder = tmp_path / "wheelhouse"
    folder.mkdir()
    info = tmp_path / "release.json"
    files = {"wheelhouse/" + NATIVE: SHA, "wheelhouse/requirements.txt": SHA}
    for name in files:
        (tmp_path / name).write_bytes(PAYLOAD)
    meta = {
        "format": "moment.release/v1",
        "architecture": platform.machine(),
        "version": "1.0.0",
        "files": files,
    }
    for config in (meta, meta | {"wheel_python": "3.9"}):
        info.write_text(json.dumps(config))
        with pytest.raises(ValueError, match="Python"):
            verify(tmp_path)
    meta["wheel_python"] = f"{sys.version_info.major}.{sys.version_info.minor}"
    info.write_text(json.dumps(meta))
    assert verify(tmp_path).startswith("1.0.0-")
    extra = folder / PORTABLE
    extra.write_bytes(PAYLOAD)
    with pytest.raises(ValueError, match="Unexpected"):
        verify(tmp_path)
    extra.unlink()
    (folder / NATIVE).write_bytes(PAYLOAD[:-1])
    with pytest.raises(ValueError, match="verification failed"):
        verify(tmp_path)
