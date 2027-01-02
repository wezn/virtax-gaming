"""Large titles come only from host entries, and their saves only from their own VM."""

import contextlib
import json
import os
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tools import venus
from tools.launcher import range_cache, server, standby, titles, windows_vm
from tools.launcher.library import Library, title_apps, write
from tools.launcher.titles import Images, Saves, Title


@pytest.fixture
def entry(tmp_path):
    paths = {}
    for part in titles.KINDS["overwatch"].parts:
        paths[part] = str(tmp_path / "host" / part)
        (tmp_path / "host" / part).mkdir(parents=True)
        (tmp_path / "host" / part / "data.bin").write_bytes(part.encode())
    exe = tmp_path / "host/game/_retail_/Overwatch.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"MZ")
    (tmp_path / "host/rootfs/lib").symlink_to("usr/lib")
    return {"id": "overwatch", "type": "overwatch", "name": "Overwatch", "paths": paths}


@pytest.fixture
def minecraft(tmp_path):
    paths = {part: tmp_path / "mc" / part for part in titles.KINDS["minecraft"].parts}
    for path in paths.values():
        path.mkdir(parents=True)
    game = paths["launcher"] / "instances/26.4/minecraft"
    for name in ("saves", "mods", "logs"):
        (game / name).mkdir(parents=True)
        (game / name / "file").write_text(name)
    (paths["launcher"] / "accounts.json").write_text("host sign-in")
    (paths["launcher"] / "prismlauncher.cfg").write_text("host settings")
    (paths["launcher"] / "assets").mkdir()
    return {
        "id": "minecraft",
        "type": "minecraft",
        "name": "Minecraft",
        "instance": "26.4",
        "paths": {k: str(v) for k, v in paths.items()},
    }


def test_title_is_a_vm_game_and_its_paths_stay_private(tmp_path, entry):
    catalog = Library(tmp_path / "cfg", tmp_path / "state")
    write(catalog.config, {"apps": [], "virtax_titles": [entry]})
    (only,) = catalog.describe()["apps"]
    assert only["id"] == "vm-overwatch" and only["vmOnly"] and "needsFiles" not in only
    assert str(tmp_path) not in json.dumps(only)
    (machine,) = server.configured_games(*catalog.load()[:2], config=catalog.config)
    assert machine.unit == "virtax-vm-overwatch" and machine.spec.height == 1080
    (tmp_path / "host/game/_retail_/Overwatch.exe").unlink()
    assert catalog.describe()["apps"][0]["needsFiles"]


def test_only_the_owner_can_open_a_title(tmp_path, entry, monkeypatch):
    config = tmp_path / "library.json"
    write(config, {"virtax_titles": [entry]})
    monkeypatch.setattr(standby.identity, "unit", lambda *_: "their-unit")
    with pytest.raises(ValueError, match="owner"):
        standby.Standby("their-unit", game="vm-overwatch", config=config, player="p" * 32)


@pytest.mark.parametrize(
    "change",
    [
        {"id": "../x"},
        {"type": "other"},
        {"type": ["overwatch"]},
        {"paths": {}},
        {"instance": "26.4"},
        {"internet_via": "slirp"},
        {"internet_via": True},
        {"cover": "../private.png"},
        {"hint": "two\nlines"},
    ],
)
def test_reject_unintended_entries(entry, change):
    with pytest.raises(ValueError):
        title_apps({"virtax_titles": [entry | change]})


@pytest.mark.parametrize("instance", ["", "..", "../other", "a/b", ".hidden"])
def test_instance_is_one_folder_name(minecraft, instance):
    with pytest.raises(ValueError):
        Title.parse(minecraft | {"instance": instance})


def test_minecraft_image_never_reads_host_accounts_worlds_or_settings(minecraft, monkeypatch):
    monkeypatch.setattr(Title, "libraries", staticmethod(lambda _: []))
    names = [row[0] for row in Title.parse(minecraft).scan()]
    assert "launcher/instances/26.4/minecraft/mods/file" in names
    assert not [n for n in names if any(x in n for x in ("accounts", "saves", "logs", "prismlauncher.cfg"))]


def test_changed_files_change_the_listing(tmp_path, entry):
    title = Title.parse(entry)
    before = title.scan()
    assert ["rootfs/lib", "l", "usr/lib"] in before and title.scan() == before
    (tmp_path / "host/game/data.bin").write_bytes(b"an update")
    assert title.scan() != before
    os.mkfifo(tmp_path / "host/game/pipe")
    with pytest.raises(ValueError, match="files, folders and links"):
        title.scan()


