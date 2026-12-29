"""Retrieve private tests and notes from a stopped session without a build or GPU worker."""

import asyncio
import json
import os
import shutil
import sys
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_results import send

from serve import __main__ as cli
from serve import collection, library, recovery, results, storage
from serve.bundle import Bundle
from serve.game import ROOT
from serve.preview import Preview
from serve.room import Studio

SESSION = "ptm-0123456789"
STAR = ROOT / ".build/startrail"


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "LOCAL", tmp_path)
    monkeypatch.setattr(cli, "OWNERS", storage.directory(tmp_path / "workers"))
    monkeypatch.setattr(results, "FOLDER", tmp_path / "results")
    monkeypatch.setenv("VIRTAX_HOME", str(tmp_path / "disconnected-worker"))
    monkeypatch.setenv("VIRTAX_MESA", str(tmp_path / "missing-mesa"))
    monkeypatch.setenv("PTM_STATE_DIR", str(tmp_path))


async def write(studio):
    room = studio.room

    def named(point, number):
        return replace(point, name=f"{SESSION}-p{number:06x}")

    copy = SimpleNamespace(
        studio=SimpleNamespace(begin=named(studio.begin, 0), games=None),
        engine=SimpleNamespace(
            prefix=SESSION, home=cli.LOCAL, bundle=studio.bundle, label=studio.engine.label
        ),
        prompt=room.prompt,
        count=room.count,
        runs=room.runs,
        point=named(room.point, 1),
    )
    reports = [replace(r, point=named(r.point, n)) for n, r in enumerate(room.reports.values(), 2)]
    journal = recovery.Journal(cli.OWNERS / (SESSION + ".room"), 7850)
    await journal.write(copy, reports)
    return journal.path


async def command(*arguments, exit_code=0):
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "serve",
        "recover-results",
        *arguments,
        env=os.environ.copy(),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, error = await asyncio.wait_for(process.communicate(), 15)
    assert process.returncode == exit_code, error.decode()
    assert b"private" not in out.lower() and b"private" not in error.lower()
    return (error if exit_code else out).decode().strip()


async def test_no_changes_to_journal_or_worker_and_same_result_id_as_live(studio, room):
    p = await send(studio, 85, "Private feedback")
    await send(studio, 65, "Another note")
    await studio.command(studio.secret, {"op": "take", "id": p.reported})
    await studio.command(studio.secret, {"op": "test", "id": p.reported})
    expected = results.capture(room, collection.selection(room))
    path = await write(studio)
    before = path.read_bytes()
    with cli.claim_port(7850):
        assert "running" in await command(SESSION, exit_code=2)
    assert not results.FOLDER.exists()
    key = await cli.recover_results(SESSION)
    assert key == results.identity(expected) and results.read(key)["data"] == expected
    assert await command(SESSION) == "Saved results " + key
    assert len(results.catalogue()["sets"]) == 1
    assert path.read_bytes() == before and not (cli.LOCAL / "disconnected-worker").exists()
    stored = results.path_for(key).read_text()
    for value in (SESSION, p.ticket, studio.secret, studio.wall_key, room.invite, '"jpeg"', '"gpu_bytes"'):
        assert value not in stored


async def test_reject_malformed_or_inconsistent_recovery_before_saving(studio, room):
    await send(studio, 75, "Do not publish a corrupt batch")
    path = await write(studio)
    original = path.read_bytes()
    for section, key, value in (
        ("root", "port", 0),
        ("root", "runs", -1),
        ("root", "joined", True),
        ("root", "game", []),
        ("row", "when", True),
        ("row", "verification", "passed"),
        ("row", "point", None),
        ("returned", "state", None),
        ("returned", "build", "f" * 64),
    ):
        saved = json.loads(original)
        row = saved["reports"][0]
        part = {"root": saved, "row": row, "returned": row["point"]}[section]
        part[key] = value
        saved["metadata_sha256"] = library.fingerprint(saved)
        path.write_text(json.dumps(saved))
        with pytest.raises(ValueError):
            await cli.recover_results(SESSION)
    path.write_bytes(b"[" * 3000 + b"]" * 3000)
    await command(SESSION, exit_code=2)
    assert not results.FOLDER.exists()


@pytest.mark.parametrize("portable", [True, False])
async def test_original_custom_build_can_be_offline_for_extraction(tmp_path, portable):
    folder = tmp_path / "my-game"
    shutil.copytree(STAR, folder)
    path = folder / "moment.json"
    meta = json.loads(path.read_bytes()) | {"title": "Custom board"}
    if not portable:
        del meta["replay"]
    path.write_text(json.dumps(meta))
    async with Preview(fast=True, bundle=Bundle.read(folder)) as engine:
        studio = Studio(engine)
        await studio.boot()
        await studio.share("Private challenge")
        room = studio.room
        player = room.admit(room.invite, None)
        await studio.command(player.ticket, {"op": "move", "button": 2})
        await studio.command(player.ticket, {"op": "report", "note": "Private note"})
        expected = results.capture(room, collection.selection(room))
        journal = await write(studio)
    await command(SESSION, "--game", STAR, exit_code=2)
    original = journal.read_bytes()
    old = json.loads(original)
    del old["game"]
    old["metadata_sha256"] = library.fingerprint(old)
    journal.write_text(json.dumps(old))
    assert "original build" in await command(SESSION, exit_code=2)
    key = (await command(SESSION, "--game", folder)).split()[-1]
    assert results.read(key)["data"] == expected
    results.forget(key, key)
    journal.write_bytes(original)
    shutil.rmtree(folder)
    assert await command(SESSION) == "Saved results " + key
    assert results.view(results.read(key))["runnable"] == portable
    assert results.read(key)["data"] == expected and journal.read_bytes() == original


async def test_bad_empty_and_changed_recovery_never_publish(studio, room, monkeypatch):
    await write(studio)
    with pytest.raises(ValueError, match="no submitted"):
        await cli.recover_results(SESSION)
    with pytest.raises(ValueError):
        await cli.recover_results("../" + SESSION)
    await send(studio, 55, "Do not publish damaged data")
    path = await write(studio)
    original = path.read_bytes()
    path.write_bytes(original.replace(b"Do not", b"Should"))
    with pytest.raises(ValueError, match="verify"):
        await cli.recover_results(SESSION)
    path.write_bytes(original)
    read = recovery.Snapshot.read
    first = read(path)
    changed = replace(first, meta=first.meta | {"joined": 999})
    values = iter([first, changed])
    monkeypatch.setattr(recovery.Snapshot, "read", staticmethod(lambda _: next(values)))
    with pytest.raises(RuntimeError, match="changed"):
        await cli.recover_results(SESSION)
    assert not results.FOLDER.exists()
