"""Exercise the real launcher and VM control sockets without a systemd unit, GPU or game."""

import asyncio
import json
import sys
import tempfile
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import WSMsgType, WSServerHandshakeError
from aiohttp.test_utils import TestClient, TestServer

from tools import gamecast
from tools.launcher import range_cache, server, standby, vm_service
from tools.launcher.library import Library, write
from tools.launcher.range_video import RangeVideo, encoding
from tools.launcher.standby import Standby
from tools.launcher.vm_service import VMService
from tools.launcher.windows_vm import WindowsMachine

HOST = {"Host": "localhost:7928"}
ORIGIN = {**HOST, "Origin": "http://localhost:7928"}
AUTH = {**ORIGIN, "Authorization": "Bearer private"}
TICKET = "1234567890abcdef"


class Machine:
    def __init__(self):
        self.calls = []
        self.streams = []
        self.video = AsyncMock()
        self.prime = AsyncMock()
        self.prepare_resume = AsyncMock()

    def open(self):
        self.calls.append("open")

    def prepare(self):
        self.calls.append("prepare")

    def create(self):
        self.calls.append("create")

    def resume(self):
        self.calls.append("resume")

    def pause(self):
        self.calls.append("pause")

    async def stream(self, ws, *, on_tune=None, on_usage=None, on_detach=None, **settings):
        self.streams.append(settings)
        await ws.send_bytes(b"guest frame")
        async for msg in ws:
            if msg.type == WSMsgType.TEXT:
                await ws.send_bytes(msg.data.encode())

    def discard(self):
        self.calls.append("discard")

    def close(self):
        self.calls.append("close")


async def wait_until(predicate):
    async with asyncio.timeout(3):
        # Observe the same status file and socket as the library.
        while not predicate():  # noqa: ASYNC110
            await asyncio.sleep(0.005)


@asynccontextmanager
async def service(machine, *, idle=60, phase="ready", game="range"):
    # Short paths keep the Unix socket within the kernel's 108-byte limit.
    with tempfile.TemporaryDirectory() as folder:
        directory = Path(folder)
        client = Standby(game=game)
        client.directory = directory
        client.socket = directory / "game.sock"
        room = VMService(directory, TICKET, machine, idle=idle, game=game)
        task = asyncio.create_task(room.run())
        try:
            await wait_until(lambda: room.phase == phase or task.done())
            if task.done():
                await task
            assert room.phase == phase
            yield client, room
        finally:
            room.stop()
            await asyncio.wait_for(task, timeout=3)
            assert machine.calls[-1] == "close"
            assert client.state()["phase"] == "off"


def app(tmp_path, client=None, *others):
    cfg = tmp_path / "library.json"
    write(
        cfg,
        {
            "apps": [{"id": k, "name": k, "command": ["/bin/true"]} for k in ("range", "host")],
            "virtax_slipstream": bool(others),
        },
    )
    sessions = server.Sessions()
    sessions.current = Mock(return_value=None)
    sessions.start = AsyncMock()
    sessions.control = AsyncMock()
    library = Library(cfg, tmp_path / "shelf.json")
    application = server.application(
        7928, "private", library=library, sessions=sessions, standby=[client, *others] if client else []
    )
    return TestClient(TestServer(application)), sessions


async def test_wait_for_preparation_does_not_hold_the_library_or_claim_a_vm(tmp_path):
    standby = Standby()
    state = {"phase": "loading", "ticket": TICKET, "session": None}
    watched = asyncio.Event()

    def read():
        watched.set()
        return dict(state)

    standby.state = Mock(side_effect=read)
    client, host = app(tmp_path, standby)
    route = "/api/status?watch=range&phase=loading"
    async with client, asyncio.timeout(1):
        assert (await client.get(route, headers=ORIGIN)).status == 401
        assert not watched.is_set()
        pending = asyncio.ensure_future(client.get(route, headers=AUTH))
        await watched.wait()
        assert not pending.done()
        assert (await client.get("/api/status", headers=AUTH)).status == 200
        assert (await client.get("/api/status?watch=host&phase=loading", headers=AUTH)).status == 200
        state["phase"] = "ready"
        assert (await (await pending).json())["standby"]["range"]["phase"] == "ready"
        assert (await client.get(route, headers=AUTH)).status == 200
        host.start.assert_not_awaited()
        assert not state["session"]


