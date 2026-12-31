"""Discovery can offer host-approved titles. Only a subsequent Play may start a program."""

import asyncio
import json
import os
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp.test_utils import TestClient, TestServer

from tools.launcher import manifests, server
from tools.launcher.library import Library, read, write


@pytest.fixture
def shelf(tmp_path):
    steam = tmp_path / "steamapps"
    steam.mkdir()
    prism = tmp_path / "instances"
    (prism / "private folder").mkdir(parents=True)
    (prism / "private folder/instance.cfg").write_text("name=Little Isles\r\nPreLaunchCommand=private\n")
    (steam / "appmanifest_42.acf").write_text('"appid" "42"\n"name" "Starlight"\n"Exec" "private"')
    library = Library(tmp_path / "library.json", tmp_path / "shelf.json")
    write(
        library.config,
        {
            "apps": [
                {"id": "steam", "name": "Steam", "command": ["/bin/true", "private"], "kind": "launcher"},
                {"id": "prism", "name": "Prism", "command": ["/bin/true"], "kind": "launcher"},
            ],
            "discovery": {"steamapps": str(steam), "instances": str(prism)},
        },
    )
    return library


def test_preview_is_explicit_private_and_does_not_start_anything(shelf, tmp_path, monkeypatch):
    with monkeypatch.context() as strict:
        strict.setattr(manifests, "_directory", Mock(side_effect=AssertionError("unexpected scan")))
        assert shelf.describe()["discovery"]
        assert shelf.describe()["discoverySources"] == ["steam", "prism"]
        assert set(shelf.load()[1]) == {"steam", "prism"}
    result = shelf.preview()
    assert not shelf.state.exists()
    prism = manifests.prism_id("private folder")
    assert result == {
        "games": [{"id": "steam-42", "name": "Starlight"}, {"id": prism, "name": "Little Isles"}],
        "missing": [],
    }
    shelf.edit({"import": {g["id"]: g["name"] for g in result["games"]}})
    assert not shelf.preview()["games"]
    assert not shelf.describe()["recent"]
    for data in (result, read(shelf.state), shelf.describe()):
        public = json.dumps(data)
        for text in ("private", "/bin/", "command", str(tmp_path), "Exec", "instance.cfg"):
            assert text not in public
    apps = shelf.load()[1]
    assert apps["steam-42"].command == ("/bin/true", "private", "-applaunch", "42")
    assert apps[prism].command == ("/bin/true", "-l", "private folder")
    shelf.edit({"remove": prism})
    assert (tmp_path / "instances/private folder/instance.cfg").exists()
    assert shelf.preview()["games"] == [{"id": prism, "name": "Little Isles"}]


def test_stale_or_invented_import_cannot_change_any_entry(shelf, tmp_path):
    initial = {g["id"]: g["name"] for g in shelf.preview()["games"]}
    for choice in ({}, {"unknown": "Game"}, {"steam-42": "Different"}, {"steam-42": ["custom"]}):
        with pytest.raises(ValueError):
            shelf.edit({"import": choice})
    (tmp_path / "steamapps/appmanifest_42.acf").write_text('"name" "Changed"')
    with pytest.raises(ValueError, match="selection changed"):
        shelf.edit({"import": initial})
    assert not shelf.state.exists()
    assert not shelf.describe()["favorites"]
    settings = read(shelf.config)
    del settings["discovery"]
    write(shelf.config, settings)
    assert not shelf.describe()["discovery"]
    assert shelf.describe()["discoverySources"] == []
    with pytest.raises(ValueError):
        shelf.preview()
    with pytest.raises(ValueError):
        shelf.edit({"import": initial})


def test_review_keeps_names_and_favorites_across_missing_and_renamed_manifests(shelf, tmp_path):
    shelf.edit({"import": {"steam-42": "Starlight"}})
    shelf.edit({"favorite": "steam-42", "enabled": True})
    manifest = tmp_path / "steamapps/appmanifest_42.acf"
    manifest.unlink()
    assert not shelf.describe()["favorites"]
    manifest.write_text('"name" "Changed"')
    restored = Library(shelf.config, shelf.state)
    assert restored.describe()["favorites"] == ["steam-42"]
    assert restored.load()[1]["steam-42"].name == "Starlight"
    assert not any(g["id"] == "steam-42" for g in restored.preview()["games"])


