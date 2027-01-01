"""Vector Range players boot clean disks. A guest can only name known variants."""

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from tools import venus
from tools.launcher import community, range_shared, windows_vm
from tools.launcher.range_cache import FILES
from tools.launcher.range_shared import RangeStore, report
from tools.launcher.windows_vm import WindowsMachine

NEBULA, EMBER, BOTH = 1, 2, 3


@pytest.fixture
def store(monkeypatch, tmp_path):
    (tmp_path / "runtime").write_bytes(b"packed game")
    monkeypatch.setattr(range_shared, "runtime_path", lambda: tmp_path / "runtime")
    monkeypatch.setattr(community, "graphics_cards", lambda: [["GPU-1", "bios", "firmware"]])
    store = RangeStore(tmp_path / "community")
    store.check_resources = Mock()
    store.system = {"driver": "1", "vulkan": ["uuid"]}
    store.identity = lambda: store.system
    store.validate = Mock()

    async def produce(effects, expected):
        def copy(path):
            for name in FILES:
                (path / name).write_bytes(b"clean")

        return store.save(copy, "builder", "a" * 64, effects, expected, {})

    store.produce = produce
    store.rehearse = AsyncMock()
    monkeypatch.setattr(range_shared, "STORE", store)
    return store


async def test_the_ordinary_disk_serves_players_before_the_first_discovery(store):
    assert await store.build() is None
    store.submit(NEBULA)
    assert (await store.build())["effects"] == ["nebula"]
    with store.pinned() as point:
        assert point.effects == NEBULA


async def test_a_new_vulkan_identity_never_reuses_the_disk(store):
    store.submit(BOTH)
    await store.build()
    store.system = {**store.system, "vulkan": ["other"]}
    with store.pinned() as point:
        assert point is None


def guest(machine, text):
    machine.worker = Mock()
    machine.worker.script.return_value = text
    machine.worker.record.return_value = {"phase": "paused"}
    machine.vm, machine.offered = "range-1", True
    return machine


def test_a_player_contributes_each_known_variant_once(store):
    machine = guest(WindowsMachine(shared="contribute"), "1\n2\n")
    machine.pause()
    assert store.pending()[0] == BOTH and machine.worker.script.call_count == 1
    # A paused guest cannot answer, so End does not wait for it.
    machine.discard()
    assert machine.worker.script.call_count == 1


def test_releasing_a_running_game_still_contributes(store):
    machine = guest(WindowsMachine(shared="contribute"), "1\n")
    machine.close()
    assert store.pending()[0] == NEBULA


@pytest.mark.parametrize("text", ["3\n", "1 2\n", "1\n" * 3, "../../etc\n", "1\n\0", "-1\n", "1"])
def test_a_hostile_report_is_dropped_and_the_game_still_pauses(store, text):
    guest(WindowsMachine(shared="contribute"), text).pause()
    assert not (store.root / "hints").exists()


@pytest.mark.parametrize("shared", ["off", "use"])
def test_players_who_have_not_opted_in_are_never_asked(store, shared):
    machine = guest(WindowsMachine(shared=shared), "1\n")
    machine.pause()
    machine.worker.script.assert_not_called()


def test_the_unplayed_copy_is_never_asked(store):
    machine = guest(WindowsMachine(shared="contribute"), "1\n")
    machine.offered = False
    machine.pause()
    machine.worker.script.assert_not_called()


def test_imported_games_cannot_use_shared_shaders():
    with pytest.raises(ValueError, match="shared shader"):
        WindowsMachine(program=object(), shared="use")


def test_the_host_alone_chooses_the_prepared_variants():
    assert WindowsMachine().weather_script() == ""
    assert WindowsMachine(shared="use").weather_script() == "echo 0 > /opt/venus/effects\n"
    point = SimpleNamespace(effects=EMBER)
    assert WindowsMachine(point=point).weather_script() == "echo 2 > /opt/venus/effects\n"
    assert WindowsMachine(point=point, review=EMBER).weather_script() == "echo 2 2 > /opt/venus/effects\n"