async def test_owner_only_activation_and_explicit_vm_launch(tmp_path):
    standby = Standby()
    standby.enable = AsyncMock()
    standby.claim = AsyncMock()
    standby.state = Mock(return_value={"phase": "off", "ticket": "", "session": None})
    enable = {"id": "range", "enabled": True}
    play = {"id": "range", "ticket": TICKET, "height": 1080, "fps": 60}
    client, host = app(tmp_path)
    async with client:
        assert "standby" not in await (await client.get("/api/library", headers=AUTH)).json()
        assert (await client.post("/api/standby", headers=AUTH, json=enable)).status == 400
        assert (await client.post("/api/start", headers=AUTH, json=play)).status == 400
        host.start.assert_not_awaited()
    client, host = app(tmp_path, standby)
    async with client:
        for headers in (ORIGIN, {**AUTH, "Origin": "https://other.test"}):
            assert (await client.post("/api/standby", headers=headers, json=enable)).status in (401, 403)
        for bad in ({"enabled": 1}, {"id": "host"}, {"quality": []}):
            assert (await client.post("/api/standby", headers=AUTH, json=enable | bad)).status == 400
        host.current.return_value = {"sid": "other"}
        assert (await client.post("/api/standby", headers=AUTH, json=enable)).status == 409
        host.current.return_value = None
        standby.enable.assert_not_awaited()
        assert (await client.post("/api/standby", headers=AUTH, json=enable)).status == 200
        standby.enable.assert_awaited_once_with(fps=60, codec="av1", quality="balanced", keep=True)
        for bad in ({"ticket": None}, {"ticket": "../"}, {"id": "host"}, {"height": 1440}):
            assert (await client.post("/api/start", headers=AUTH, json=play | bad)).status == 400
        standby.claim.assert_not_awaited()
        host.start.assert_not_awaited()
        assert (await client.post("/api/start", headers=AUTH, json=play)).status == 200
        standby.claim.assert_awaited_once_with(TICKET, 60)
        host.start.assert_not_awaited()
        del play["ticket"]
        assert (await client.post("/api/start", headers=AUTH, json=play)).status == 200
        host.start.assert_awaited_once_with("range", 1080, 60, "")


async def test_user_unit_accepts_only_fixed_program_and_video_presets(monkeypatch):
    client = Standby()
    client.state = Mock(return_value={"phase": "off"})
    program = AsyncMock(return_value=SimpleNamespace(wait=AsyncMock(return_value=1)))
    monkeypatch.setattr(standby.asyncio, "create_subprocess_exec", program)
    with pytest.raises(ValueError, match="prepare"):
        await client.enable(fps="--arg", codec="--unit=other", quality="--malicious")
    args = program.await_args.args
    assert "--user" in args and "--property=RuntimeDirectoryMode=0700" in args
    assert "--property=KillMode=mixed" in args and "--unit=virtax-range.service" in args
    assert args[-7:-4] == ("tools.launcher.vm_service", "range", "keep")
    assert args[-3:] == ("av1", "60", "balanced")
    assert "--arg" not in args and "--malicious" not in args and "--unit=other" not in args
    assert f"--setenv=VIRTAX_SRC={standby.CHECKOUT}" in args
    assert f"--setenv=VIRTAX_MESA={standby.STAGE}" in args
    assert not any("VIRTAX_GAME_TEMPORARY_OWNER" in arg for arg in args)
    with pytest.raises(ValueError, match="temporary units"):
        Standby(owner_pid=1)


async def test_preload_forwards_just_the_configured_worker_locations(monkeypatch, tmp_path):
    monkeypatch.setattr(standby, "HOME", tmp_path / "gpu profile")
    monkeypatch.setattr(standby, "IMAGE", "ubuntu:24.04")
    monkeypatch.setenv("VIRTAX_UNRELATED", "should-stay-private")
    client = Standby(game="slipstream")
    client.state = Mock(return_value={"phase": "off"})
    program = AsyncMock(return_value=SimpleNamespace(wait=AsyncMock(return_value=1)))
    monkeypatch.setattr(standby.asyncio, "create_subprocess_exec", program)
    with pytest.raises(ValueError, match="prepare"):
        await client.enable()
    args = program.await_args.args
    assert f"--setenv=VIRTAX_HOME={tmp_path / 'gpu profile'}" in args
    assert "--setenv=VIRTAX_IMAGE=ubuntu:24.04" in args
    assert not any("should-stay-private" in arg for arg in args)


@pytest.mark.skipif(not hasattr(vm_service.os, "pidfd_open"), reason="Linux test harness")
async def test_disposable_vm_released_on_abrupt_test_exit():
    owner = await asyncio.create_subprocess_exec(
        sys.executable, "-c", "import sys; sys.stdin.read()", stdin=asyncio.subprocess.PIPE
    )
    stopped = asyncio.Event()
    try:
        with vm_service.follow_process(owner.pid, stopped.set):
            assert not stopped.is_set()
            owner.kill()
            await asyncio.wait_for(stopped.wait(), 3)
    finally:
        owner.stdin.close()
        await owner.wait()
    stopped.clear()
    with vm_service.follow_process(owner.pid, stopped.set):
        assert stopped.is_set()


