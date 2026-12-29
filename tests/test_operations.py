import json
import time
from types import SimpleNamespace

import pytest
from prometheus_client.parser import text_string_to_metric_families
from test_http import auth, client, join

from serve.__main__ import monitoring_key
from serve.admission import Refused, new_key
from serve.library import StorageFull
from serve.operations import STALE_SECONDS
from serve.preview import Preview
from serve.room import REPAIR_DELAYS, Studio
from serve.storage import GIB
from serve.virtax import Virtax


@pytest.mark.parametrize("healthy", [True, False])
async def test_first_worker_probe_precedes_public_readiness(monkeypatch, healthy):
    async with Preview(fast=True) as engine:
        studio = Studio(engine)
        probe = studio.ops.probe
        async with client(studio, private=True) as admin:

            async def delayed():
                studio.ops.monitoring = True
                # Accept real HTTP requests while inventory is still pending.
                current = await admin.get("/api/state", headers=auth(studio.secret))
                state = await current.json()
                assert state["stage"] == "checking" and not state["warning"]
                assert (await admin.get("/ready")).status == 503
                with pytest.raises(Refused):
                    await studio.command(studio.secret, {"op": "share"})
                await probe()
                studio.ops.worker_ok = healthy

            monkeypatch.setattr(studio.ops, "probe", delayed)
            if healthy:
                await studio.boot(monitor=True)
                assert studio.stage == "ready" and not studio.view(None)[0]["warning"]
                assert (await admin.get("/ready")).status == 200
            else:
                with pytest.raises(RuntimeError, match="Worker unavailable"):
                    await studio.boot(monitor=True)
                assert studio.stage == "error" and (await admin.get("/ready")).status == 503
                assert not any(e["event"] == "ready" for e in studio.ops.events)
        await studio.source.close()
        await engine.discard(studio.begin)


async def test_liveness_readiness_metrics_and_redaction(studio, room):
    await studio.ops.probe()
    async with client(studio) as guest, client(studio, private=True) as admin:
        for path in ("/metrics", "/api/ops", "/api/library"):
            assert (await guest.get(path, headers=auth(studio.secret))).status == 404
            assert (await admin.get(path)).status == 401
        assert (await guest.get("/ready")).status == 200
        player = await join(guest, room.invite)
        note = "A sensitive note for its creator"
        for body in ({"op": "dash", "power": 85}, {"op": "report", "note": note}):
            assert (
                await guest.post("/api/action", json=body, headers=auth(player["ticket"]))
            ).status == 200
        for key in (player["ticket"], room.invite, studio.wall_key):
            assert (await admin.get("/metrics", headers=auth(key))).status == 403
        summary = await (await admin.get("/api/ops", headers=auth(studio.secret))).json()
        assert summary["playing"] == 1 and summary["returns"] == 1
        metrics = await (await admin.get("/metrics", headers=auth(studio.secret))).text()
        series = {metric.name for metric in text_string_to_metric_families(metrics)}
        assert {"ptm_ready", "ptm_waiting", "ptm_action_seconds", "ptm_http_requests"} <= series
        for secret in (
            studio.secret,
            room.invite,
            note,
            room.point.name,
            player["ticket"],
            player["name"],
            room.prompt,
        ):
            assert secret not in metrics and secret not in json.dumps(summary)
        studio.ops.checked -= STALE_SECONDS + 1
        assert (await guest.get("/ready")).status == 503
        assert (await guest.get("/health")).status == 200
        assert (await guest.post("/api/join", headers=auth(room.invite), json={})).status == 503
        assert await join(guest, room.invite, resume=player["ticket"]) == player
        await studio.ops.probe()
        assert (await guest.get("/ready")).status == 200
        studio.ops.draining = True
        assert (await guest.get("/ready")).status == 503
        assert (await guest.get("/health")).status == 200
        assert (await guest.get("/api/state", headers=auth(player["ticket"]))).status == 503


async def test_worker_poll_and_automatic_repair_do_not_reset_an_occupied_game(studio, room):
    player = room.admit(room.invite, None)
    seat, free, other = room.seats
    before = other.game.frame
    first, second = seat.game, free.game
    await studio.engine.remove(first.name)
    await studio.engine.remove(second.name)
    await studio.ops.probe()
    await room.repair()
    assert first.broken and second.broken
    assert seat.player is player and seat.game is first and not seat.op
    assert free.op == "offline" and free.retry_at > time.monotonic()
    with pytest.raises(Refused, match="not be confirmed"):
        await studio.command(player.ticket, {"op": "dash", "power": 80})
    free.retry_at = time.monotonic() - 1
    await room.repair()
    assert free.available and free.game is not second and free.game.frame == room.point.first
    assert other.game.frame is before and seat.game is first
    await studio.command(player.ticket, {"op": "retry"})
    assert seat.game is not first and seat.game.frame == room.point.first and seat.player is player


