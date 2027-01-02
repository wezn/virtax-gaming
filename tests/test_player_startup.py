"""Private service startup on disposable paths. No workstation config or live listener."""

import json
import os
import socket
import stat
import tempfile
from pathlib import Path
from unittest.mock import Mock

import pytest

from tools.launcher import library, player_listener, players
from tools.launcher.local_files import directory


@pytest.fixture
def proxy(monkeypatch):
    # A pytest worktree path can exceed the Linux Unix socket limit.
    with tempfile.TemporaryDirectory(prefix="vx-setup-") as tmp:
        local = Path(tmp)
        monkeypatch.setattr(players, "RUNTIME", local)
        monkeypatch.setattr(Path, "home", lambda: local)
        monkeypatch.setattr(players, "Accounts", Mock(return_value=object()))
        monkeypatch.setattr(players, "application", Mock(return_value=object()))
        monkeypatch.setattr(players.web, "run_app", Mock())
        config = local / "accounts.json"
        library.write(
            config,
            {
                "enabled": True,
                "origin": "https://play.example",
                "provider": {"issuer": "https://id.example", "client_id": "test"},
                "listen": {"socket": True},
            },
        )
        folder = local / "virtax-gaming"
        folder.mkdir(mode=0o700)
        old = os.umask(0o077)
        try:
            yield config, folder / "players.sock"
        finally:
            os.umask(old)


@pytest.mark.parametrize("occupant", ["file", "link", "bound", "listening", "directory"])
def test_proxy_start_never_replaces_an_occupied_name(proxy, occupant):
    config, path = proxy
    target = path.with_name("owner")
    target.write_bytes(b"test data")
    with socket.socket(socket.AF_UNIX) as prior:
        if occupant == "file":
            path.write_bytes(b"test")
        elif occupant == "link":
            path.symlink_to(target)
        elif occupant == "directory":
            path.mkdir()
        else:
            prior.bind(str(path))
            if occupant == "listening":
                prior.listen()
        original = path.lstat()
        with pytest.raises(SystemExit, match="socket"):
            players.serve(config)
        players.web.run_app.assert_not_called()
        assert os.path.samestat(original, path.lstat())
        assert target.read_bytes() == b"test data"
        if occupant == "listening":
            with socket.socket(socket.AF_UNIX) as probe:
                probe.settimeout(1)
                probe.connect(str(path))


@pytest.mark.parametrize("fault", ["public", "redirected"])
def test_proxy_refuses_a_shared_or_redirected_runtime_directory(proxy, fault):
    config, path = proxy
    if fault == "public":
        path.parent.chmod(0o755)
    else:
        moved = path.parent.with_name("elsewhere")
        path.parent.rename(moved)
        path.parent.symlink_to(moved)
    with pytest.raises(SystemExit, match="socket"):
        players.serve(config)
    players.web.run_app.assert_not_called()
    assert not path.exists()


def test_proxy_cleanup_can_restart_and_leaves_the_owner_and_replacements_untouched(proxy, capsys):
    config, path = proxy
    owner = path.with_name("serve.sock")

    def run(app, *, sock, print, access_log, **kwargs):
        assert access_log is None and "path" not in kwargs and "host" not in kwargs
        assert path.samefile(sock.getsockname())
        assert stat.S_ISSOCK(path.stat().st_mode) and path.stat().st_mode & 0o077 == 0
        if print:
            print("https://play.example/" + str(path))

    with socket.socket(socket.AF_UNIX) as live:
        live.bind(str(owner))
        live.listen()
        original = owner.lstat()
        players.web.run_app.side_effect = run
        for _ in range(2):
            players.serve(config)
            assert not path.exists()

        def replace(app, **kwargs):
            run(app, **kwargs)
            path.unlink()
            path.write_bytes(b"replacement")

        players.web.run_app.side_effect = replace
        players.serve(config)
        assert path.read_bytes() == b"replacement"
        assert os.path.samestat(original, owner.lstat())
    reply = capsys.readouterr()
    assert "play.example" not in reply.out + reply.err
    assert str(path) not in reply.out + reply.err


def test_proxy_start_failure_cleans_its_own_endpoint_without_logging_paths(proxy, capsys):
    config, path = proxy
    players.web.run_app.side_effect = OSError(str(path))
    with pytest.raises(SystemExit) as failure:
        players.serve(config)
    assert not path.exists()
    printed = capsys.readouterr()
    assert str(path) not in str(failure.value) + printed.out + printed.err