async def test_real_socket_auth_single_viewer_pause_reconnect_and_clean_copy(tmp_path):
    machine = Machine()
    async with service(machine) as (vm, room):
        client, host = app(tmp_path, vm)
        async with client:
            data = {"id": "range", "ticket": TICKET, "height": 1080, "fps": 120}
            bad = data | {"ticket": "b" * 16}
            assert (await client.post("/api/start", headers=AUTH, json=bad)).status == 409
            started = await (await client.post("/api/start", headers=AUTH, json=data)).json()
            sid = started["session"]["sid"]
            assert started["session"]["virtual"] and started["standby"]["range"]["phase"] == "paused"
            assert (await client.post("/api/start", headers=AUTH, json=data)).status == 409
            assert machine.calls == ["open", "prepare", "create", "pause"]
            machine.prime.assert_awaited_once()
            with pytest.raises(ValueError):
                await vm.disable(TICKET)
            url = f"/stream/{sid}"
            async with client.ws_connect(url, headers=ORIGIN) as forbidden:
                await forbidden.send_str("wrong")
                assert (await forbidden.receive()).data == 1008
            assert not machine.streams
            async with client.ws_connect(url + "?quality=high&fps=120", headers=ORIGIN) as ws:
                await ws.send_str("private")
                assert await ws.receive_bytes() == b"guest frame"
                assert room.phase == "playing"
                await ws.send_str('["ping"]')
                assert await ws.receive_bytes() == b"\x06"
                await ws.send_json(["key", "Space", True])
                assert json.loads(await ws.receive_bytes()) == ["key", "Space", True]
                async with client.ws_connect(url, headers=ORIGIN) as second:
                    await second.send_str("private")
                    assert (await second.receive()).data == 4009
            await wait_until(lambda: room.phase == "paused")
            assert machine.calls[-2:] == ["resume", "pause"]
            assert vm.state()["session"]["sid"] == sid
            other = {"sid": "0" * 16}
            assert (await client.post("/api/stop", headers=AUTH, json=other)).status == 409
            async with client.ws_connect(url + "?codec=h264&fps=120", headers=ORIGIN) as ws:
                await ws.send_str("private")
                assert await ws.receive_bytes() == b"guest frame"
                assert machine.streams == [
                    {"fps": 120, "codec": "av1", "quality": "high"},
                    {"fps": 60, "codec": "h264", "quality": "balanced"},
                ]
                assert (await client.post("/api/stop", headers=AUTH, json={"sid": sid})).status == 200
                await ws.receive()
            await wait_until(lambda: room.phase == "ready")
            assert machine.calls[-3:] == ["discard", "create", "pause"]
            assert room.ticket != TICKET and not room.session
            assert (await client.post("/api/start", headers=AUTH, json=data)).status == 409
            async with client.ws_connect(url, headers=ORIGIN) as stale:
                await stale.send_str("private")
                assert (await stale.receive()).data == 4004
            with pytest.raises(ValueError):
                await vm.disable(TICKET)
            host.start.assert_not_awaited()
            host.control.assert_not_awaited()
            await vm.disable(room.ticket)


async def test_advance_connection_needs_an_authenticated_click_and_valid_reservation(tmp_path):
    machine = Machine()
    async with service(machine) as (vm, room):
        client, host = app(tmp_path, vm)
        async with client:
            url = "/stream/ready"
            options = {"codec": "av1", "quality": "high", "fps": 90}
            play = {**options, "id": "range", "ticket": TICKET, "height": 1080}
            with pytest.raises(WSServerHandshakeError) as failure:
                await client.ws_connect(url, headers=HOST)
            assert failure.value.status == 403
            async with client.ws_connect(url, headers=ORIGIN) as ws:
                await ws.send_str("wrong")
                assert (await ws.receive()).data == 1008
            for error in (
                {"ticket": "f" * 16},
                {"id": "host"},
                {"height": 900},
                {"quality": ["bad"]},
                {"lastViewer": None},
                {"switchFrom": []},
                {"switchFrom": "b" * 16},
                {"fps": 600},
                {"sid": TICKET},
            ):
                async with client.ws_connect(url, headers=ORIGIN) as ws:
                    await ws.send_str("private")
                    await ws.send_json(play | error)
                    assert (await ws.receive()).data == 4004
            async with (
                client.ws_connect(url, headers=ORIGIN) as waiting,
                client.ws_connect(url, headers=ORIGIN) as active,
            ):
                await waiting.send_str("private")
                await active.send_str("private")
                assert room.phase == "ready" and not room.session and not machine.streams
                await active.send_json(play)
                sid = (await active.receive_json())["session"]["sid"]
                assert await active.receive_bytes() == b"guest frame"
                assert machine.streams == [options]
                await waiting.send_json(play)
                assert (await waiting.receive()).data == 4009
            await wait_until(lambda: room.phase == "paused")
            async with client.ws_connect(url, headers=ORIGIN) as ws:
                await ws.send_str("private")
                await ws.send_json({**options, "sid": sid, "codec": "h264"})
                assert (await ws.receive_json())["session"]["sid"] == sid
                assert await ws.receive_bytes() == b"guest frame"
                assert machine.streams[-1] == {"codec": "h264", "fps": 60, "quality": "high"}
            await wait_until(lambda: room.phase == "paused")
            await vm.end(sid)
            await wait_until(lambda: room.phase == "ready")
            async with client.ws_connect(url, headers=ORIGIN) as ws:
                await ws.send_str("private")
                await ws.send_json(play)
                assert (await ws.receive()).data == 4004
                assert room.phase == "ready" and not room.session
            host.start.assert_not_awaited()
            host.control.assert_not_awaited()