async def test_probe_ignores_a_guest_stopped_during_normal_seat_turnover(studio, room, monkeypatch):
    p = room.admit(room.invite, None)
    first = room.seats[0].game
    await studio.command(p.ticket, {"op": "dash", "power": 75})
    remove = studio.engine.remove

    async def retiring(name):
        await remove(name)
        if name == first.name:
            assert not first.dead
            await studio.ops.probe()

    monkeypatch.setattr(studio.engine, "remove", retiring)
    await studio.command(p.ticket, {"op": "leave"})
    assert first.dead and not first.broken and room.seats[0].available
    assert not any(e["event"] == "game unavailable" for e in studio.ops.events)


async def test_retry_budget_and_manual_override(studio, room, monkeypatch):
    seat = room.seats[0]
    attempts = []

    async def fail(point):
        attempts.append(point)
        raise ConnectionError()

    room.unavailable(seat)
    with monkeypatch.context() as m:
        m.setattr(studio.engine, "restore", fail)
        for _ in REPAIR_DELAYS:
            seat.retry_at = time.monotonic() - 1
            await room.repair()
        assert not seat.retry_at
        await room.repair()
        assert len(attempts) == len(REPAIR_DELAYS)
    await studio.command(studio.secret, {"op": "recover", "seat": 1})
    assert seat.available and not seat.failures


async def test_transient_worker_probe_failures(monkeypatch, studio, room):
    async def fail(**kwargs):
        raise ConnectionError()

    await studio.ops.probe()
    with monkeypatch.context() as m:
        m.setattr(studio.engine, "hardware", True)
        m.setattr(studio.engine, "api", fail, raising=False)
        await studio.ops.probe()
        assert studio.ops.reachable
        await studio.ops.probe()
        assert not studio.ops.reachable and studio.ops.reason
    await studio.ops.probe()
    assert studio.ops.reachable and not studio.ops.reason


def test_disk_reserve_covers_overlapping_mutations(tmp_path, monkeypatch):
    v = Virtax(tmp_path)
    monkeypatch.setenv("PTM_RESERVE_GIB", "4")
    monkeypatch.setattr("serve.virtax.shutil.disk_usage", lambda _: SimpleNamespace(free=7 * GIB))
    with v.disk_budget(2 * GIB):
        with pytest.raises(StorageFull), v.disk_budget(2 * GIB):
            pass
        assert v.writing == 2 * GIB
    assert v.writing == 0


def test_metrics_credentials_need_private_file(tmp_path):
    path = tmp_path / "metrics.key"
    path.write_text(new_key())
    path.chmod(0o644)
    with pytest.raises(ValueError):
        monitoring_key(path)
    path.chmod(0o600)
    assert monitoring_key(path) == path.read_text()
    path.write_text("short")
    with pytest.raises(ValueError):
        monitoring_key(path)


async def test_cleanup_failure_revokes_first_and_recovers_idempotently(studio, room, monkeypatch):
    player = room.admit(room.invite, None)
    await studio.command(player.ticket, {"op": "dash", "power": 85})
    await studio.command(player.ticket, {"op": "report"})
    await studio.command(studio.secret, {"op": "take", "id": player.reported})
    await studio.command(studio.secret, {"op": "present", "id": player.reported, "view": "run"})
    previous = studio.engine.remove

    async def fail_once(name):
        if name == room.seats[1].game.name:
            raise ConnectionError("Test disconnect")
        await previous(name)

    with monkeypatch.context() as m:
        m.setattr(studio.engine, "remove", fail_once)
        with pytest.raises(Refused, match="retry worker"):
            await studio.command(studio.secret, {"op": "end"})
        with pytest.raises(Refused):
            studio.authorize(player.ticket)
        with pytest.raises(Refused):
            room.admit(room.invite, None)
        assert not studio.presenting and set(studio.wall()[1]) == {0}
        assert studio.view(None)[0]["room"]["closing"]
        assert room.seats[0].game.dead and not room.seats[1].game.dead
        with pytest.raises(Refused, match="waiting"):
            await studio.command(studio.secret, {"op": "reset"})
    await studio.command(studio.secret, {"op": "end"})
    assert not studio.room and not studio.inspection and not studio.ops.reason
    assert len(studio.engine.machines) == len(studio.engine.points) == 1


async def test_strict_input_and_metrics_role(studio, room):
    from aiohttp.test_utils import TestClient, TestServer

    from serve.http import Gateway

    metrics = new_key()
    gate = Gateway(studio, origins=set(), metrics_key=metrics)
    async with TestClient(TestServer(gate.app)) as app:
        gate.origins.add(str(app.make_url("/")).rstrip("/"))
        assert (await app.get("/metrics", headers=auth(metrics))).status == 200
        for path in ("/api/state", "/api/ops", "/api/library"):
            assert (await app.get(path, headers=auth(metrics))).status == 401
        player = (await join(app, room.invite))["ticket"]
        headers = auth(player) | {"Content-Type": "application/json"}
        for data in ('{"op":"dash","power":50,"power":85}', '{"op":"dash","power":NaN}', b"\x80"):
            assert (await app.post("/api/action", data=data, headers=headers)).status == 400
        headers["Content-Encoding"] = "gzip"
        assert (await app.post("/api/action", data=b"{}", headers=headers)).status == 415
        assert not room.runs