class Disks:
    """Stands in for the disk template, whose shared folder can fail to start."""

    def __init__(self, vx, runtime):
        self.vx, self.vmm = SimpleNamespace(VM="builder"), "vmm"
        self.path = self.ordinary = Path("ordinary")
        self.private_boot, self.opened = True, []

    def valid(self):
        return self.path == self.ordinary

    @contextmanager
    def worker(self):
        self.opened.append(str(self.path))
        if self.path.name == "broken":
            raise RuntimeError("disk")
        yield Mock()


@pytest.fixture
def lab(monkeypatch, tmp_path, store):
    monkeypatch.setattr(venus, "LAB", tmp_path)
    monkeypatch.setattr(venus, "arguments", lambda args: SimpleNamespace())
    (tmp_path / "runtime.tar.zst").touch()
    monkeypatch.setattr(windows_vm, "gpu_tools", lambda name: None)
    monkeypatch.setattr(windows_vm, "Template", Disks)
    return store


@pytest.mark.parametrize("stage", ["open", "create", "check"])
async def test_a_bad_generation_falls_back_within_the_same_launch(lab, monkeypatch, stage):
    point = SimpleNamespace(
        folder=Path("broken" if stage == "open" else "shared"), effects=BOTH, invalidate=Mock()
    )

    @contextmanager
    def pinned():
        yield point

    lab.pinned = pinned
    machine = WindowsMachine(shared="use")
    starts = []

    def start():
        starts.append(machine.weather_script())
        if stage == "create" and machine.point:
            raise RuntimeError("no VM")
        machine.vm = f"range-{len(starts)}"

    def check():
        if machine.point:
            raise RuntimeError("no shader hits")
        return False

    monkeypatch.setattr(machine, "start_copy", start)
    monkeypatch.setattr(machine, "check_copy", check)
    monkeypatch.setattr(machine, "connect_video", Mock())
    machine.video = Mock(
        direct=None, key=None, prepare=AsyncMock(), capture_opening=AsyncMock(), close=AsyncMock()
    )
    try:
        machine.open()
        machine.prepare()
        machine.create()
        await machine.prime()
    finally:
        machine.close()
    point.invalidate.assert_called_once_with()
    assert machine.point is None and machine.offered
    assert starts[-1] == "echo 0 > /opt/venus/effects\n"
    assert machine.template.opened[-1] == "ordinary"


def test_test_pictures_come_from_a_complete_report():
    text = "Picture 0 00000000000000aa\nFound effect 1 create 5 draw 9\nPicture 1 00000000000000bb\n"
    text += "Picture 0 00000000000000aa\nHits 2\nRandom " + "c" * 64 + "\n"
    assert report(text, RangeStore.variants) == (
        "0" * 14 + "aa",
        {"nebula": "0" * 14 + "bb"},
        NEBULA,
        2,
        "c" * 64,
    )
    with pytest.raises(RuntimeError, match="test pictures"):
        report("Hits 1\n", RangeStore.variants)


@pytest.mark.parametrize("fault", ["picture", "compiled", "random", "boot", None])
def test_test_copies_must_keep_every_variant(store, monkeypatch, fault):
    point = SimpleNamespace(
        effects=BOTH, opening=community.digest("aa"), pictures={"nebula": "b", "ember": "c"}
    )
    store.open = Mock(return_value=point)
    machines = [
        Mock(point=point, boot_id="one"),
        Mock(point=point, boot_id="one" if fault == "boot" else "two"),
    ]
    monkeypatch.setattr(range_shared, "WindowsMachine", Mock(side_effect=machines))
    pictures = {**point.pictures, **({"ember": "x"} if fault == "picture" else {})}
    draws = iter("ss" if fault == "random" else "st")
    store.review = lambda *_: ("aa", pictures, EMBER if fault == "compiled" else 0, 3, next(draws))
    if fault:
        with pytest.raises(RuntimeError):
            store.check(None, "key")
    else:
        store.check(None, "key")
        assert all(m.close.called for m in machines)