async def test_launcher_shutdown_closes_waiting_tabs_and_pauses_the_player(tmp_path):
    machine = Machine()
    async with service(machine) as (vm, room):
        client, host = app(tmp_path, vm)
        async with client:
            sockets = [await client.ws_connect("/stream/ready", headers=ORIGIN) for _ in range(4)]
            # One active, two idle, one still waiting for authentication.
            for ws in sockets[:3]:
                await ws.send_str("private")
            await sockets[0].send_json(
                {
                    "id": "range",
                    "ticket": TICKET,
                    "height": 1080,
                    "fps": 60,
                    "codec": "av1",
                    "quality": "high",
                }
            )
            sid = (await sockets[0].receive_json())["session"]["sid"]
            assert await sockets[0].receive_bytes() == b"guest frame"
            async with asyncio.timeout(2):
                _, *replies = await asyncio.gather(
                    client.server.app.shutdown(), *(ws.receive() for ws in sockets)
                )
            assert all(reply.type == WSMsgType.CLOSE and reply.data == 1012 for reply in replies)
            await wait_until(lambda: room.phase == "paused")
            assert room.session["sid"] == sid and len(machine.streams) == 1
            host.start.assert_not_awaited()
            host.control.assert_not_awaited()


async def test_only_an_explicit_move_from_the_current_viewer_transfers_control(tmp_path):
    machine = Machine()
    async with service(machine) as (vm, room):
        client, host = app(tmp_path, vm)
        url = "/stream/ready"
        settings = {"codec": "av1", "quality": "high", "fps": 90}

        async def screen():
            return (await (await client.get("/api/status", headers=AUTH)).json())["standby"]["range"]

        async with client:
            async with client.ws_connect(url, headers=ORIGIN) as first:
                await first.send_str("private")
                await first.send_json({**settings, "id": "range", "ticket": TICKET, "height": 1080})
                sid = (await first.receive_json())["session"]["sid"]
                assert await first.receive_bytes() == b"guest frame"
                lease = (await screen())["viewer"]
                stop = await client.post("/api/stop", headers=AUTH, json={"sid": sid, "ifIdle": True})
                assert stop.status == 409 and (await screen())["viewer"] == lease
                move = {**settings, "sid": sid, "moveFrom": lease}
                async with client.ws_connect(url, headers=ORIGIN) as forbidden:
                    await forbidden.send_str("wrong")
                    assert (await forbidden.receive()).data == 1008
                for error in (
                    {"moveFrom": None},
                    {"lastViewer": lease},
                    {"moveFrom": "stale"},
                    {"sid": "f" * 16},
                    {"quality": "wrong"},
                    {"fps": 999},
                    {"ticket": TICKET},
                ):
                    async with client.ws_connect(url, headers=ORIGIN) as stale:
                        await stale.send_str("private")
                        await stale.send_json(move | error)
                        assert (await stale.receive()).data == 4004
                assert machine.streams == [settings]
                await first.send_str('["ping"]')
                assert await first.receive_bytes() == b"\x06"
                async with client.ws_connect(url, headers=ORIGIN) as second:
                    await second.send_str("private")
                    await second.send_json(move)
                    assert (await first.receive()).data == 4010
                    assert (await second.receive_json())["session"]["sid"] == sid
                    assert await second.receive_bytes() == b"guest frame"
                    assert (await screen())["viewer"] != lease
                    assert machine.calls[-3:] == ["resume", "pause", "resume"]
                    async with client.ws_connect(url, headers=ORIGIN) as stale:
                        await stale.send_str("private")
                        await stale.send_json(move)
                        assert (await stale.receive()).data == 4004
                    await second.send_str('["ping"]')
                    assert await second.receive_bytes() == b"\x06"
            await wait_until(lambda: room.phase == "paused")
            assert "viewer" not in await screen()
            host.start.assert_not_awaited()
            host.control.assert_not_awaited()