def test_manual_shortcut_replaces_an_absent_import_without_losing_a_favorite(shelf, tmp_path):
    shelf.edit({"import": {"steam-42": "Starlight"}})
    shelf.edit({"favorite": "steam-42", "enabled": True})
    manifest = tmp_path / "steamapps/appmanifest_42.acf"
    manifest.unlink()
    shelf.edit({"shortcut": "42", "name": "My shortcut"})
    manifest.write_text('"name" "Starlight"')
    assert shelf.describe()["favorites"] == ["steam-42"]
    assert shelf.load()[1]["steam-42"].name == "My shortcut"
    shelf.edit({"remove": "steam-42"})
    assert "steam-42" not in shelf.load()[1]


def test_missing_review_folders_report_only_the_launcher(shelf, tmp_path):
    settings = read(shelf.config)
    settings["discovery"] = {"steamapps": str(tmp_path / "private"), "instances": "relative"}
    write(shelf.config, settings)
    assert shelf.describe()["discoverySources"] == ["steam"]
    assert shelf.preview() == {"games": [], "missing": ["steam", "prism"]}


def test_hand_named_and_host_entries_win_in_new_and_legacy_catalogs(shelf):
    shelf.edit({"shortcut": "42", "name": "My own name"})
    shelf.edit({"favorite": "steam-42", "enabled": True})
    assert not any(g["id"] == "steam-42" for g in shelf.preview()["games"])
    settings = read(shelf.config)
    settings.update(settings.pop("discovery"))
    write(shelf.config, settings)
    assert shelf.load()[1]["steam-42"].name == "My own name"
    settings["apps"].append({"id": "steam-42", "name": "Host name", "command": ["/bin/true"]})
    write(shelf.config, settings)
    assert shelf.load()[1]["steam-42"].name == "Host name"
    assert shelf.describe()["favorites"] == ["steam-42"]


def test_manifest_readers_ignore_links_pipes_oversized_fields_and_options(shelf, tmp_path):
    steam = tmp_path / "steamapps"
    instances = tmp_path / "instances"
    private = tmp_path / "outside"
    private.mkdir()
    data = private / "instance.cfg"
    data.write_text('name=Should stay hidden\n"name" "Should stay hidden"')
    (instances / "linked").symlink_to(private, target_is_directory=True)
    for instance in ("-flag", ".hidden", "unnamed"):
        (instances / instance).mkdir()
        (instances / instance / "instance.cfg").write_text("name=Skip" if instance != "unnamed" else "")
    (steam / "appmanifest_43.acf").symlink_to(data)
    (steam / "appmanifest_44.acf").hardlink_to(data)
    os.mkfifo(steam / "appmanifest_45.acf")
    (steam / "appmanifest_46.acf").write_text("x" * 8192 + '"name" "Too late"')
    (steam / "appmanifest_47.acf").write_text('"appid" "99"\n"name" "Mismatched"')
    (steam / "appmanifest_48.acf").write_text('"name" "Proton 2.0"')
    (steam / "appmanifest_49.acf").write_text('"name" "Wrong\x00title"')
    (steam / "appmanifest_50.acf").mkdir()
    assert [item["name"] for item in shelf.preview()["games"]] == ["Starlight", "Little Isles"]


async def test_only_authorized_owner_can_preview_and_cannot_supply_a_directory(shelf, tmp_path):
    sessions = Mock(lock=asyncio.Lock(), start=AsyncMock(), current=Mock(return_value=None))
    app = server.application(7928, "test-key", library=shelf, sessions=sessions)
    origin = {"Host": "localhost:7928", "Origin": "http://localhost:7928"}
    auth = {**origin, "Authorization": "Bearer test-key"}
    async with TestClient(TestServer(app)) as client:
        assert (await client.post("/api/discover", headers=origin, json={})).status == 401
        spoof = {**auth, "Origin": "https://other.test"}
        assert (await client.post("/api/discover", headers=spoof, json={})).status == 403
        for supplied in ({"steamapps": str(tmp_path)}, {"command": ["/bin/true"]}):
            assert (await client.post("/api/discover", headers=auth, json=supplied)).status == 400
        preview = await (await client.post("/api/discover", headers=auth, json={})).json()
        assert len(preview["games"]) == 2
        chosen = {"import": {"steam-42": "Starlight"}}
        assert (await client.post("/api/shelf", headers=origin, json=chosen)).status == 401
        response = await client.post("/api/shelf", headers=auth, json=chosen)
        assert response.status == 200
        assert not (await response.json())["session"]
        sessions.start.assert_not_awaited()
