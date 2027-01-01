"""The first built-in Range player can use the same sealed image as later players."""

import fcntl
from contextlib import ExitStack, contextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tools.launcher import windows_vm


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    events = []
    machine = windows_vm.WindowsMachine()
    builder = Mock(home=tmp_path / "builder")
    builder.script.side_effect = [
        "Finished shader pass\nFound device: Virtio-GPU Venus (NVIDIA GB10)\n"
        "three 640x360 frames verified and presented",
        "0",
    ]
    builder.record.side_effect = [{"disk": "venus"}, {"machine": None}]
    machine.worker = builder
    machine.builder = "venus"
    machine.workers = machine.stack.enter_context(ExitStack())
    machine.workers.callback(events.append, "retire builder")
    machine.build_lock = machine.stack.enter_context((tmp_path / "template.lock").open("a"))
    fcntl.flock(machine.build_lock, fcntl.LOCK_EX)

    @contextmanager
    def player():
        with (tmp_path / "template.lock").open("a") as publisher:
            with pytest.raises(BlockingIOError):
                fcntl.flock(publisher, fcntl.LOCK_EX | fcntl.LOCK_NB)
        events.append("start player worker")
        try:
            yield Mock(home=tmp_path / "player")
        finally:
            events.append("retire player worker")

    machine.template = Mock(
        private_boot=True, worker=player, vx=SimpleNamespace(VM="venus"), valid=Mock(return_value=True)
    )
    machine.template.save.side_effect = lambda w: events.append("save")

    def copy(args, **kw):
        assert args[1:4] == ["disk", "copy", "venus"]
        events.append("copy in " + args[0].parents[1].name)

    monkeypatch.setattr(windows_vm.subprocess, "run", copy)
    try:
        yield machine, events
    finally:
        machine.stack.close()


def test_first_range_retires_builder_before_cloning(prepared):
    machine, events = prepared
    machine.prepare()
    assert events == ["save"]  # An offline preparation needs no player worker.
    machine.start_copy()
    assert machine.cached and machine.details["start"].startswith("Copy-on-write disk")
    assert events == ["save", "retire builder", "start player worker", "copy in player"]
    with open(machine.build_lock.name, "a") as publisher:
        fcntl.flock(publisher, fcntl.LOCK_EX | fcntl.LOCK_NB)
    machine.vm = None  # The original player ended.
    machine.start_copy()
    assert events[-2:] == ["copy in player"] * 2
    machine.stack.close()
    assert events[-1] == "retire player worker"


@pytest.mark.parametrize("mode", ["full", "save failed", "replaced", "shader builder", "portable"])
def test_keep_builder_when_the_private_image_is_ineligible(prepared, mode):
    machine, events = prepared
    if mode == "full":
        machine.template.private_boot = False
    elif mode == "save failed":
        machine.template.save.side_effect = OSError
    elif mode == "replaced":
        machine.template.valid.return_value = False
    elif mode == "shader builder":
        machine.build = 0
    elif mode == "portable":
        machine.program = Mock()
    machine.prepare_disk()
    machine.start_copy()
    assert not machine.cached
    assert "retire builder" not in events and events[-1] == "copy in builder"


def test_failed_new_worker_never_reuses_the_retired_builder(prepared):
    machine, events = prepared
    machine.prepare()
    machine.template.worker = Mock(side_effect=RuntimeError("cannot restore"))
    with pytest.raises(RuntimeError, match="cannot restore"):
        machine.start_copy()
    assert machine.vm is None and events == ["save", "retire builder"]
    with pytest.raises(RuntimeError, match="detached template"):
        machine.start_copy()


@pytest.mark.parametrize("condition", ["missing", "full", "valid"])
def test_capacity_never_starts_a_range_builder(prepared, monkeypatch, condition):
    machine, events = prepared
    machine.prepared_only = True
    machine.template.valid.return_value = condition != "missing"
    machine.template.private_boot = condition != "full"
    machine.use_template = Mock()
    guest = Mock(side_effect=AssertionError("unexpected temporary builder"))
    monkeypatch.setattr(windows_vm.venus, "guest", guest)
    if condition == "valid":
        machine.open_ordinary(Mock(), Mock(), Mock())
        machine.use_template.assert_called_once_with()
    else:
        with pytest.raises(RuntimeError, match="prepared"):
            machine.open_ordinary(Mock(), Mock(), Mock())
        machine.use_template.assert_not_called()
    guest.assert_not_called()
    assert not events


@pytest.mark.parametrize("trial", [True, False])
def test_capacity_start_failure_cannot_invalidate_range(prepared, trial):
    machine, _ = prepared
    machine.prepared_only = trial
    machine.worker.script.side_effect = RuntimeError("could not check copy")
    with pytest.raises(RuntimeError, match="check copy"):
        machine.check_copy()
    assert machine.template.invalidate.call_count == int(not trial)