async def test_switch_retains_each_paused_vm_and_routes_end_to_the_requested_session(tmp_path):
    async with (
        service(Machine()) as (first, room),
        service(Machine(), game="slipstream") as (second, flight),
    ):
        client, host = app(tmp_path, first, second)
        async with client:
            settings = {"fps": 60, "quality": "balanced", "codec": "av1"}

            @asynccontextmanager
            async def open_vm(command):
                async with client.ws_connect("/stream/ready", headers=ORIGIN) as ws:
                    await ws.send_str("private")
                    await ws.send_json({**settings, **command})
                    state = await ws.receive_json()
                    assert await ws.receive_bytes() == b"guest frame"
                    yield state["session"]["sid"]

            async with open_vm({"id": "range", "height": 1080, "ticket": TICKET}) as one:
                assert room.phase == "playing" and flight.phase == "ready"
                conflict = await client.post(
                    "/api/start",
                    headers=AUTH,
                    json={"id": "slipstream", "height": 1080, "ticket": TICKET, "fps": 60},
                )
                assert conflict.status == 409
            await wait_until(lambda: room.phase == "paused")
            async with open_vm({"id": "slipstream", "height": 1080, "ticket": TICKET}) as two:
                assert room.phase == "paused" and flight.phase == "playing"
            await wait_until(lambda: flight.phase == "paused")
            status = await (await client.get("/api/status", headers=AUTH)).json()
            assert status["session"]["sid"] == two
            assert status["standby"]["range"]["session"]["sid"] == one
            assert status["standby"]["slipstream"]["session"]["sid"] == two
            async with open_vm({"sid": one}) as same:
                assert one == same and flight.phase == "paused" and room.phase == "playing"
                stopped = await client.post("/api/stop", headers=AUTH, json={"sid": two, "release": True})
                assert (await stopped.json())["session"]["sid"] == one
                await wait_until(lambda: second.state()["phase"] == "off")
                assert room.session["sid"] == one and room.phase == "playing"
            await wait_until(lambda: room.phase == "paused")
            host.current.return_value = {"sid": "current-host", "app": "host"}
            async with client.ws_connect("/stream/ready", headers=ORIGIN) as ws:
                await ws.send_str("private")
                await ws.send_json({**settings, "sid": one})
                assert (await ws.receive()).data == 4004
            assert room.phase == "paused" and not host.control.called


async def test_switch_waits_for_input_release_and_pause_but_not_gpu_teardown(tmp_path):
    first = Machine()
    controls = Mock()
    started, finish = asyncio.Event(), asyncio.Event()
    old_stream = first.stream

    async def closing_video():
        try:
            started.set()
            await asyncio.Future()
        finally:
            await finish.wait()

    async def stream(ws, *, on_detach, **options):
        await gamecast.stream(controls, old_stream(ws, **options), closing_video(), on_detach=on_detach)

    first.stream = stream
    async with (
        service(first) as (vm, room),
        service(Machine(), game="slipstream") as (other, flight),
    ):
        client, host = app(tmp_path, vm, other)
        await vm.claim(TICKET, 60)
        sid = room.session["sid"]
        try:
            async with (
                client,
                client.ws_connect(f"/stream/{sid}", headers=ORIGIN) as current,
                client.ws_connect("/stream/ready", headers=ORIGIN) as waiting,
            ):
                await current.send_str("private")
                assert await current.receive_bytes() == b"guest frame"
                await started.wait()
                await waiting.send_str("private")
                await waiting.send_json(
                    {
                        "switchFrom": sid,
                        "id": "slipstream",
                        "ticket": TICKET,
                        "fps": 60,
                        "height": 1080,
                        "quality": "balanced",
                        "codec": "av1",
                    }
                )
                # Reordering on the network cannot evict another viewer.
                await current.send_str('["ping"]')
                assert await current.receive_bytes() == b"\x06"
                assert room.phase == "playing" and flight.phase == "ready"
                await current.close()
                state = await waiting.receive_json(timeout=2)
                assert state["session"]["app"] == "slipstream"
                assert await waiting.receive_bytes() == b"guest frame"
                controls.close.assert_called_once()
                assert room.phase == "paused" and flight.phase == "playing"
                assert room.using.locked() and first.calls[-1] == "pause"
                first.prepare_resume.assert_not_awaited()
                finish.set()
                await wait_until(lambda: not room.using.locked())
                assert first.calls.count("pause") == 2  # initial preload and the switch
                host.start.assert_not_awaited()
        finally:
            finish.set()


