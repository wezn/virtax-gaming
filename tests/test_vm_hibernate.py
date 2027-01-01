"""Offline checks for the protected handoff in the GB10 checkpoint experiment."""

import hashlib
import json
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from tools.launcher import vm_hibernate_test as trial


def test_interrupted_launcher_waits_for_its_unit_before_removing_storage(tmp_path, monkeypatch):
    monkeypatch.setattr(trial.slipstream, "GAME", tmp_path / "slipstream")
    monkeypatch.setattr(trial.vm_demo, "RUNTIME", tmp_path)
    monkeypatch.setattr(trial.vm_demo, "check_idle", Mock())
    monkeypatch.setattr(trial.time, "sleep", Mock())
    monkeypatch.setattr(trial.capacity_host, "cpu", lambda: (0, 1))
    monkeypatch.setattr(trial.capacity_host, "host_sample", lambda: ({}, set()))
    monkeypatch.setattr(trial.capacity_host, "check", Mock())
    monkeypatch.setattr(trial.subprocess, "check_output", lambda *a, **kw: "ext2/ext3")
    child = Mock()
    child.poll.return_value = None

    def launch(args, **kwargs):
        assert kwargs["start_new_session"] and "--wait" in args and "--collect" in args
        root = Path(next(v.split("=", 2)[2] for v in args if v.startswith("--setenv=PTM_STATE_DIR=")))
        assert root.parent == tmp_path

        def wait():
            assert root.is_dir()
            if child.wait.call_count == 1:
                raise KeyboardInterrupt

        child.wait.side_effect = wait
        return child

    monkeypatch.setattr(trial.subprocess, "Popen", launch)
    with pytest.raises(KeyboardInterrupt):
        trial.launch(1, None)
    assert child.wait.call_count == 2 and not list(tmp_path.iterdir())


def evidence():
    data = trial.flight_save.FLIGHT.pack(1, 5, 80, 3, 0, 0.2, 40, 1, 1, 1, 2.5, b"private-marker!!")
    return trial.Proof(data, "private-disk", b"verified pixels")


def machine(root):
    engine = AsyncMock()
    engine.home = root
    engine.record.return_value = {"phase": "paused"}
    engine.renderer.return_value = b'{"checkpointable":true,"journal_bytes":112}'
    engine.capture.return_value = ("point", {})
    return SimpleNamespace(
        vm="test", engine=engine, save_build="b" * 64, resume=AsyncMock(), close=AsyncMock()
    )


@pytest.mark.parametrize("phase, supported", [("running", True), ("paused", False)])
async def test_refuse_an_active_or_uncapturable_game(tmp_path, phase, supported):
    source = machine(tmp_path)
    source.engine.record.return_value["phase"] = phase
    source.engine.renderer.return_value = json.dumps({"checkpointable": supported})
    with pytest.raises(ValueError):
        await trial.capture(source, tmp_path / "archive", {})
    source.engine.capture.assert_not_called()
    source.engine.write_archive.assert_not_called()
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("fault", ["corrupt", "limit"])
async def test_failed_archive_recovers_the_original_controls(tmp_path, monkeypatch, fault):
    source, proof, report = machine(tmp_path), evidence(), {}

    async def write(point, path, *, maximum, reserve):
        assert point == "point" and reserve and maximum <= trial.MAX_ARCHIVE
        if maximum == 4096:
            raise trial.StorageFull("test budget")
        path.write_bytes(b"synthetic archive")
        path.chmod(0o600)
        return trial.runtimes.checksum(path)

    source.engine.write_archive.side_effect = write
    monkeypatch.setattr(trial.flight_cache, "validate", Mock())
    monkeypatch.setattr(trial, "worker", imported := Mock(side_effect=AssertionError))
    monkeypatch.setattr(trial, "verify", verified := AsyncMock())
    assert await trial.handoff(source, tmp_path / "test.vxpt", proof, report, fault) is None
    source.engine.discard.assert_awaited_once_with("point")
    imported.assert_not_called()
    source.resume.assert_awaited_once()
    verified.assert_awaited_once_with(source, proof)
    source.close.assert_not_called()
    assert report["source_regained_control"] and "handoff_ms" not in report


async def test_mismatched_replay_never_counts_as_a_handoff(tmp_path, monkeypatch):
    source, proof, report = machine(tmp_path), evidence(), {}
    monkeypatch.setattr(trial, "capture", AsyncMock(return_value="digest"))
    monkeypatch.setattr(trial, "restore", AsyncMock(side_effect=ValueError("Different flight")))
    monkeypatch.setattr(trial, "verify", verified := AsyncMock())
    with pytest.raises(ValueError, match="Different flight"):
        await trial.handoff(source, tmp_path / "test.vxpt", proof, report, None)
    source.resume.assert_awaited_once()
    verified.assert_awaited_once_with(source, proof)
    assert "handoff_ms" not in report