async def test_private_proxy_keeps_origin_and_session_checks_on_restart():
    from aiohttp import ClientSession, UnixConnector, web

    from tools.launcher import accounts_fixture as fx

    with tempfile.TemporaryDirectory(prefix="vx-proxy-") as tmp:
        path = Path(tmp) / "virtax-gaming/players.sock"
        async with fx.stack() as s, fx.Browser(s) as alice, fx.Browser(s) as bob:
            await alice.sign_in("alice", invite=s.invite(["range"], name="Alice"))
            await bob.sign_in("bob", invite=s.invite(["slipstream"], name="Bob"))
            mask = os.umask(0o077)
            try:
                for restart in (False, True):
                    if restart:
                        await s.stop()
                        await s.start()
                    with player_listener.bind(None, Path(tmp), Path(tmp) / "state") as address:
                        site = web.SockSite(s.runner, **address)
                        await site.start()
                        try:
                            async with ClientSession(connector=UnixConnector(path=str(path))) as proxy:
                                base = "http://" + s.settings.host
                                for owner, peer, game in (
                                    (alice, bob, "range"),
                                    (bob, alice, "slipstream"),
                                ):
                                    headers = {
                                        "Cookie": f"{players.COOKIE}={owner.cookie().value}",
                                        players.CSRF: owner.csrf,
                                    }
                                    url = base + "/api/library"
                                    reply = await proxy.get(url, headers=headers)
                                    assert reply.status == 200 and set((await reply.json())["standby"]) == {
                                        game
                                    }
                                    for change, expected in (
                                        ({"Host": "owner.example"}, 403),
                                        ({"Origin": "https://owner.example"}, 403),
                                        ({players.CSRF: peer.csrf}, 401),
                                    ):
                                        assert (
                                            await proxy.get(url, headers=headers | change)
                                        ).status == expected
                                    response = await proxy.post(base + "/account/signout", headers=headers)
                                    assert response.status == 403
                        finally:
                            await site.stop()
                    assert not path.exists()
                assert (await alice.refresh()).ok and (await bob.refresh()).ok
            finally:
                os.umask(mask)


def test_proxy_refuses_a_second_server_while_the_original_keeps_its_lock(proxy):
    config, path = proxy

    def duplicate(*args, **kwargs):
        original = path.lstat()
        with pytest.raises(SystemExit, match="already running"):
            players.serve(config)
        assert os.path.samestat(original, path.lstat())

    players.web.run_app.side_effect = duplicate
    players.serve(config)
    players.web.run_app.assert_called_once()
    assert not path.exists()


def test_tls_uses_private_loopback_by_default_and_never_prints_settings(proxy, capsys):
    from tools.launcher.oidc_test_provider import certificates

    config, path = proxy
    ca, cert, key = certificates(config.parent / "tls")
    data = library.read(config)
    data["listen"] = {"certificate": str(cert), "key": str(key)}
    data["provider"]["ca_file"] = str(ca)
    library.write(config, data)
    players.serve(config)
    options = players.web.run_app.call_args.kwargs
    assert options["ssl_context"] and options["host"] == "127.0.0.1" and options["port"] == 8446
    assert "sock" not in options and options["access_log"] is None
    if options["print"]:
        options["print"]("https://play.example/")
    assert "play.example" not in capsys.readouterr().out
    assert "id.example" not in repr(players.load_settings(config))
    assert not path.exists()


@pytest.mark.parametrize("host", [None, "", "  ", [], True])
def test_missing_listen_host_value_cannot_select_all_interfaces(proxy, host):
    config, _ = proxy
    options = {"certificate": "unused", "key": "unused", "host": host}
    library.write(config, {**library.read(config), "listen": options})
    with pytest.raises(SystemExit, match=r"listen\.host"):
        players.serve(config)
    players.web.run_app.assert_not_called()


@pytest.mark.parametrize("fault", ["redirected", "shared", "public", "unexpected"])
def test_never_adopt_a_redirected_or_unrecognized_service_lock(proxy, fault):
    config, path = proxy
    state = config.parent / ".local/state/virtax-gaming/launcher"
    state.mkdir(mode=0o700, parents=True)
    lock = state / "players.lock"
    other = state / "private"
    if fault == "redirected":
        lock.symlink_to(other)
    elif fault == "shared":
        other.write_bytes(b"")
        os.link(other, lock)
    elif fault == "public":
        lock.write_bytes(b"")
        lock.chmod(0o644)
    else:
        lock.write_bytes(b"unrelated")
    with pytest.raises(SystemExit):
        players.serve(config)
    players.web.run_app.assert_not_called()
    assert not path.exists()
    if fault == "redirected":
        assert not other.exists()
    else:
        assert lock.read_bytes() == (b"unrelated" if fault == "unexpected" else b"")


@pytest.mark.parametrize("replacement", [False, True])
def test_restart_after_an_abrupt_exit_only_recovers_the_recorded_socket(proxy, replacement):
    import subprocess
    import sys

    config, path = proxy
    # Exit without normal context cleanup. The child holds only the
    # disposable service lock and local test socket. It runs no server.
    stopped = subprocess.run(
        [
            sys.executable,
            "-c",
            """import os, sys
from pathlib import Path
from tools.launcher import player_listener
root = Path(sys.argv[1])
os.umask(0o077)
with player_listener.bind(None, root, root / '.local/state/virtax-gaming/launcher') as address:
    address['sock'].listen()
    os._exit(17)
""",
            str(config.parent),
        ],
        timeout=5,
    )
    assert stopped.returncode == 17 and path.is_socket()
    if replacement:
        path.rename(path.with_name("old.sock"))
        with socket.socket(socket.AF_UNIX) as other:
            other.bind(str(path))
            original = path.lstat()
            with pytest.raises(SystemExit, match="socket"):
                players.serve(config)
            assert os.path.samestat(original, path.lstat())
            players.web.run_app.assert_not_called()
    else:
        players.serve(config)
        players.web.run_app.assert_called_once()
        assert not path.exists()