@pytest.mark.skipif(not titles.available(), reason="needs e2fsprogs and bubblewrap")
def test_image_holds_each_part_and_is_reused_until_a_change(tmp_path, entry, monkeypatch):
    probe = [titles.BWRAP, "--unshare-user", "--ro-bind", "/", "/", "/usr/bin/true"]
    if subprocess.run(probe, capture_output=True).returncode:
        pytest.skip("no unprivileged user namespaces")
    monkeypatch.setattr("tools.launcher.game_volume.RESERVE", 0)
    kind = titles.KINDS["overwatch"]
    monkeypatch.setitem(titles.KINDS, "overwatch", SimpleNamespace(**{**vars(kind), "writable": 1 << 20}))
    images, title = Images(tmp_path / "titles"), Title.parse(entry)
    with contextlib.closing(images.prepare(title)) as volume:
        first = volume.image
        assert first.stat().st_mode & 0o777 == 0o400
        shown = subprocess.run(
            ["/usr/sbin/debugfs", "-R", "cat /wine/data.bin", first], capture_output=True, text=True
        )
        assert shown.stdout == "wine"
    with contextlib.closing(images.prepare(title)) as volume:
        assert volume.image == first
    (tmp_path / "host/game/data.bin").write_bytes(b"an update")
    with contextlib.closing(images.prepare(title)) as volume:
        assert volume.image != first and not first.exists()


def test_saves_keep_the_previous_archive_and_refuse_anything_else(tmp_path):
    saves = Saves("minecraft", tmp_path)
    assert saves.current() is None
    saves.replace(b"\x1f\x8bone")
    saves.replace(b"\x1f\x8btwo")
    assert saves.current().read_bytes().endswith(b"two")
    assert (tmp_path / "minecraft/previous.tar.gz").read_bytes().endswith(b"one")
    assert saves.current().stat().st_mode & 0o777 == 0o600
    with pytest.raises(ValueError):
        saves.replace(b"an error message")
    assert saves.current().read_bytes().endswith(b"two")
    saves.current().unlink()
    saves.folder.joinpath("saves.tar.gz").symlink_to("/etc/passwd")
    with pytest.raises(PermissionError):
        saves.current()


def title_machine(entry):
    machine = windows_vm.WindowsMachine(program=Title.parse(entry))
    machine.worker, machine.vm, machine.disk = Mock(), "portable-1", "venus"
    machine.title = Mock()
    return machine


def test_saves_are_collected_once_and_only_after_someone_played(entry):
    machine = title_machine(entry)
    worker, title = machine.worker, machine.title
    worker.record.return_value = {"phase": "paused"}
    machine.discard()
    title.collect.assert_not_called()
    machine.vm = "portable-2"
    machine.resume()
    machine.pause()
    machine.discard()
    title.collect.assert_called_once_with(worker, "portable-2")
    # A paused guest cannot pack its files, and its disk must still exist.
    calls = [call.args[0] for call in worker.api.call_args_list]
    assert calls[-4:] == [f"machines/portable-2/{x}" for x in ("resume", "force-stop")] + [
        "machines/portable-2",
        "disks/portable-2",
    ]


def test_a_failed_save_still_ends_the_session(entry):
    machine = title_machine(entry)
    machine.resume()
    machine.title.collect.side_effect = RuntimeError("guest is gone")
    machine.discard()
    assert machine.vm is None


@pytest.mark.parametrize("online", [False, True])
def test_only_a_named_helper_gives_a_title_internet(tmp_path, entry, monkeypatch, online):
    helper = tmp_path / "slirp"
    helper.mkdir()
    for name in range_cache.SLIRP:
        (helper / name).touch()
    title = Title.parse(entry | ({"internet_via": str(helper)} if online else {}))
    (tmp_path / "bin").mkdir()
    worker = Mock()
    worker.cleanup.return_value = []
    vx = Mock(Worker=Mock(return_value=worker), VM="venus")
    template = object.__new__(range_cache.Template)
    template.vx, template.private_boot, template.host = vx, True, None
    template.path, template.vmm = tmp_path, tmp_path / "vmm"
    monkeypatch.setattr(range_cache, "private_boot", Mock())
    monkeypatch.setattr(range_cache, "available_mib", lambda: 64 << 10)
    monkeypatch.setattr(range_cache.os, "uname", lambda: SimpleNamespace(machine="aarch64"))
    with template.worker(memory=16384, hostmem=8192, internet=title.internet):
        home = vx.Worker.call_args.args[1]
        assert (home / "slirp").exists() is online
    kind, network = worker.api.call_args.args
    assert kind == "networks" and network["internet"] is online
    assert vx.private_profile.call_args.args[-1] == 8192


def test_stage_publishes_last_and_sends_saves_unopened(tmp_path, entry, monkeypatch):
    monkeypatch.setattr(titles, "SAVES", tmp_path / "saves")
    roots = Mock()
    monkeypatch.setattr(venus, "install_roots", roots)
    Saves("overwatch").replace(b"\x1f\x8bsaved")
    worker = Mock()
    Title.parse(entry).stage(worker, "vm")
    roots.assert_not_called()
    sent = [call.args[2] for call in worker.write.call_args_list]
    assert sent == ["/opt/venus/" + n for n in ("title-app", "openbox.xml", "xwd", "saves.tar.gz")]
    assert worker.method_calls[-1].args[3] == "overwatch"