@pytest.mark.parametrize("reason", [trial.DifferentFlight, trial.DamagedArchive])
async def test_marker_fault_rejects_only_a_wrong_guest_receipt(tmp_path, monkeypatch, reason):
    source, proof, report = machine(tmp_path), evidence(), {}
    monkeypatch.setattr(trial, "capture", AsyncMock(return_value="digest"))

    async def restore(path, digest, build, compared):
        assert compared.disk == proof.disk and compared.picture == proof.picture
        assert compared.flight[:-16] == proof.flight[:-16]
        assert compared.flight[-16:] != proof.flight[-16:]
        assert source.resume.await_count == 0
        raise reason("Rejected copy")

    monkeypatch.setattr(trial, "restore", restore)
    monkeypatch.setattr(trial, "verify", verified := AsyncMock(return_value={"control_ms": 80}))
    attempt = trial.handoff(source, tmp_path / "test.vxpt", proof, report, "marker")
    if reason is trial.DifferentFlight:
        assert await attempt is None
    else:
        with pytest.raises(trial.DamagedArchive):
            await attempt
    source.resume.assert_awaited_once()
    verified.assert_awaited_once_with(source, proof)
    assert report == {"source_regained_control": True, "fallback": {"control_ms": 80}}
    source.close.assert_not_called()


async def test_live_source_stays_until_verified_then_only_disk_remains(tmp_path, monkeypatch):
    source, proof, events = machine(tmp_path), evidence(), []
    monkeypatch.setattr(trial, "FlightMachine", Mock(return_value=source))
    monkeypatch.setattr(trial.flight_save, "build_id", lambda: source.save_build)
    monkeypatch.setattr(trial.flight_cache, "current", lambda: True)
    monkeypatch.setattr(trial, "play", AsyncMock(return_value=proof))
    monkeypatch.setattr(
        trial,
        "usage",
        AsyncMock(side_effect=[{"anon_mib": 150, "tmpfs_mib": 400}, {"anon_mib": 50, "tmpfs_mib": 0}, {}]),
    )

    async def capture(machine, path, report, *, maximum, pages):
        assert machine is source
        path.write_bytes(b"snapshot")
        events.append("capture")
        return hashlib.sha256(path.read_bytes()).hexdigest()

    async def restore(path, digest, build, expected):
        assert expected == proof and digest == trial.runtimes.checksum(path)
        events.append("restore")
        return {"control_ms": 1}

    source.close.side_effect = lambda: events.append("release")
    monkeypatch.setattr(trial, "capture", capture)
    monkeypatch.setattr(trial, "restore", restore)
    report = await trial.trial(None, tmp_path, 1, None)
    assert events == ["capture", "restore", "release", "restore"]
    assert report["released_anon_tmpfs_mib"] == 500
    assert "private" not in repr(proof) + json.dumps(report)
    assert proof.flight[-16:].hex() not in json.dumps(report)


@pytest.mark.parametrize("mismatch", ["scanout", "disk", "flight"])
async def test_replay_checks_more_than_the_score(tmp_path, monkeypatch, mismatch):
    copy, proof = machine(tmp_path), evidence()
    monkeypatch.setattr(trial, "picture", lambda raw: b"wrong" if mismatch == "scanout" else proof.picture)
    copy.engine.script.return_value = "wrong" if mismatch == "disk" else proof.disk
    monkeypatch.setattr(trial.flight_save, "verify_guest", AsyncMock())

    @asynccontextmanager
    async def tunnel(*args):
        yield None

    monkeypatch.setattr(trial.slipstream, "tunnel", tunnel)
    wrong_marker = proof.flight[:-16] + b"another-marker!!"
    monkeypatch.setattr(trial.flight_save, "exchange", read := AsyncMock(return_value=wrong_marker))
    with pytest.raises(ValueError, match=f"Different {mismatch}"):
        await trial.verify(copy, proof)
    if mismatch == "flight":
        read.assert_awaited_once_with(None, play=True)
    else:
        read.assert_not_called()


async def test_private_disk_ticket_stops_before_play(tmp_path, monkeypatch):
    root = tmp_path / "clean"
    root.mkdir()
    (root / "boot.ext4").write_bytes(bytes(4096))
    monkeypatch.setattr(trial.flight_cache, "ROOT", root)
    point = SimpleNamespace(name="clean", clone=AsyncMock())
    monkeypatch.setattr(trial.flight_cache, "current", lambda: point)
    source = machine(tmp_path)
    source.start_worker = AsyncMock()
    source.engine.reserve = Mock(return_value=source.vm)
    folder = tmp_path / "disks" / source.vm
    folder.mkdir(parents=True)
    (folder / "volume.ext4").write_bytes(bytes(512))
    with pytest.raises(ValueError, match="complete copy"):
        await trial.play(source, 1)
    source.engine.script.assert_not_called()
    source.engine.capture.assert_not_called()
    assert (root / "boot.ext4").read_bytes() == bytes(4096)


@pytest.mark.parametrize("kind", ["shared", "symlink", "hardlink", "oversize"])
async def test_refuse_unsafe_archive_before_worker_start(tmp_path, monkeypatch, kind):
    path = tmp_path / "test.vxpt"
    path.write_bytes(b"test")
    path.chmod(0o600)
    digest = trial.runtimes.checksum(path)
    if kind == "shared":
        path.chmod(0o644)
    elif kind == "symlink":
        moved = path.rename(tmp_path / "target")
        path.symlink_to(moved)
    elif kind == "hardlink":
        (tmp_path / "link").hardlink_to(path)
    else:
        monkeypatch.setattr(trial, "MAX_ARCHIVE", 3)
    monkeypatch.setattr(trial, "worker", opened := Mock(side_effect=AssertionError))
    with pytest.raises(trial.DamagedArchive):
        await trial.restore(path, digest, "b" * 64, evidence())
    opened.assert_not_called()