def test_matching_record_does_not_remove_a_listening_endpoint(proxy):
    config, path = proxy
    state = config.parent / ".local/state/virtax-gaming/launcher"
    with socket.socket(socket.AF_UNIX) as live:
        live.bind(str(path))
        live.listen()
        original = path.lstat()
        with directory(path.parent) as folder:
            state.mkdir(mode=0o700, parents=True)
            (state / "players.lock").write_bytes(player_listener.stamp(folder))
        with pytest.raises(SystemExit, match="socket"):
            players.serve(config)
        assert os.path.samestat(original, path.lstat())
        players.web.run_app.assert_not_called()


@pytest.fixture
def offline(proxy, monkeypatch):
    """Fail if an offline check reaches accounts, the network or a listener."""
    config, _ = proxy
    catalog = config.with_name("library.json")
    library.write(catalog, {"apps": [], "virtax_range": True, "virtax_slipstream": True})
    for name in ("socket", "create_connection", "getaddrinfo"):
        monkeypatch.setattr(socket, name, Mock(side_effect=AssertionError("network")))
    monkeypatch.setattr(players, "Accounts", Mock(side_effect=AssertionError("accounts")))
    monkeypatch.setattr(player_listener, "bind", Mock(side_effect=AssertionError("listener")))

    def run(**changes):
        library.write(config, library.read(config) | changes)
        players.admin(["check"], settings_path=config, config=catalog)

    return config, catalog, run


def tree(root):
    return {
        str(item.relative_to(root)): (item.lstat().st_ino, item.lstat().st_mtime_ns)
        for item in root.rglob("*")
    }


def test_check_reports_a_disabled_draft_without_side_effects_or_private_values(offline, capsys):
    config, catalog, run = offline
    secret = config.with_name("oidc-secret")
    secret.write_text("private-value")
    provider = {
        "issuer": "https://id.example",
        "client_id": "test-client",
        "client_secret_file": str(secret),
    }
    run(enabled=False, provider=provider, max_vms=2, max_vms_per_player=1)
    before = tree(config.parent)
    capsys.readouterr()
    players.admin(["check"], settings_path=config, config=catalog)
    output = capsys.readouterr().out
    assert json.loads(output) == {
        "enabled": False,
        "listener": "proxy socket",
        "games": ["range", "slipstream"],
        "max_vms": 2,
        "max_vms_per_player": 1,
        "yield_to_owner": True,
        "native_pairing": False,
        "player_launcher": "off",
        "slipstream_saves": False,
    }
    for private in ("private-value", "example", "test-client", str(config.parent)):
        assert private not in output
    assert tree(config.parent) == before
    # A valid draft still cannot start the service.
    with pytest.raises(SystemExit, match="are off"):
        players.serve(config)


@pytest.mark.parametrize(
    "change,message",
    [
        ({"origin": "http://play.example"}, "HTTPS address"),
        ({"origin": 7}, "HTTPS address"),
        ({"provider": []}, "provider.issuer"),
        ({"provider": {"issuer": "http://id.example", "client_id": "x"}}, "must use HTTPS"),
        ({"provider": {"issuer": "https://id.example", "client_id": "x", "ca_file": "/no/ca"}}, "readable"),
        (
            {"provider": {"issuer": "https://id.example", "client_id": "x", "client_secret_file": "/no/s"}},
            "readable",
        ),
        ({"listen": {}}, "listen.certificate"),
        ({"listen": {"certificate": "/no/cert", "key": "/no/key"}}, "TLS certificate"),
        ({"max_vms": 9}, "max_vms"),
        ({"max_vms_per_player": None}, "max_vms_per_player"),
        ({"player_launcher": "steam"}, "Unsupported player launcher"),
    ],
)
@pytest.mark.parametrize("enabled", [False, True])
def test_check_explains_an_unusable_setting_without_its_value(offline, capsys, change, message, enabled):
    _, _, run = offline
    with pytest.raises(SystemExit, match=message) as error:
        run(enabled=enabled, **change)
    assert not capsys.readouterr().out
    assert "/no/" not in str(error.value) and "id.example" not in str(error.value)


@pytest.mark.parametrize("content", [None, b"{", b"[1]", b"\xff"])
def test_check_explains_a_missing_or_damaged_file(offline, content):
    config, catalog, _ = offline
    if content is None:
        config.unlink()
    else:
        config.write_bytes(content)
    with pytest.raises(SystemExit, match="are off" if content is None else "accounts.json"):
        players.admin(["check"], settings_path=config, config=catalog)
