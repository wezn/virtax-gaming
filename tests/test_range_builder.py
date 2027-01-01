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
