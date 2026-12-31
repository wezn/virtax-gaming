import asyncio
import struct
import subprocess
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from tools import gamecast, venus
from tools.gamecast_test import SWATCHES, color_stats, frame_stats


def test_remote_controls_do_not_open_an_x_display(monkeypatch):
    x11 = Mock()
    x11.XStringToKeysym.return_value = 119
    monkeypatch.setattr(venus.ct, "CDLL", lambda _: x11)
    link = Mock()
    link.is_closing.return_value = False
    link.transport.get_write_buffer_size.return_value = 0
    controls = venus.GuestControls(link)
    for event in [
        ["key", "KeyW", True],
        ["key", "KeyW", True],
        ["key", "Unknown", True],
        ["point", -1, 0],
        ["point", 1919, 1079],
        ["button", 2, True],
        ["button", 2, False],
        ["wheel", -1],
        ["move", 4096, -4096],
        ["move", 4097, 0],
        ["release"],
    ]:
        controls.event(event)
    controls.close()
    x11.XOpenDisplay.assert_not_called()
    assert not controls.held
    assert [struct.unpack("<iii", call.args[0]) for call in link.write.call_args_list] == [
        (1, 119, 1),
        (4, 1919, 1079),
        (2, 3, 1),
        (2, 3, 0),
        (2, 4, 1),
        (2, 4, 0),
        (3, 4096, -4096),
        (1, 119, 0),
        (5, 0, 0),
    ]


@pytest.mark.parametrize("states", [b"", b"\x00\x01"])
async def test_guest_cursor_reaches_the_player_and_old_runtimes_keep_playing(monkeypatch, states):
    link = Mock(stdin=Mock(drain=AsyncMock()), stdout=asyncio.StreamReader())
    link.stdout.feed_data(states)
    tunnel = MagicMock()
    tunnel.return_value.__aenter__.return_value = link
    monkeypatch.setattr(venus.slipstream, "tunnel", tunnel)
    ws, controls = AsyncMock(), venus.GuestControls.__new__(venus.GuestControls)
    controls.writer = Mock()
    controls.writer.transport.get_write_buffer_size.return_value = 0
    task = asyncio.create_task(venus.cursor("worker", "vm", ws, controls))
    for _ in range(6):
        await asyncio.sleep(0)
    link.stdin.write.assert_called_once_with(b"c")
    assert [call.args[0][1:] for call in ws.send_bytes.await_args_list] == [bytes([s]) for s in states]
    controls.event(["point", 30, 40, 2, -1])
    packet = (3, 2, -1) if states else (4, 30, 40)
    controls.writer.write.assert_called_once_with(struct.pack("<iii", *packet))
    link.stdout.feed_eof()
    await asyncio.sleep(0.01)
    assert not task.done() and not controls.cursor_hidden()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_guest_credit_tracks_encoded_frames_and_stalls_close_the_stream():
    reader = asyncio.StreamReader()
    reader.feed_data(b"DKIF" + bytes(28))
    for seq in range(4):
        reader.feed_data(struct.pack("<IQ", 3, seq) + b"av1")
    reader.feed_eof()
    pending = set()
    ws, credits = AsyncMock(), Mock()
    credits.drain = AsyncMock()
    await gamecast.send_ivf(ws, 6, pending, reader, credits)
    assert pending == {1, 2, 3}
    assert ws.send_bytes.await_count == 3
    ws.send_bytes.assert_awaited_with(struct.pack("<BI", 1, 3) + b"av1")
    assert credits.write.call_count == 3
    credits.write.assert_called_with(b"f")
    ws.close.assert_awaited_once_with(code=1013, message=b"Playback stalled")


def test_game_frame_counter_wraps_and_counts_repeated_canvas_draws():
    assert frame_stats([254, 255, 0, 0, 2, 4], 0.1) == {
        "fresh_canvas_fps": 40.0,
        "repeated_frames": 1,
        "skipped_game_frames": 2,
    }


@pytest.mark.parametrize("ids", [[], [0], [7, 7, 7], [64, 65, 64], [0, 128]])
def test_frame_counter_rejects_missing_stale_and_inconsistent_markers(ids):
    with pytest.raises(AssertionError, match="game frame markers"):
        frame_stats(ids, 1)


