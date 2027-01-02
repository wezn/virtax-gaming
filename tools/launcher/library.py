"""Host-defined programs and per-owner library entries for the private game launcher."""

import json
import os
import re
from dataclasses import dataclass, replace
from functools import cache
from pathlib import Path

from tools.launcher import manifests
from tools.launcher.portable import Portable
from tools.launcher.titles import Title

ROOT = Path(__file__).resolve().parents[2]
CONFIG = Path.home() / ".config/virtax-gaming"
DATA = Path.home() / ".local/share/virtax-gaming"
STATE = Path.home() / ".local/state/virtax-gaming/launcher"
RUNTIME = Path(f"/run/user/{os.getuid()}")
PLAY = RUNTIME / "virtax-play"
UNIT = "virtax-play.service"
ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
STEAM_ID = re.compile("[1-9][0-9]{0,9}")
ART = re.compile(r"[\w-]+\.(jpg|webp|png|svg)")
DISCOVERY = (("steam", "steamapps"), ("prism", "instances"))


def read(path, default=None):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default


def write(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data))
    tmp.chmod(0o600)
    os.replace(tmp, path)


def executable(path):
    return os.path.isfile(path) and os.access(path, os.X_OK)


def name(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 80 or not value.isprintable():
        raise ValueError("Enter a name of up to 80 characters.")
    return value.strip()


@dataclass(frozen=True)
class App:
    id: str
    name: str
    command: tuple[str, ...]
    profile: str
    kind: str = "game"
    via: str = "Local"
    icon: str = ""
    cover: str = ""
    hero: str = ""
    hint: str = ""
    shortcut: bool = False
    action: tuple[str, ...] = ()
    action_name: str = ""
    auto_action: bool = False
    on_stop: str = ""
    portable: Portable | Title | None = None

    @property
    def uses_prism(self):
        return self.id in {"prism", "minecraft"} or bool(re.fullmatch("mc-[0-9a-f]{16}", self.id))

    @classmethod
    def parse(cls, item):
        if "portable" in item:
            raise ValueError("Register portable games under virtax_windows")
        app = cls(**{"profile": item["id"], **item})
        for key in (app.id, app.profile):
            if not ID.fullmatch(key):
                raise ValueError("Invalid program or profile ID")
        if app.kind not in {"game", "launcher"}:
            raise ValueError("Expected game or launcher")
        for file in (app.cover, app.icon, app.hero):
            if file and not ART.fullmatch(file):
                raise ValueError("Artwork must be a local filename")
        if app.on_stop and not re.fullmatch(r"/[a-zA-Z0-9_./-]+", app.on_stop):
            raise ValueError("Use an absolute path for the stop hook")
        for cmd in (app.command, app.action):
            if not isinstance(cmd, (tuple, list)) or not all(isinstance(arg, str) for arg in cmd):
                raise ValueError("Commands must be argument lists")
            if cmd and not Path(cmd[0]).is_absolute():
                raise ValueError("Use an absolute executable path")
        if (
            not app.command
            or bool(app.action) != bool(app.action_name)
            or (app.auto_action and not app.action)
        ):
            raise ValueError("Missing command or action")
        return replace(app, name=name(app.name), command=tuple(app.command), action=tuple(app.action))

    def public(self, available=executable):
        # Never pass host paths, arguments or environment variables to the browser.
        entry = {
            k: getattr(self, k)
            for k in (
                "id",
                "name",
                "kind",
                "via",
                "icon",
                "cover",
                "hero",
                "hint",
                "shortcut",
                "action_name",
            )
        }
        if not self.command:
            entry["vmOnly"] = True
        elif not available(self.command[0]):
            entry["needsInstall"] = True
        if self.portable:
            entry["portable"] = True
            if not self.portable.installed:
                entry["needsFiles"] = True
        return entry


def windows_apps(settings):
    """Keep executable paths and file lists in the private host configuration."""
    games = {}
    for item in settings.get("virtax_windows", []):
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("id"), str)
            or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,23}", item["id"])
        ):
            raise ValueError("Expected a short Windows game ID")
        key = "win-" + item["id"]
        if key in games:
            raise ValueError("Duplicate Windows game ID")
        cover = item.get("cover", "")
        if not isinstance(cover, str) or (cover and not ART.fullmatch(cover)):
            raise ValueError("Use a local game cover filename")
        games[key] = App(
            key,
            name(item.get("name")),
            (),
            "",
            via="Windows · Virtax VM",
            cover=cover,
            hint="Click in menus. Lock the mouse to aim. Press Esc to release it.",
            portable=Portable.parse(item),
        )
    return games


