"""A prepared guest has no game, input history or live room credentials."""

import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from serve import runtimes, virtax
from serve.storage import InUse

RECIPE = "1" * 64
IMAGE = "sha256:" + "2" * 64


class Worker:
    def __init__(self):
        self.data = b"bootstrap"
        self.imports = []
        self.fail = False

    async def write_archive(self, point, path, *, maximum, reserve):
        assert point == "empty" and len(self.data) <= maximum and reserve > 0
        with path.open("xb") as out:
            out.write(self.data)
        if self.fail:
            raise OSError("disk full")
        return hashlib.sha256(self.data).hexdigest()

    async def load_archive(self, path):
        self.imports.append(path.read_bytes())
        return "imported"


@pytest.fixture
def worker(tmp_path, monkeypatch):
    monkeypatch.setattr(runtimes, "ROOT", tmp_path / "runtimes")
    return Worker()


async def test_runtime_reuse_is_opt_in_and_bound_to_the_recipe(worker):
    assert runtimes.listing() == []
    assert await runtimes.load(worker, "web", lambda: pytest.fail("No cache")) is None
    assert not runtimes.ROOT.exists()
    size = await runtimes.save(worker, "web", "empty", RECIPE, IMAGE)
    assert runtimes.listing() == [{"runtime": "web", "bytes": size, "image": IMAGE}]
    assert await runtimes.load(worker, "web", lambda: "changed") is None
    assert await runtimes.load(worker, "godot4-web", lambda: RECIPE) is None
    assert worker.imports == []
    assert await runtimes.load(worker, "web", lambda: RECIPE) == "imported"
    assert worker.imports == [b"bootstrap"]
    assert runtimes.remove("web")
    assert not runtimes.remove("web")
    assert runtimes.listing() == []
    assert await runtimes.load(worker, "web", lambda: RECIPE) is None
    with pytest.raises(ValueError, match="Unknown"):
        runtimes.remove("../library")


async def test_replacement_is_atomic_and_uses_the_same_native_profile(worker):
    await runtimes.save(worker, "godot4", "empty", RECIPE, IMAGE)
    worker.fail = True
    worker.data = b"new version"
    with pytest.raises(OSError, match="disk full"):
        await runtimes.save(worker, "native", "empty", RECIPE, IMAGE)
    assert await runtimes.load(worker, "native", lambda: RECIPE) == "imported"
    assert worker.imports == [b"bootstrap"]
    worker.fail = False
    await runtimes.save(worker, "native", "empty", RECIPE, IMAGE)
    assert await runtimes.load(worker, "godot4", lambda: RECIPE) == "imported"
    assert worker.imports[-1] == worker.data
    assert len(list((runtimes.ROOT / "native").iterdir())) == 1
    with runtimes.access("native"), pytest.raises(InUse):
        runtimes.remove("godot4")
    with runtimes.access("native", write=True):
        assert await runtimes.load(worker, "native", lambda: RECIPE) is None


@pytest.mark.parametrize("problem", ["checksum", "symlink", "mode", "linked", "empty"])
async def test_damaged_or_unowned_archives_are_never_imported(worker, tmp_path, problem):
    await runtimes.save(worker, "web", "empty", RECIPE, IMAGE)
    (path,) = (runtimes.ROOT / "web").glob("*.vxpt")
    other = tmp_path / "other"
    if problem == "symlink":
        path.rename(other)
        path.symlink_to(other)
    elif problem == "mode":
        path.chmod(0o644)
    elif problem == "linked":
        other.hardlink_to(path)
    else:
        path.write_bytes(b"" if problem == "empty" else b"corrupted")
    assert await runtimes.load(worker, "web", lambda: RECIPE) is None
    assert worker.imports == []


