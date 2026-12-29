"""Account for guest, point and reserve budgets without allocating any worker resources."""

import json
import time
from types import SimpleNamespace

import pytest

from deploy.launcher import invoke
from serve import __main__ as cli
from serve import virtax
from serve.admission import Refused
from serve.game import ROOT
from serve.sizing import InsufficientCapacity, RoomBudget
from serve.storage import GIB


@pytest.mark.parametrize("seats", [1, 3, 8])
@pytest.mark.parametrize("source, captures", [(True, 2), (True, 0), (False, 1), (False, 0)])
def test_warm_room_boundaries(seats, source, captures):
    budget = RoomBudget(seats, 4 * GIB, source, captures)
    disk = (4 + 2 * seats + 2 * int(source) + 3 * captures) * GIB
    memory = (1 + seats + int(source)) * GIB
    assert (budget.disk, budget.memory) == (disk, memory)
    assert budget.capacity(memory, disk) == seats
    assert budget.capacity(0, 0) == 0
    assert budget.capacity(500 * GIB, 500 * GIB) == 8
    budget.check(memory, disk)
    with pytest.raises(InsufficientCapacity, match="available memory"):
        budget.check(memory - 1, disk)
    with pytest.raises(InsufficientCapacity, match="including the reserve"):
        budget.check(memory, disk - 1)
    with pytest.raises(InsufficientCapacity, match=r"memory and .*disk"):
        budget.check(memory - 1, disk - 1)


async def test_doctor_and_preflight_distinguish_recovery(tmp_path, monkeypatch, capsys):
    for name in ("bin/virtax-virgl", "bin/virtax-gpud", "bin/vx", "guest/virgl", "token", "url"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()

    class FakeWorker:
        async def connect(self):
            self.client = self

        async def api(self):
            return {
                "node": {"arch": "aarch64", "kernel": "test", "available_kib": 5 * GIB // 1024},
                "machines": [],
            }

        async def close(self):
            self.closed = True

    worker = FakeWorker()
    monkeypatch.setenv("PTM_RESERVE_GIB", "4")
    monkeypatch.setattr(cli, "HOME", tmp_path)
    monkeypatch.setattr(cli, "verify_stage", lambda: "verified")
    monkeypatch.setattr(cli, "Virtax", lambda: worker)
    monkeypatch.setattr(cli.shutil, "disk_usage", lambda path: SimpleNamespace(free=12 * GIB))
    with pytest.raises(InsufficientCapacity, match="18 GiB free disk"):
        await cli.doctor(3)
    assert worker.closed
    await cli.doctor(3, recovering=True)
    assert "Recovery budget for 3 seats" in capsys.readouterr().out
    with pytest.raises(ValueError, match="seats"):
        await cli.doctor(9)


async def test_current_capacity_counts_live_disk_reservations(tmp_path, monkeypatch):
    worker = virtax.Virtax(tmp_path)

    async def inventory():
        return {"node": {"available_kib": 4 * GIB // 1024}}

    monkeypatch.setenv("PTM_RESERVE_GIB", "4")
    monkeypatch.setattr(worker, "api", inventory)
    monkeypatch.setattr(virtax.shutil, "disk_usage", lambda path: SimpleNamespace(free=10 * GIB))
    await worker.check_room(3)
    with worker.disk_budget(GIB), pytest.raises(InsufficientCapacity, match="disk"):
        await worker.check_room(3)
    assert worker.writing == 0


async def test_warning_is_advisory_before_sharing_and_private(studio, monkeypatch):
    ops = studio.ops
    assert ops.new_room_seats is None
    with monkeypatch.context() as m:
        m.setattr(studio.engine, "hardware", True)
        ops.memory, ops.free = 3 * GIB, 100 * GIB
        assert not ops.reason and ops.new_room_seats == 2
        assert "2 of 3" in studio.view(None)[0]["warning"]
        assert "ptm_new_room_seats 2.0" in ops.prometheus().decode()
        ops.memory = 10 * GIB
        assert not ops.sizing_warning and ops.new_room_seats == 8
        ops.free = ops.reserve + 4 * GIB
        assert ops.new_room_seats == 0
        ops.monitoring = True
        ops.checked = time.monotonic() - 120
        assert ops.new_room_seats is None and not ops.sizing_warning
    ops.monitoring = False
    await studio.share("")
    player = studio.room.admit(studio.room.invite, None)
    assert "warning" not in studio.view(player)[0]
    assert "new_room_seats" not in json.dumps(studio.view(player)[0])


async def test_refused_capacity_leaves_creator_intact(studio, monkeypatch):
    async def insufficient(_):
        raise InsufficientCapacity("The room needs more available memory.")

    source = studio.source
    points = set(studio.engine.points)
    with monkeypatch.context() as m:
        m.setattr(studio.engine, "hardware", True)
        m.setattr(studio.engine, "check_room", insufficient, raising=False)
        with pytest.raises(Refused, match="memory") as err:
            await studio.share("")
    assert err.value.status == 503
    assert not studio.room and studio.source is source and set(studio.engine.points) == points
    await studio.share("")
    assert studio.room.active


def test_installed_defaults_use_private_proof_path_and_selected_seats(tmp_path):
    profile = (ROOT / "deploy/studio.toml").read_text().replace("seats = 3", "seats = 5")
    (tmp_path / "studio.toml").write_text(profile)
    proof, env = invoke(tmp_path, ROOT, ["prove"])
    assert proof[-3:] == ["prove", "--out", str(tmp_path / "state/proof")]
    assert env["PTM_STATE_DIR"] == str(tmp_path / "state")
    doctor, _ = invoke(tmp_path, ROOT, ["doctor"])
    assert doctor[-3:] == ["doctor", "--seats", "5"]