def title_apps(settings):
    """Games with their own prepared runtime. Paths stay in the host configuration."""
    games = {}
    for item in settings.get("virtax_titles", []):
        if not isinstance(item, dict):
            raise ValueError("Expected a title entry")
        title = Title.parse(item)
        key = "vm-" + title.id
        if key in games:
            raise ValueError("Duplicate title ID")
        art = {field: item.get(field, "") for field in ("cover", "hero")}
        if not all(isinstance(file, str) and (not file or ART.fullmatch(file)) for file in art.values()):
            raise ValueError("Use a local game cover filename")
        hint = item.get("hint", "")
        if not isinstance(hint, str) or len(hint) > 300 or (hint and not hint.isprintable()):
            raise ValueError("Use a short hint")
        games[key] = App(
            key, name(item.get("name")), (), "", via="Virtax VM", hint=hint, portable=title, **art
        )
    return games


def vm_apps(settings):
    return {**windows_apps(settings), **title_apps(settings)}


def steam_game(steam, number, title, *, shortcut=False):
    if not isinstance(number, str) or not STEAM_ID.fullmatch(number) or int(number) > 4294967295:
        raise ValueError("Enter a valid Steam App ID.")
    return App(
        f"steam-{number}",
        name(title),
        (*steam.command, "-applaunch", number),
        steam.profile,
        via=steam.name,
        icon=steam.icon,
        shortcut=shortcut,
    )


def configured_folder(path):
    return isinstance(path, str) and "\0" not in path and Path(path).is_absolute()


def installed(apps, roots, *, only=None, missing=None, legacy=False):
    """The host supplies every executable. A manifest may select only an ID or instance."""
    for key, source in DISCOVERY:
        path = roots.get(source)
        if not path:
            continue
        launcher = apps.get(key)
        if not launcher or not configured_folder(path):
            if missing is not None:
                missing.append(key)
            continue
        try:
            entries = (
                manifests.steam(path, only)
                if key == "steam"
                else manifests.prism(path, only, legacy=legacy)
            )
            for identifier, title in entries:
                try:
                    title = name(title)
                    if key == "steam":
                        yield steam_game(launcher, identifier, title)
                    elif legacy and identifier == roots.get("default_instance") and "minecraft" in apps:
                        apps["minecraft"] = replace(
                            apps["minecraft"],
                            command=(*launcher.command, "-l", identifier),
                            via=f"{launcher.name} · {title}",
                        )
                    else:
                        yield App(
                            manifests.prism_id(identifier),
                            title,
                            (*launcher.command, "-l", identifier),
                            launcher.profile,
                            via="Minecraft",
                            icon=launcher.icon,
                            cover=apps["minecraft"].cover if "minecraft" in apps else "",
                        )
                except ValueError:
                    continue
        except OSError:
            if missing is not None:
                missing.append(key)


def review_roots(settings):
    roots = settings.get("discovery")
    if isinstance(roots, dict) and any(roots.get(source) for _, source in DISCOVERY):
        return roots
    return {}


def preview(settings, apps):
    roots = review_roots(settings)
    if not roots:
        raise ValueError("The host has not enabled game discovery.")
    missing = []
    games = [
        {"id": entry.id, "name": entry.name}
        for entry in installed(apps, roots, missing=missing)
        if entry.id not in apps
    ]
    return {"games": games, "missing": missing}