def test_color_patches_detect_a_channel_error():
    assert color_stats(SWATCHES)["max_channel_error"] == 0
    shifted = [*SWATCHES[:-1], [51, 255, 202]]
    assert color_stats(shifted) == {"canvas_rgb": shifted, "max_channel_error": 15}
    with pytest.raises(ValueError):
        color_stats(shifted[:-1])


def test_default_guest_is_an_offline_range():
    args = venus.arguments([])
    assert not args.app and not args.serve and not args.internet_via and not args.dxvk
    assert not args.check_textures and args.dxgi_memory_mib is None
    assert args.fps == 60 and args.rounds == 12
    assert args.hostmem_mib == 1024
    assert (args.cpus, args.memory_mib, args.disk_mib) == (2, 2048, 4096)
    for invalid in [
        ["--internet-via", "slirp"],
        ["--dxvk"],
        ["--serve", "--rounds", "1"],
        ["--rounds", "0"],
        ["--fps", "999"],
        ["--cpus", "0"],
        ["--cpus", "9"],
        ["--memory-mib", "0"],
        ["--memory-mib", "2047"],
        ["--memory-mib", "16385"],
        ["--hostmem-mib", "0"],
        ["--hostmem-mib", "1536"],
        ["--hostmem-mib", "16384"],
        ["--disk-mib", "4095"],
        ["--disk-mib", "65537"],
        ["--dxgi-memory-mib", "0"],
        ["--dxgi-memory-mib", "2147483648"],
        ["--app", "missing.exe", "--serve"],
    ]:
        with pytest.raises(SystemExit):
            venus.arguments(invalid)


def test_standalone_app_only_uploads_the_selected_file(tmp_path):
    app = tmp_path / "Test Program.EXE"
    app.write_bytes(b"MZ")
    (tmp_path / "private.dat").write_text("private")
    with pytest.raises(SystemExit):
        venus.arguments(["--app", str(app)])
    with pytest.raises(SystemExit):
        venus.arguments(["--serve", "--app", str(tmp_path / "private.dat")])
    with pytest.raises(SystemExit):
        venus.arguments(["--serve", "--app", str(app), "--dxgi-memory-mib", "4096"])
    args = venus.arguments(["--app", str(app), "--serve", "--dxvk", "--fps", "120"])
    assert args.fps == 120 and not args.internet_via
    assert (args.cpus, args.memory_mib, args.disk_mib) == (2, 4096, 8192)
    worker = Mock()
    worker.script.return_value = "32-bit launcher started the x64 DXVK probe\nGuest relay ready\n"
    venus.boot(worker, "test", args)
    assert [call.args for call in worker.write.call_args_list] == [
        ("test", venus.LAB / "runtime.tar.zst", "/opt/venus/runtime.tar.zst"),
        ("test", app, "/opt/venus/launch/Test Program.EXE"),
    ]
    assert worker.script.call_args_list[1].args[1] == "touch /opt/venus/standalone /opt/venus/native"
    with pytest.raises(RuntimeError, match="launcher check missing"):
        venus.check_probe("Guest relay ready", args)


def test_texture_check_and_adapter_description_are_verified_before_serving():
    args = venus.arguments(["--check-textures", "--dxgi-memory-mib", "4096"])
    assert not args.internet_via and not args.app
    size = "DXGI adapter MiB: dedicated 4096 shared 2048\r\nDXGI local budget MiB: 93409\r\n"
    check = "D3D11 textures verified: 18 x 4096x4096, 1152 MiB, 301989888 pixels\r\n"
    worker = Mock()
    worker.script.return_value = size + check
    venus.boot(worker, "test", args)
    calls = worker.script.call_args_list
    assert calls[1].args[-1] == 4096 and "$1" in calls[1].args[1]
    assert calls[2].args[1] == "touch /opt/venus/check-textures"
    assert calls[3].args[1] == venus.PLAY
    with pytest.raises(RuntimeError, match="texture check missing"):
        venus.check_probe(size + check.replace("301989888", "301989887"), args)
    with pytest.raises(RuntimeError, match="DXGI report missing"):
        venus.check_probe(check, args)
    for invalid in (size.replace("4096", "93409"), size.replace("2048", "8192")):
        with pytest.raises(RuntimeError, match="more memory"):
            venus.check_probe(invalid + check, args)