async def test_prepare_resume_only_after_pause_expires_without_waking_vm(tmp_path, monkeypatch):
    monkeypatch.setattr(vm_service, "RESUME_SECONDS", 0.05)
    machine = Machine()
    async with service(machine) as (vm, room):
        client, _ = app(tmp_path, vm)
        async with client:
            await vm.claim(TICKET, 60)
            sid = vm.state()["session"]["sid"]
            async with client.ws_connect(f"/stream/{sid}?fps=60&quality=high", headers=ORIGIN) as ws:
                await ws.send_str("private")
                assert await ws.receive_bytes() == b"guest frame"
                machine.prepare_resume.assert_not_awaited()
            await wait_until(lambda: room.next_encoder and room.next_encoder[1].done())
            assert room.phase == "paused" and machine.calls[-1] == "pause"
            machine.prepare_resume.assert_awaited_once_with(codec="av1", fps=60, quality="high")
            assert machine.video.close.await_count == 2
            assert vm.state()["session"]["sid"] == sid
            invalid = await client.post("/api/stop", headers=AUTH, json={"sid": sid, "release": "true"})
            assert invalid.status == 400 and vm.state()["phase"] == "paused"
            stop = await client.post("/api/stop", headers=AUTH, json={"sid": sid, "release": True})
            assert stop.status == 200
            await wait_until(lambda: vm.state()["phase"] == "off")
        assert machine.calls == ["open", "prepare", "create", "pause", "resume", "pause", "close"]


async def test_abandoned_encoder_does_not_survive_end():
    machine = Machine()
    entered, cancelled = asyncio.Event(), asyncio.Event()

    async def delayed(**settings):
        entered.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    machine.prepare_resume.side_effect = delayed
    async with service(machine) as (vm, room):
        await vm.claim(TICKET, 60)
        take = asyncio.Event()
        room.next_encoder = take, asyncio.create_task(room.prepare_resume(take))
        await asyncio.wait_for(entered.wait(), timeout=2)
        await vm.end(vm.state()["session"]["sid"])
        await wait_until(lambda: vm.state()["phase"] == "ready")
        assert cancelled.is_set() and not room.next_encoder
        assert machine.calls[-3:] == ["discard", "create", "pause"]


async def test_unclaimed_expiry_and_preparation_failure_cleanup():
    machine = Machine()
    async with service(machine, idle=0.08) as (vm, _):
        await wait_until(lambda: vm.state()["phase"] == "off")
        assert machine.calls == ["open", "prepare", "create", "pause", "close"]
    machine = Machine()
    machine.create = Mock(side_effect=RuntimeError("private host details"))
    async with service(machine, phase="failed") as (vm, room):
        await wait_until(lambda: machine.calls[-1] == "close")
        assert room.viewer is None and "private host" not in json.dumps(vm.state())
        with pytest.raises(ValueError):
            await vm.claim(TICKET, 60)
        await vm.disable(TICKET)


async def test_claim_without_first_frame_still_expires_and_cleans_up():
    machine = Machine()
    async with service(machine, idle=0.1) as (vm, room):
        await vm.claim(TICKET, 60)
        assert room.phase == "paused" and room.session and not room.played
        await wait_until(lambda: vm.state()["phase"] == "off")
        assert machine.calls == ["open", "prepare", "create", "pause", "close"]


@pytest.mark.parametrize("claimed", [False, True])
async def test_expired_game_is_unavailable_while_its_worker_shuts_down(claimed):
    machine = Machine()
    closing, finish = threading.Event(), threading.Event()

    def close():
        closing.set()
        finish.wait(timeout=2)
        machine.calls.append("close")

    machine.close = close
    async with service(machine, idle=0.1) as (vm, _):
        if claimed:
            await vm.claim(TICKET, 60)
        try:
            await wait_until(closing.is_set)
            state = vm.state()
            assert state["phase"] == "releasing"
            assert not state["session"] and state["expires"] is None
            assert state["ticket"] != TICKET
            with pytest.raises(ValueError):
                await vm.claim(TICKET, 60)
        finally:
            finish.set()


async def test_release_during_preparation_waits_for_worker_cleanup():
    machine = Machine()
    waiting = threading.Event()
    machine.open = lambda: waiting.wait(timeout=2)
    async with service(machine, phase="booting") as (vm, room):
        try:
            await vm.disable(TICKET)
            assert room.stopping and not machine.calls
        finally:
            waiting.set()
    assert machine.calls == ["close"]


def test_memory_backed_copies_need_space_and_executable_storage(monkeypatch):
    monkeypatch.setattr(Path, "is_mount", lambda self: True)
    monkeypatch.setattr(range_cache.os, "access", lambda *args: True)
    fs = SimpleNamespace(f_flag=0, f_bavail=12 << 18, f_frsize=4096)
    monkeypatch.setattr(range_cache.os, "statvfs", lambda path: fs)
    assert range_cache.scratch(32768) == "/dev/shm"
    assert range_cache.scratch(8192) == "/tmp"
    fs.f_flag = range_cache.os.ST_NOEXEC
    assert range_cache.scratch(32768) == "/tmp"
    fs.f_flag = 0
    fs.f_bavail -= 1
    assert range_cache.scratch(32768) == "/tmp"