class Library:
    def __init__(self, config=CONFIG / "library.json", state=STATE / "shelf.json"):
        self.config = config
        self.state = state

    def catalog(self):
        # A first visit can explain setup without creating or rewriting the host catalog.
        try:
            settings = read(self.config, {"apps": []})
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"Check library.json on the host at line {exc.lineno}, column {exc.colno}."
            ) from exc
        except (OSError, UnicodeError) as exc:
            raise ValueError("Check that library.json on the host is readable UTF-8.") from exc
        if not isinstance(settings, dict) or not isinstance(settings.get("apps"), list):
            raise ValueError("Set apps to a list in library.json on the host.")
        apps = {}
        for item in settings["apps"]:
            try:
                app = App.parse(item)
            except (KeyError, TypeError) as exc:
                raise ValueError("Check the ID, name and command of each app in library.json.") from exc
            if app.id in apps:
                raise ValueError("Duplicate program ID")
            apps[app.id] = app
        # Built-in guests need no host command or profile. An existing Range
        # installation keeps its normal desktop shortcut as well.
        if settings.get("virtax_range") is True and "range" not in apps:
            apps["range"] = App("range", "Vector Range", (), "", via="Virtax VM")
        if settings.get("virtax_slipstream") is True and "slipstream" not in apps:
            apps["slipstream"] = App("slipstream", "Slipstream", (), "", via="Virtax VM")
        for key, app in vm_apps(settings).items():
            if key in apps:
                raise ValueError("Duplicate program ID")
            apps[key] = app
        return settings, apps

    def read_shelf(self):
        return read(self.state, {"favorites": [], "recent": [], "shortcuts": {}})

    def write_shelf(self, shelf):
        write(self.state, shelf)

    def shelf(self):
        try:
            shelf = self.read_shelf()
        except (OSError, ValueError) as exc:
            raise ValueError("Check shelf.json on the host. Keep a backup before repairing it.") from exc
        if (
            not isinstance(shelf, dict)
            or not all(
                isinstance(shelf.get(field), list) and all(isinstance(key, str) for key in shelf[field])
                for field in ("favorites", "recent")
            )
            or not isinstance(shelf.get("shortcuts"), dict)
            or not isinstance(shelf.get("imports", {}), dict)
        ):
            raise ValueError("Check shelf.json on the host. Keep a backup before repairing it.")
        return shelf

    def load(self):
        settings, apps = self.catalog()
        shelf = self.shelf()
        # Explicit host entries and named shortcuts win over automatic titles.
        if "steam" in apps:
            for number, title in shelf["shortcuts"].items():
                entry = steam_game(apps["steam"], number, title, shortcut=True)
                apps.setdefault(entry.id, entry)
        for entry in installed(apps, settings, legacy=True):
            apps.setdefault(entry.id, entry)
        # New review-only directories are never enumerated at startup until a
        # game has been accepted. A missing game keeps its name and favorite.
        pinned = shelf.get("imports", {})
        if pinned:
            for entry in installed(apps, review_roots(settings), only=pinned):
                apps.setdefault(entry.id, replace(entry, name=name(pinned[entry.id]), shortcut=True))
        return settings, apps, shelf

    def preview(self):
        settings, apps, _ = self.load()
        return preview(settings, apps)

    def describe(self):
        settings, apps, shelf = self.load()
        roots = review_roots(settings)
        # Hundreds of shortcuts can share the same launcher. Refresh each path once per request.
        available = cache(executable)
        return {
            "computer": settings.get("computer", "Host"),
            "apps": [a.public(available) for a in apps.values()],
            "discovery": bool(roots),
            # Setup can identify a missing source without scanning a folder
            # or sending its path to the browser. Find games checks access.
            "discoverySources": [
                key for key, source in DISCOVERY if key in apps and configured_folder(roots.get(source))
            ],
            "favorites": [i for i in shelf["favorites"] if i in apps],
            "recent": [i for i in shelf["recent"] if i in apps],
        }

    def edit(self, change):
        settings, apps, shelf = self.load()
        match change:
            case {"shortcut": number, "name": title} if "steam" in apps:
                entry = steam_game(apps["steam"], number, title, shortcut=True)
                if entry.id in apps:
                    raise ValueError("That game is already in your library.")
                shelf["shortcuts"][number] = entry.name
                # A previously approved game may currently be uninstalled.
                shelf.get("imports", {}).pop(entry.id, None)
            case {"import": dict(chosen)} if len(change) == 1 and 1 <= len(chosen) <= 10:
                # Re-read even after a successful preview. Refuse the entire
                # batch if a title changed, disappeared or was already added.
                available = {item["id"]: item["name"] for item in preview(settings, apps)["games"]}
                if any(key not in available or available[key] != title for key, title in chosen.items()):
                    raise ValueError("The selection changed. Check for games again.")
                shelf.setdefault("imports", {}).update(chosen)
            case {"remove": str(key)} if key in apps and apps[key].shortcut:
                if key in shelf.get("imports", {}):
                    del shelf["imports"][key]
                else:
                    del shelf["shortcuts"][key.removeprefix("steam-")]
                for field in ("favorites", "recent"):
                    shelf[field] = [i for i in shelf[field] if i != key]
            case {"favorite": str(key), "enabled": bool(enabled)} if key in apps:
                shelf["favorites"] = [i for i in shelf["favorites"] if i != key]
                if enabled:
                    shelf["favorites"].append(key)
            case {"played": str(key)} if key in apps:
                shelf["recent"] = [key, *(i for i in shelf["recent"] if i != key and i in apps)][:12]
            case _:
                raise ValueError("Unknown library action.")
        self.write_shelf(shelf)
