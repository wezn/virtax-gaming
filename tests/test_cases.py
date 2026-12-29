import json
from copy import deepcopy
from dataclasses import replace

import pytest

from serve import cases
from serve.game import POWERS, Frame, Game, build_id
from serve.room import Refused


async def report(studio, room, power=85):
    p = room.admit(room.invite, None)
    await studio.command(p.ticket, {"op": "dash", "power": power})
    await studio.command(p.ticket, {"op": "report", "note": "Private note"})
    return room.reports[p.reported]


async def test_returned_state_replay_and_control(studio, room, tmp_path):
    r = await report(studio, room)

    async def cmd(op):
        await studio.command(studio.secret, {"op": op, "id": r.id})

    with pytest.raises(Refused):
        await cmd("test")
    await cmd("take")
    assert studio.inspection.frame.sha == r.point.first.sha
    await cmd("jump")
    jumped = studio.inspection.frame
    assert jumped.sha != r.point.first.sha
    with pytest.raises(Refused):
        await cmd("control")
    await cmd("test")
    before = r.results["original"]
    after = r.results["patched"]
    assert before["frame"] == r.point.first.sha and not before["passed"]
    assert before["blocked"] == 15
    assert after["passed"] and after["blocked"] == after["tested"] == 19
    await cmd("control")
    assert r.results["cleared"]["passed"] and r.results["cleared"]["rule"] == "discrete"
    assert r.results["cleared"]["wind"] != before["wind"]
    assert studio.inspection.frame.sha == jumped.sha
    assert studio.source.frame.sha == room.point.first.sha
    case = cases.export(room.point, r.point)
    assert case["game_sha256"] == build_id()
    path = tmp_path / "test.json"
    path.write_text(json.dumps(case))
    for private in (studio.secret, room.invite, room.point.name, r.note, r.id):
        assert private not in path.read_text()
    await studio.end()
    results = await cases.check_case(studio.engine, cases.read(path), "compare")
    assert results["initial_frame_equal"] and results["same_build"]
    assert results["original"]["frame_equal"] and results["patched"]["passed"]


async def test_unknown_or_malformed_fixture(studio, room, tmp_path):
    r = await report(studio, room)
    fixture = cases.export(room.point, r.point)
    with pytest.raises(ValueError):
        cases.export(room.point, replace(r.point, build="other"))
    with pytest.raises(ValueError):
        cases.export(room.point, replace(r.point, commands=()))
    for name, value in [
        ("format", "v2"),
        ("assert", "random"),
        ("game_sha256", None),
        ("action", {"dash": True}),
        ("observed", {}),
        ("pixels", {}),
        ("extra", True),
        ("start", 42),
    ]:
        with pytest.raises(ValueError):
            cases.validate(fixture | {name: value})
    for key, value in [("field", "abc"), ("actor", 123456), ("pulses", 7), ("tick", False), ("power", 100)]:
        bad = deepcopy(fixture)
        bad["start"][key] = value
        with pytest.raises(ValueError):
            cases.validate(bad)
    path = tmp_path / "bad.json"
    path.write_bytes(b" " * 8193)
    with pytest.raises(ValueError, match="8 KiB"):
        cases.read(path)
    path.write_bytes(b"[" * 3000 + b"]" * 3000)
    with pytest.raises(ValueError):
        cases.read(path)


async def test_detects_drift_before_claiming_success(studio, room):
    r = await report(studio, room)
    case = cases.export(room.point, r.point)
    case["start"]["field"] = "0" * 16
    with pytest.raises(RuntimeError, match="field"):
        await cases.check_case(studio.engine, case, "compare")
    await studio.review(r)
    r.point = replace(r.point, first=Frame("1" * 64, r.point.first.jpeg))
    with pytest.raises(RuntimeError, match="different frame"):
        await studio.verify(r)
    assert r.results["diverged"] and "patched" not in r.results
    assert not studio.inspection.dead


async def test_all_powers_against_live_gate(studio):
    e = studio.engine
    # Each sweep number is also checked by a real dash, including its postcondition.
    actual = []
    for power in POWERS:
        g = await e.restore(studio.begin)
        try:
            expected = bool(g.state["leaks"] & 1 << POWERS.index(power))
            await g.act("dash", power)
            assert (g.state["outcome"] == "escaped") == expected
            if expected:
                actual.append(power)
        finally:
            await g.close()
    assert actual == [60, 70, 85, 100]


async def test_failure_during_input_requires_a_restore(studio, room, monkeypatch):
    p = room.admit(room.invite, None)
    g = room.seats[0].game

    async def failed_monitor(*_):
        raise OSError("Display offline")

    with monkeypatch.context() as patch:
        patch.setattr(studio.engine, "screen", failed_monitor)
        with pytest.raises(OSError):
            await studio.command(p.ticket, {"op": "dash", "power": 55})
    assert g.broken and not g.busy
    with pytest.raises(RuntimeError):
        await g.capture()
    with pytest.raises(Refused):
        await studio.command(p.ticket, {"op": "report"})
    await studio.command(p.ticket, {"op": "retry"})
    assert g.dead and room.seats[0].game.frame.sha == room.point.first.sha


async def test_graphics_mismatch_fails_admission(studio):
    point = studio.begin
    changed = replace(point, first=Frame("0" * 64, point.first.jpeg))
    with pytest.raises(RuntimeError, match="display differs"):
        await studio.engine.restore(changed)
    with pytest.raises(RuntimeError, match="game changed"):
        await studio.engine.restore(replace(point, build="2" * 64))
    assert set(studio.engine.machines) == {studio.source.name}
    for args in [("unsupported", 0), ("status", 1), ("dash", 0), ("dash", True)]:
        with pytest.raises(ValueError):
            await Game(studio.engine, "none").act(*args)


async def test_six_pulses_are_bounded_and_portable(studio):
    fields = {studio.source.state["field"]}
    for _ in range(6):
        await studio.command(studio.secret, {"op": "pulse"})
        fields.add(studio.source.state["field"])
    assert len(fields) == 7
    with pytest.raises(Refused):
        await studio.command(studio.secret, {"op": "pulse"})
    await studio.command(studio.secret, {"op": "share"})
    room = studio.room
    r = await report(studio, room)
    fixture = cases.export(room.point, r.point)
    assert fixture["start"]["tick"] == 78
    await studio.command(studio.secret, {"op": "reset"})
    assert studio.source.state["tick"] == 18 and room.point.state["tick"] == 78
    trial = await cases.check_case(studio.engine, fixture, "original")
    assert trial["original"]["frame_equal"] and "patched" not in trial
    fixture["observed"]["tick"] += 1
    with pytest.raises(RuntimeError, match="tick"):
        await cases.check_case(studio.engine, fixture, "compare")