def test_runtime_fingerprint_covers_installation_and_worker(tmp_path):
    node = {"arch": "aarch64", "kernel": "test"}
    stage, web = tmp_path / "stage", tmp_path / "web"
    for path in [stage, web, *(tmp_path / name for name in runtimes.WORKER_FILES)]:
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"version 1")

    def fingerprint(runtime="web"):
        return runtimes.fingerprint(tmp_path, node, stage, web, virtax.boot_spec(runtime))

    initial = fingerprint()
    assert fingerprint("godot4-web") != initial
    node["kernel"] = "different"
    assert fingerprint() != initial
    node["kernel"] = "test"
    for path in (stage, web, tmp_path / "bin/virtax-virgl"):
        path.write_bytes(b"version 2")
        assert fingerprint() != initial
        path.write_bytes(b"version 1")
    assert fingerprint() == initial


async def test_prepare_never_sends_a_game_or_reuses_a_session(worker, tmp_path, monkeypatch):
    machine = virtax.Virtax(tmp_path)
    machine.reserve = lambda _: "guest"
    machine.runtime_identity = lambda *_: RECIPE
    machine.boot = AsyncMock()
    machine.script = AsyncMock()
    machine.record = AsyncMock(return_value={"image": {"digest": IMAGE}})
    machine.capture = AsyncMock(return_value=("empty", {}))
    machine.remove = AsyncMock()
    machine.write_archive = worker.write_archive
    machine.send = AsyncMock(side_effect=AssertionError("Uploaded a game"))
    monkeypatch.setattr(virtax, "verify_windows", lambda **_: tmp_path / "windows.tar")
    await machine.prepare_runtime("pygame")
    machine.boot.assert_awaited_once_with("guest", "pygame", tmp_path / "windows.tar", ())
    script = machine.script.await_args.args[1]
    assert "apt-get" in script and "game.tar" not in script and "touch start" not in script
    assert script.endswith(virtax.EMPTY_GAME)
    machine.remove.assert_awaited_once_with("guest")
    machine.machines.add("studio")
    with pytest.raises(ValueError, match="fresh session"):
        await machine.prepare_runtime("web")


@pytest.mark.parametrize("prepared", [True, False])
async def test_game_upload_is_after_a_clean_clone_or_a_fresh_boot(worker, tmp_path, monkeypatch, prepared):
    if prepared:
        await runtimes.save(worker, "web", "empty", RECIPE, IMAGE)
    (tmp_path / "game").write_text("a new build")
    bundle = SimpleNamespace(root=tmp_path, files=["game"], window="web", replay=False)
    machine = virtax.Virtax(tmp_path, bundle=bundle)
    machine.reserve = lambda _: "guest"
    machine.runtime_identity = lambda *_: RECIPE
    machine.load_archive = worker.load_archive
    calls = Mock()
    for name in ("boot", "clone", "script", "discard", "send"):
        setattr(machine, name, AsyncMock())
        calls.attach_mock(getattr(machine, name), name)
    game = SimpleNamespace(state={"renderer": "virgl (test)"})
    monkeypatch.setattr(virtax, "Game", lambda *_: SimpleNamespace(initialize=AsyncMock(return_value=game)))
    monkeypatch.setattr(virtax, "verify_windows", lambda **_: tmp_path / "web.tar")
    assert await machine.start() is game
    order = [call[0] for call in calls.mock_calls]
    if prepared:
        assert order == ["clone", "discard", "script", "send", "script"]
        machine.script.assert_any_await("guest", virtax.EMPTY_GAME)
        machine.script.assert_awaited_with("guest", virtax.START_GAME)
    else:
        assert order == ["boot", "send", "script"]
        assert machine.script.await_args.args[1] == virtax.INSTALL
    assert machine.send.await_args.args[-1] == "/opt/quay/game.tar"


async def test_only_optional_worker_import_rejections_fall_back(worker):
    await runtimes.save(worker, "web", "empty", RECIPE, IMAGE)
    worker.load_archive = AsyncMock(side_effect=runtimes.ArchiveRejected("incompatible"))
    assert await runtimes.load(worker, "web", lambda: RECIPE) is None
    worker.load_archive.assert_awaited_once()
    worker.load_archive.side_effect = RuntimeError("worker offline")
    with pytest.raises(RuntimeError, match="worker offline"):
        await runtimes.load(worker, "web", lambda: RECIPE)