def test_online_installer_gets_only_enabled_public_roots(tmp_path, monkeypatch):
    app, config = tmp_path / "Setup.exe", tmp_path / "ca.conf"
    app.write_bytes(b"MZ")
    config.write_text("mozilla/Public.crt\n!mozilla/Disabled.crt\nprivate/Local.crt\n")
    (tmp_path / "Public.crt").write_text("public")
    monkeypatch.setattr(venus, "LAB", tmp_path)
    monkeypatch.setattr(venus, "CA_CONFIG", config)
    monkeypatch.setattr(venus, "MOZILLA", tmp_path)
    worker = Mock()
    bundles = []

    def upload(vm, path, dest):
        if dest == "/etc/ssl/certs/ca-certificates.crt":
            bundles.append(path.read_bytes())

    worker.write.side_effect = upload
    args = venus.arguments(["--serve", "--app", str(app), "--internet-via", "slirp"])
    venus.boot(worker, "test", args)
    assert bundles == [b"public\n"]
    assert worker.script.call_args_list[-2].args[1] == "touch /opt/venus/standalone"
    assert not list(tmp_path.rglob("ca-certificates.crt"))
    config.write_text("!mozilla/Public.crt\n")
    with pytest.raises(RuntimeError, match="no enabled"):
        venus.install_roots(worker, "test")


def test_larger_guest_does_not_enable_network_or_dxvk(tmp_path):
    app = tmp_path / "Launcher.exe"
    app.touch()
    args = venus.arguments(
        ["--serve", "--app", str(app), "--memory-mib", "10240", "--cpus", "4", "--disk-mib", "65536"]
    )
    assert (args.cpus, args.memory_mib, args.disk_mib) == (4, 10240, 65536)
    assert not args.internet_via and not args.dxvk


@pytest.mark.parametrize("size", [1024, 2048, 4096, 8192])
def test_gpu_window_goes_to_the_private_worker_only(size, tmp_path):
    args = venus.arguments(["--hostmem-mib", str(size)])
    assert not args.internet_via and not args.dxvk and args.dxgi_memory_mib is None
    vx = Mock(LIB=tmp_path)
    assert venus.guest(vx, args) is vx.guest.return_value
    settings = vx.guest.call_args.kwargs
    assert settings["hostmem_mib"] == size
    assert settings["memory"] == 2048 and settings["disk"] == 4096
    assert settings["internet_via"] is None


async def test_guest_failure_ends_the_private_server(monkeypatch):
    worker = Mock()
    worker.script.side_effect = RuntimeError("guest stopped")
    monkeypatch.setattr(venus.asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="guest stopped"):
        await venus.supervise(worker, "test")
    worker.script.assert_called_once()


@pytest.mark.parametrize(("status", "kills", "expected"), [(0, 0, 0), (7, 0, 7), (0, 1, 1), (137, 2, 1)])
def test_fresh_prefix_cannot_hide_a_guest_memory_failure(tmp_path, status, kills, expected):
    app = tmp_path / "app"
    app.write_text(f'#!/bin/sh\ntest "$1" = --init || exit 42\nexit {status}\n')
    app.chmod(0o700)
    (tmp_path / "vmstat").write_text(f"pgfault 70127\noom_kill {kills}\nnuma_hit 32000\n")
    result = subprocess.run(
        ["sh", "-euc", venus.INITIALIZE.replace("/proc/vmstat", "vmstat")],
        cwd=tmp_path,
        text=True,
        capture_output=True,
    )
    assert result.returncode == expected
    assert ("--memory-mib" in result.stderr) is bool(kills)


async def test_memory_warnings_leave_the_player_running(monkeypatch, capsys):
    monkeypatch.setattr(venus.asyncio, "sleep", AsyncMock())
    worker = Mock()
    worker.script.side_effect = ["0\n", "1\n", "", "1\n", "3\n", RuntimeError("guest stopped")]
    with pytest.raises(RuntimeError, match="guest stopped"):
        await venus.supervise(worker, "test")
    assert worker.script.call_count == 6
    warning = capsys.readouterr().err
    assert warning.count("--memory-mib") == 2
    assert "killed 1 process due to low memory" in warning
    assert "killed 3 processes" in warning