def test_detached_disk_is_the_only_cache_input(tmp_path):
    d = tmp_path / "disks/venus"
    d.mkdir(parents=True)
    write(d / "config.json", {"name": "venus", "size_mib": 4096, "image": {"reference": "base"}})
    with (d / "volume.ext4").open("wb") as file:
        file.truncate(4096 << 20)
    (d / "user-data").write_text("never copy me")
    template = range_cache.Template.__new__(range_cache.Template)
    template.path = tmp_path / "cached"
    template.vx = SimpleNamespace(VM="venus", IMAGE="base")
    template.version = {"format": 1}
    worker = Mock(home=tmp_path)
    worker.api.return_value = {"machines": []}
    worker.record.return_value = {"machine": "in-use"}
    with pytest.raises(RuntimeError, match="detached"):
        template.save(worker)
    assert not template.valid()
    worker.record.return_value = {"machine": None}
    template.save(worker)
    assert template.valid()
    assert {item.name for item in template.path.iterdir()} == {"config.json", "volume.ext4", "version.json"}
    template.version["format"] += 1
    assert not template.valid()
    template.version["format"] -= 1
    (template.path / "volume.ext4").chmod(0o600)
    assert not template.valid()
    (template.path / "volume.ext4").write_bytes(b"truncated")
    assert not template.valid()
    template.invalidate()
    assert not (template.path / "version.json").exists()


def test_template_must_pass_checks_and_detach_before_use():
    vm = WindowsMachine()
    vm.builder = "venus"
    vm.worker = Mock()
    vm.template = Mock()
    vm.worker.script.return_value = "Guest relay ready"
    with pytest.raises(RuntimeError, match="shader"):
        vm.prepare()
    vm.worker.api.assert_not_called()
    checks = "Finished shader pass\nFound device: Virtio-GPU Venus (NVIDIA GB10)\nthree 640x360 frames verified and presented"
    vm.worker.script.side_effect = [checks, "0"]
    vm.worker.record.side_effect = [{"disk": "venus"}, {"machine": "venus"}]
    with pytest.raises(RuntimeError, match="still in use"):
        vm.prepare()
    assert vm.disk is None
    vm.template.save.assert_not_called()
    with pytest.raises(RuntimeError, match="template"):
        vm.create()
    vm.vm = vm.disk = "venus"
    with pytest.raises(RuntimeError, match="player disk"):
        vm.discard()


def test_private_boot_pins_a_read_only_template_without_copying_it(tmp_path):
    source = tmp_path / "template with a ' in the name"
    disk = tmp_path / "worker/disks/venue"
    source.mkdir()
    disk.mkdir(parents=True)
    (source / "config.json").write_bytes(b"metadata")
    image = source / "volume.ext4"
    image.write_bytes(b"read only contents" * 64)
    image.chmod(0o600)
    with pytest.raises(PermissionError):
        range_cache.private_boot(source, disk, tmp_path / "vmm")
    image.chmod(0o400)
    vmm = tmp_path / "test vmm"
    vmm.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    vmm.chmod(0o700)
    wrapper = range_cache.private_boot(source, disk, vmm)
    result = range_cache.subprocess.check_output([wrapper, "--orders", "private socket"], text=True)
    assert result.splitlines() == ["--gamecast-base", str(image), "--orders", "private socket"]
    ticket = (disk / "volume.ext4").read_bytes()
    assert (disk / "config.json").read_bytes() == b"metadata"
    assert len(ticket) == 512 and image.read_bytes() not in ticket
    stat = image.stat()
    sec, ns = divmod(stat.st_mtime_ns, 10**9)
    stamp = f"VIRTAX-GAMECAST-1\n{stat.st_dev}:{stat.st_ino}:{stat.st_size}:{sec}:{ns}\n"
    assert ticket == stamp.encode().ljust(512, b"\0")
    assert str(image).encode() not in ticket


def test_private_boot_requires_explicit_vmm_support(tmp_path):
    binary = tmp_path / "vmm"
    assert b"--gamecast-base" not in range_cache.features(binary)
    binary.write_text("#!/bin/sh\necho 'Options: --ram-file PATH'\n")
    binary.chmod(0o700)
    assert b"--gamecast-base" not in range_cache.features(binary)
    binary.write_text('#!/bin/sh\ntest "$1" = --help && echo "  --gamecast-base PATH"\n')
    assert b"--gamecast-base " in range_cache.features(binary)


