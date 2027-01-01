import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from .desktop import store
from .desktop.__main__ import Running, only
from .desktop.store import NAME, Grants, Memory, Settings, Unavailable, folder

ROOT = Path(__file__).parents[2]


def test_settings_round_trip_and_survive_damage(tmp_path):
    settings = Settings(origin="https://games.example.org", fps=120, volume=40)
    settings.save(tmp_path)
    assert Settings.load(tmp_path) == settings
    assert os.name == "nt" or (tmp_path / "settings.json").stat().st_mode & 0o77 == 0
    for damage in (
        b"",
        b"{",
        b"[]",
        b"null",
        b"\xff",
        b'{"fps": 77, "volume": true, "quality": "x", "origin": 1}',
    ):
        (tmp_path / "settings.json").write_bytes(damage)
        assert Settings.load(tmp_path) == Settings()
    assert [p.name for p in tmp_path.iterdir()] == ["settings.json"]


def test_settings_from_a_newer_version_are_ignored(tmp_path):
    (tmp_path / "settings.json").write_text(json.dumps({"volume": 20, "future": {"a": 1}, "codec": "av2"}))
    assert Settings.load(tmp_path) == Settings(volume=20)


def test_folders():
    assert folder({"HOME": "/h"}, "linux") == Path("/h/.config/virtax-gaming-desktop")
    config = Path("/c").absolute()  # Windows adds a drive.
    assert folder({"HOME": "/h", "XDG_CONFIG_HOME": str(config)}, "linux") == config / NAME
    assert folder({"HOME": "/h", "XDG_CONFIG_HOME": "relative"}, "linux").parts[1] == "h"
    assert folder({"HOME": "/h"}, "darwin") == Path("/h/Library/Application Support/Virtax Gaming")


def test_one_copy_at_a_time(tmp_path):
    with only(tmp_path), pytest.raises(Running), only(tmp_path):
        pytest.fail("Two copies could spend one token")
    with only(tmp_path):
        pass


def test_no_store_never_writes_a_secret():
    grants = Grants(Memory())
    assert not grants.save("https://a.example", "s" * 43) and grants.load("https://a.example") is None
    assert grants.forget("https://a.example")


def test_damaged_or_locked_store_is_not_a_grant():
    class Locked(Memory):
        def get(self, origin):
            raise Unavailable

    class Damaged(Memory):
        def get(self, origin):
            return "short"

    assert Grants(Locked()).load("https://a.example") is None
    assert Grants(Damaged()).load("https://a.example") is None


JOURNEY = textwrap.dedent(
    """
    import sys
    from clients.native.desktop.store import Grants, vault
    store = vault()
    assert store.name == sys.argv[1], store.name
    grants = Grants(store)
    a, b = "https://a.example:8446", "https://b.example"
    grants.forget(a), grants.forget(b)
    assert grants.load(a) is None and grants.forget(a)
    first, second = "a" * 43, "b" * 86
    assert grants.save(a, first) and grants.save(b, second)
    assert grants.load(a) == first and grants.load(b) == second
    assert grants.save(a, second) and grants.load(a) == second
    assert grants.forget(a) and grants.load(a) is None and grants.load(b) == second
    assert grants.forget(b) and grants.load(b) is None
    print("passed")
    """
)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux keyrings only")
def test_real_keyring_in_a_private_session(tmp_path):
    """GNOME Keyring on its own message bus and home. The user's keyring is never used."""
    if not (shutil.which("dbus-run-session") and shutil.which("gnome-keyring-daemon")):
        pytest.skip("Install dbus and gnome-keyring for this test")
    if isinstance(store.vault(), Memory):
        pytest.skip("Install libsecret")
    script = 'echo test | gnome-keyring-daemon --unlock --components=secrets >/dev/null 2>&1; "$@"'
    environment = {
        "HOME": str(tmp_path),
        "XDG_RUNTIME_DIR": str(tmp_path),
        "XDG_DATA_HOME": str(tmp_path / "data"),
        "PATH": os.environ["PATH"],
        "PYTHONPATH": str(ROOT),
    }
    name = store.SecretService.name
    command = ["dbus-run-session", "--", "sh", "-c", script, "-", sys.executable, "-c", JOURNEY, name]
    result = subprocess.run(command, env=environment, capture_output=True, text=True, timeout=60)
    assert result.stdout.strip().endswith("passed"), result.stderr[-2000:]
    stored = [p.read_bytes() for p in (tmp_path / "data").rglob("*") if p.is_file()]
    assert stored and not any(b"a" * 43 in data for data in stored)


@pytest.mark.skipif(sys.platform not in ("win32", "darwin"), reason="Windows and macOS only")
def test_real_credential_store_of_this_system():
    if not os.environ.get("VIRTAX_TEST_KEYCHAIN"):
        pytest.skip("Set VIRTAX_TEST_KEYCHAIN on a disposable computer")
    name = {"win32": store.CredentialManager, "darwin": store.Keychain}[sys.platform].name
    command = [sys.executable, "-c", JOURNEY, name]
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert result.stdout.strip().endswith("passed"), result.stderr[-2000:]
