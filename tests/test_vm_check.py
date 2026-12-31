"""The optional host check must never start a viewer or touch a personal title."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from tools.launcher import vm_check


@pytest.fixture
def host(tmp_path, monkeypatch):
    monkeypatch.setattr(vm_check, "CONFIG", tmp_path)
    monkeypatch.setattr(vm_check, "host", lambda: "Test host")
    monkeypatch.setattr(vm_check, "flight", Mock(return_value="Flight OK"))
    image = SimpleNamespace(private_boot=True, valid=Mock(return_value=True))
    monkeypatch.setattr(vm_check, "windows", Mock(return_value=image))
    monkeypatch.setattr(vm_check, "prepare", Mock())
    monkeypatch.setattr(vm_check, "command", Mock())
    return image


def test_preflight_does_not_build_by_default_or_replace_valid_image(host, capsys):
    assert vm_check.run(["range"], build=True) == 0
    assert "copy-on-write, template ready" in capsys.readouterr().out
    host.private_boot = False
    host.valid.return_value = False
    assert vm_check.run(["range"]) == 0
    report = capsys.readouterr().out
    assert "full disk copy, first launch" in report
    assert "virtax_range" in report
    vm_check.prepare.assert_not_called()
    vm_check.command.assert_not_called()
    vm_check.flight.assert_not_called()


def test_preflight_prepares_once_and_checks_publication(host):
    host.valid.return_value = False
    assert vm_check.run(["range"], build=True) == 1
    vm_check.prepare.assert_called_once_with()
    vm_check.prepare.reset_mock()
    vm_check.prepare.side_effect = lambda: setattr(host.valid, "return_value", True)
    assert vm_check.run(["range"], build=True) == 0
    vm_check.prepare.assert_called_once_with()


def test_isolated_demo_check_never_reads_the_personal_library(host, monkeypatch, capsys):
    monkeypatch.setattr(vm_check, "read", Mock(side_effect=AssertionError))
    assert vm_check.run(["range", "slipstream"], check_library=False) == 0
    vm_check.read.assert_not_called()
    assert "library.json" not in capsys.readouterr().out
    vm_check.prepare.assert_not_called()


def test_host_failure_still_checks_other_components_without_exposing_paths(host, monkeypatch, capsys):
    host.valid.return_value = False
    monkeypatch.setattr(vm_check, "host", Mock(side_effect=OSError("/private/game/title")))
    vm_check.flight.side_effect = vm_check.SetupError("Stage the game")
    assert vm_check.run(["range", "slipstream"], build=True) == 1
    report = capsys.readouterr().out
    assert "/private" not in report and "OSError" in report and "Stage the game" in report
    vm_check.prepare.assert_not_called()


def test_encoder_probe_uses_only_black_frames(host):
    assert vm_check.run(["slipstream"], probe=True) == 0
    vm_check.windows.assert_not_called()
    assert vm_check.command.call_count == 2
    for call, codec in zip(vm_check.command.call_args_list, ("av1", "h264"), strict=True):
        args = call.args
        assert args[0] == "ffmpeg" and args.count("-i") == 1
        assert args[args.index("-i") + 1] == "color=black:size=1920x1080:rate=120"
        assert args[args.index("-frames:v") + 1] == "3"
        assert f"{codec}_nvenc" in args


def test_builder_always_closes(monkeypatch):
    machine = Mock()
    machine.prepare.side_effect = RuntimeError("Builder failed")
    monkeypatch.setattr(vm_check, "WindowsMachine", Mock(return_value=machine))
    with pytest.raises(RuntimeError, match="Builder failed"):
        vm_check.prepare()
    machine.close.assert_called_once_with()


def test_only_prepare_builds_a_missing_slipstream_checkpoint(monkeypatch):
    monkeypatch.setattr(vm_check.worker, "gpu_tools", Mock())
    monkeypatch.setattr(vm_check, "profile", Mock())
    monkeypatch.setattr(vm_check, "verify_stage", Mock())
    monkeypatch.setattr(vm_check.Path, "is_file", lambda p: True)
    monkeypatch.setattr(vm_check.flight_cache, "build", AsyncMock())
    monkeypatch.setattr(vm_check.flight_cache, "current", Mock(side_effect=[None, True, None, True]))
    assert "fresh boot" in vm_check.flight()
    assert "checkpoint ready" in vm_check.flight(build=True)
    vm_check.flight_cache.build.assert_not_awaited()
    assert "checkpoint ready" in vm_check.flight(build=True)
    vm_check.flight_cache.build.assert_awaited_once_with()