def test_game_volume_becomes_a_data_disk_without_copying_it(tmp_path):
    template = object.__new__(range_cache.Template)
    template.path, template.vmm = tmp_path / "template", tmp_path / "vmm"
    worker = SimpleNamespace(home=tmp_path / "worker")
    (worker.home / "disks").mkdir(parents=True)
    image = tmp_path / "game.ext4"
    image.write_bytes(b"game contents" * 100_000)
    image.chmod(0o400)
    template.game_volumes = False
    with pytest.raises(RuntimeError, match="cannot share"):
        template.attach_game(worker, image)
    template.game_volumes = True
    template.vmm.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    template.vmm.chmod(0o700)
    base = template.path / "volume.ext4"
    range_cache.boot_wrapper(worker.home, template.vmm, base)
    assert template.attach_game(worker, image) == "game"
    disk = worker.home / "disks/game"
    assert (disk / "volume.ext4").read_bytes() == range_cache.ticket(image)
    assert range_cache.read(disk / "config.json")["size_mib"] == 2
    found = range_cache.subprocess.check_output([worker.home / "boot-vmm", "--orders"], text=True)
    assert found.splitlines() == ["--gamecast-base", str(base), "--gamecast-data", str(image), "--orders"]
    link = tmp_path / "link"
    link.symlink_to(image)
    with pytest.raises(PermissionError):
        range_cache.ticket(link)


@pytest.mark.parametrize("codec", ["av1", "h264"])
def test_raw_guest_encoding_has_no_host_capture(codec):
    args, _ = encoding(codec, 60, 32)
    assert args[args.index("-pix_fmt") + 1] == "nv12"
    assert args[args.index("-c:v") + 1] == f"{codec}_nvenc"
    assert args[args.index("-b:v") + 1] == "32M"
    assert "x11grab" not in args


async def test_incompatible_prepared_encoder_is_discarded(monkeypatch):
    video = RangeVideo()
    video.key = (60, ["old configuration"])
    send = AsyncMock()
    monkeypatch.setattr("tools.launcher.range_video.venus.video", send)
    await video.send(None, "copy", "av1", None, 120, set(), (1920, 1080), bitrate=48)
    assert video.key is None
    assert send.await_args.args[-1] == 120
    assert "48M" in send.await_args.kwargs["encoder_args"]


@pytest.mark.parametrize("fault", ["disconnect", "encoder", "guest"])
async def test_other_library_keeps_private_controls_and_audio_during_failure(tmp_path, monkeypatch, fault):
    """Real HTTP and Unix sockets with two simulated games in separate libraries."""
    from tools.launcher.audio import PCM_HEADER, SILENCE

    failed = asyncio.Event()
    monkeypatch.setattr(vm_service, "CHECK_SECONDS", 0.03)
    packets = [PCM_HEADER + bytes([i]) * (len(SILENCE) - len(PCM_HEADER)) for i in (1, 2)]

    class Game(Machine):
        def __init__(self, seat):
            super().__init__()
            self.seat = seat
            self.controls = []

        def running(self):
            return self.seat or fault != "guest" or not failed.is_set()

        async def stream(self, ws, **_settings):
            await ws.send_bytes(packets[self.seat])
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    if not self.seat and fault == "encoder" and failed.is_set():
                        raise gamecast.EncoderUnavailable("test only")
                    self.controls.append(msg.json())
                    await ws.send_bytes(packets[self.seat])

    left, right = Game(0), Game(1)
    async with service(left) as (one, first), service(right) as (two, second):
        assert one.directory != two.directory
        for vm in (one, two):
            await vm.claim(TICKET, 60)
        a, b = first.session["sid"], second.session["sid"]
        assert a != b
        (tmp_path / "a").mkdir()
        (tmp_path / "b").mkdir()
        client, _ = app(tmp_path / "a", one)
        peer, _ = app(tmp_path / "b", two)
        async with (
            client,
            peer,
            client.ws_connect("/stream/" + a, headers=ORIGIN) as ws,
            peer.ws_connect("/stream/" + b, headers=ORIGIN) as other,
            asyncio.timeout(3),
        ):
            for sock, packet in zip((ws, other), packets, strict=True):
                await sock.send_str("private")
                assert await sock.receive_bytes() == packet
            await ws.send_json(["key", "KeyA", True])
            assert await ws.receive_bytes() == packets[0]
            failed.set()
            if fault == "disconnect":
                await ws.close()
            elif fault == "encoder":
                await ws.send_json(["key", "KeyA", False])
            await wait_until(lambda: first.phase == ("ready" if fault == "guest" else "paused"))
            assert not first.session if fault == "guest" else first.session["sid"] == a
            assert second.phase == "playing" and second.session["sid"] == b
            await other.send_json(["key", "KeyW", True])
            assert await other.receive_bytes() == packets[1]
            assert left.controls == [["key", "KeyA", True]]
            assert right.controls == [["key", "KeyW", True]]
            right.video.close.assert_not_awaited()
            left.video.close.assert_awaited()
