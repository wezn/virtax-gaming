import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from serve import library, recovery
from serve.__main__ import claim_port
from serve.admission import Refused


async def test_recovery_contains_only_immutable_points_and_no_credentials(studio, room, tmp_path):
    p = room.admit(room.invite, None)
    await studio.command(p.ticket, {"op": "dash", "power": 85})
    await studio.command(p.ticket, {"op": "report", "note": "Review this"})
    prefix = "ptm-0123456789"

    def named(point, number):
        return replace(point, name=f"{prefix}-p{number:06x}")

    run = room.reports[p.reported]
    report = replace(run, point=named(run.point, 3))
    source = SimpleNamespace(
        engine=SimpleNamespace(prefix=prefix, home=tmp_path),
        studio=SimpleNamespace(begin=named(studio.begin, 1), games=None),
        prompt=room.prompt,
        count=room.count,
        runs=room.runs,
        point=named(room.point, 2),
    )
    path = tmp_path / (prefix + ".room")
    journal = recovery.Journal(path, 7850)
    await journal.write(source, [report])
    snap = recovery.for_port(tmp_path, 7850)
    assert snap.points == {source.studio.begin.name, source.point.name, report.point.name}
    assert snap.meta["reports"][0]["note"] == "Review this"
    await snap.check_game(None)
    for token in (studio.secret, studio.wall_key, p.ticket, room.invite):
        assert token not in path.read_text()
    meta = json.loads(path.read_bytes())
    meta["point"]["name"] = "ptm-1111111111-p000002"
    path.write_text(json.dumps(meta))
    with pytest.raises(ValueError, match="verify"):
        recovery.Snapshot.read(path)
    meta["metadata_sha256"] = library.fingerprint(meta)
    path.write_text(json.dumps(meta))
    with pytest.raises(ValueError, match="Unexpected"):
        recovery.Snapshot.read(path)
    journal.clear()
    assert not path.exists()


async def test_acknowledgement_waits_for_durable_state_and_failed_save_can_retry(studio, room):
    class Recorder:
        fail = True

        def __init__(self):
            self.commits = []

        async def write(self, r, reports):
            await asyncio.sleep(0)
            if self.fail:
                raise OSError("Saving failed")
            self.commits.append([x.id for x in reports])

        def clear(self):
            self.commits.clear()

    journal = studio.journal = Recorder()
    a, b = (room.admit(room.invite, None) for _ in range(2))
    for p in (a, b):
        await studio.command(p.ticket, {"op": "dash", "power": 85})
    prior = set(studio.engine.points)
    with pytest.raises(OSError):
        await studio.command(a.ticket, {"op": "report"})
    assert not a.reported and not room.pending and not room.reports
    assert studio.engine.points == prior
    journal.fail = False
    await asyncio.gather(*(studio.command(p.ticket, {"op": "report"}) for p in (a, b)))
    assert set(journal.commits[-1]) == set(room.reports) == {a.reported, b.reported}
    journal.fail = True
    with pytest.raises(OSError):
        await studio.command(studio.secret, {"op": "dismiss", "id": a.reported})
    assert room.reports[a.reported].point.name in studio.engine.points
    journal.fail = False
    await studio.command(studio.secret, {"op": "dismiss", "id": b.reported})
    assert journal.commits[-1] == [a.reported]
    await studio.end()
    assert not journal.commits


def test_startup_lock_covers_the_full_studio_lifetime(tmp_path, monkeypatch):
    monkeypatch.setattr("serve.__main__.LOCAL", tmp_path)
    with claim_port(7600):
        with pytest.raises(RuntimeError, match="running"), claim_port(7600):
            pass
        with claim_port(7601):
            pass
    with claim_port(7600):
        pass


async def test_end_during_durable_write_never_acknowledges_a_lost_submission(studio, room, monkeypatch):
    writing, release = asyncio.Event(), asyncio.Event()
    protected = set()

    class SlowJournal:
        async def write(self, r, reports):
            protected.update(report.point.name for report in reports)
            writing.set()
            await release.wait()

        def clear(self):
            protected.clear()

    discard = studio.engine.discard

    async def check(point):
        assert point.name not in protected
        await discard(point)

    monkeypatch.setattr(studio.engine, "discard", check)
    studio.journal = SlowJournal()
    p = room.admit(room.invite, None)
    await studio.command(p.ticket, {"op": "dash", "power": 55})
    submit = asyncio.create_task(studio.command(p.ticket, {"op": "report"}))
    await asyncio.wait_for(writing.wait(), 3)
    close = asyncio.create_task(studio.command(studio.secret, {"op": "end"}))
    await asyncio.sleep(0)
    assert room.closed and not close.done()
    release.set()
    with pytest.raises(Refused, check=lambda e: e.status == 410):
        await submit
    await asyncio.wait_for(close, 3)
    assert not protected and not p.reported and not room.unaccepted and not room.reports
    assert studio.engine.points == {studio.begin.name}
