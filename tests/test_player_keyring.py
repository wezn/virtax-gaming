"""Return as two players from new desktop processes and private Linux keyrings."""

import asyncio
import json
import os
import shutil
import signal
import sys
import tempfile
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace

import pytest

from clients.native import access
from clients.native.desktop import app, fixture, pairing, store
from clients.native.desktop.__main__ import only
from tools.launcher import device_grants

ROOT = Path(__file__).resolve().parents[1]


async def desktop():
    """Child only. The test starts a new bus and user home for every launch."""
    origin, ca, player, action, home = json.load(sys.stdin)
    assert home == os.environ["HOME"] == os.environ["XDG_RUNTIME_DIR"]
    assert os.environ["XDG_DATA_HOME"] == home + "/data"
    assert os.environ["DBUS_SESSION_BUS_ADDRESS"] and origin.startswith("https://localhost:")
    with only(store.folder()):
        grants = store.Grants(store.SecretService())
        changed = app.App.keeper(SimpleNamespace(grants=grants), origin)
        prior = grants.load(origin)
        if action == "enroll":
            assert prior is None
            device = await pairing.pair(origin, lambda code: None, ca=ca, remember=True)
            device.changed = changed
            await changed(device.refresh)
        else:
            assert prior
            device = pairing.Device(origin, prior, changed=changed, ca=ca)
        try:
            async with access.Gateway(device=device, ca=ca, keep=True) as api:
                assert action != "removed" and api.me["player"] == player and api.me["remembered"]
                assert api.me["scope"] == "play" and set((await api.library())["standby"]) == {"range"}
                assert device.refresh != prior and grants.load(origin) == device.refresh
                if action == "logout":
                    await api.sign_out()
                    assert grants.load(origin) is None
                    return
                old = device.refresh
                await device.renew(device.token)
                assert old != device.refresh == grants.load(origin)
                await asyncio.to_thread(check_disk, home, old, device.token, device.refresh)
        except access.SignedOut:
            assert action == "removed" and device.lost and grants.load(origin) is None


def check_disk(home, *secrets):
    # The OS store must not leave the synthetic grants in plaintext on disk.
    for entry in Path(home).rglob("*"):
        if not entry.is_symlink() and entry.is_file():
            raw = entry.read_bytes()
            assert all(t.encode() not in raw for t in secrets)


async def launch(stack, browser, home, action):
    home.mkdir(exist_ok=True, mode=0o700)
    # No ambient bus, desktop, keyring, owner config or private home.
    env = {
        "HOME": str(home),
        "XDG_RUNTIME_DIR": str(home),
        "XDG_DATA_HOME": str(home / "data"),
        "PATH": os.environ["PATH"],
        "PYTHONPATH": str(ROOT),
    }
    args = [stack.origin, str(stack.ca), browser.user, action, str(home)]
    request = json.dumps(args).encode()
    script = 'echo disposable | gnome-keyring-daemon --unlock --components=secrets >/dev/null; exec "$@"'
    proc = await asyncio.create_subprocess_exec(
        "dbus-run-session",
        "--",
        "sh",
        "-ec",
        script,
        "-",
        sys.executable,
        __file__,
        env=env,
        cwd=ROOT,
        start_new_session=True,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(40):
            await proc.communicate(request)
    finally:
        if proc.returncode is None:
            # The bus and client share only this child's private process group.
            with suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            await proc.wait()
    assert proc.returncode == 0, f"Private desktop {action} failed"


@pytest.mark.skipif(sys.platform != "linux", reason="Linux Secret Service")
async def test_two_desktops_reopen_their_own_grants_after_server_and_keyring_restart(monkeypatch):
    if not (shutil.which("dbus-run-session") and shutil.which("gnome-keyring-daemon")):
        pytest.skip("Needs dbus and gnome-keyring for disposable sessions")
    if isinstance(store.vault(), store.Memory):
        pytest.skip("Needs libsecret")
    codes = asyncio.Queue()
    generate = device_grants.Authorization.generate_user_code

    def issued(endpoint):
        code = generate(endpoint)
        codes.put_nowait(code)
        return code

    monkeypatch.setattr(device_grants.Authorization, "generate_user_code", issued)
    with tempfile.TemporaryDirectory(prefix="vx-keys-") as folder:
        first, second = Path(folder) / "a", Path(folder) / "b"
        async with (
            fixture.library() as stack,
            await fixture.player(stack, "alice", ["range"]) as alice,
            await fixture.player(stack, "bob", ["range"]) as bob,
        ):
            for who, home in [(alice, first), (bob, second)]:
                async with asyncio.TaskGroup() as workers:
                    workers.create_task(launch(stack, who, home, "enroll"))
                    code = await asyncio.wait_for(codes.get(), 12)
                    await fixture.decide(who, code)
            await stack.stop()
            await stack.start()
            await asyncio.gather(
                launch(stack, alice, first, "return"), launch(stack, bob, second, "return")
            )
            devices = stack.accounts.devices(alice.user)
            (target,) = [d for d in devices if d["name"].startswith("Virtax desktop")]
            result = await alice.post("/account/devices/remove", {"id": target["id"]})
            assert result.status == 200
            await asyncio.gather(
                launch(stack, alice, first, "removed"), launch(stack, bob, second, "return")
            )
            await launch(stack, bob, second, "logout")
            assert codes.empty() and len(stack.provider.issued) == 2
            assert [len(stack.accounts.devices(user.user)) for user in (alice, bob)] == [1, 1]


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit(2)
    asyncio.run(desktop())
