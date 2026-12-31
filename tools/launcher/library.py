"""Host-defined programs and per-owner library entries for the private game launcher."""

import hashlib
import json
import os
import re
from dataclasses import dataclass, replace
from pathlib import Path

from tools.launcher.portable import Portable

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
    portable: Portable | None = None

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

    def public(self):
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
        if self.portable:
            entry["portable"] = True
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


def discover(apps, settings):
    """Offer installed games without interpreting desktop Exec fields or arbitrary shell commands."""
    if "steam" in apps and settings.get("steamapps"):
        for manifest in sorted(Path(settings["steamapps"]).glob("appmanifest_*.acf")):
            number = manifest.stem.removeprefix("appmanifest_")
            if not STEAM_ID.fullmatch(number):
                continue
            try:
                info = manifest.read_text(errors="replace")[:8192]
                match = re.search(r'"name"\s+"([^"\n]+)"', info)
                if match and not match[1].lower().startswith(
                    ("steam linux runtime", "proton ", "steamworks ")
                ):
                    entry = steam_game(apps["steam"], number, match[1])
                    apps.setdefault(entry.id, entry)
            except (OSError, ValueError):
                continue
    if "prism" in apps and settings.get("instances"):
        prism = apps["prism"]
        for config in sorted(Path(settings["instances"]).glob("*/instance.cfg")):
            folder = config.parent.name
            if folder.startswith("-") or not folder.isprintable():
                continue
            try:
                match = re.search(r"(?m)^name=(.+)$", config.read_text(errors="replace")[:16384])
                title = name(match[1] if match else folder)
            except (OSError, ValueError):
                continue
            if folder == settings.get("default_instance") and "minecraft" in apps:
                apps["minecraft"] = replace(
                    apps["minecraft"],
                    command=(*prism.command, "-l", folder),
                    via=f"{prism.name} · {title}",
                )
                continue
            key = "mc-" + hashlib.sha256(folder.encode()).hexdigest()[:16]
            apps.setdefault(
                key,
                App(
                    key,
                    title,
                    (*prism.command, "-l", folder),
                    prism.profile,
                    via="Minecraft",
                    icon=prism.icon,
                    cover=apps["minecraft"].cover if "minecraft" in apps else "",
                ),
            )


class Library:
    def __init__(self, config=CONFIG / "library.json", state=STATE / "shelf.json"):
        self.config = config
        self.state = state

    def load(self):
        settings = read(self.config)
        if not settings:
            raise ValueError(f"Configure the launcher in {self.config}")
        apps = {}
        for item in settings["apps"]:
            app = App.parse(item)
            if app.id in apps:
                raise ValueError("Duplicate program ID")
            apps[app.id] = app
        # Built-in guests need no host command or profile. An existing Range
        # installation keeps its normal desktop shortcut as well.
        if settings.get("virtax_range") is True and "range" not in apps:
            apps["range"] = App("range", "Vector Range", (), "", via="Virtax VM")
        if settings.get("virtax_slipstream") is True and "slipstream" not in apps:
            apps["slipstream"] = App("slipstream", "Slipstream", (), "", via="Virtax VM")
        for key, app in windows_apps(settings).items():
            if key in apps:
                raise ValueError("Duplicate program ID")
            apps[key] = app
        discover(apps, settings)
        shelf = read(self.state, {"favorites": [], "recent": [], "shortcuts": {}})
        if "steam" in apps:
            for number, title in shelf["shortcuts"].items():
                entry = steam_game(apps["steam"], number, title, shortcut=True)
                apps.setdefault(entry.id, entry)
        return settings, apps, shelf

    def describe(self):
        settings, apps, shelf = self.load()
        return {
            "computer": settings.get("computer", "Host"),
            "apps": [a.public() for a in apps.values()],
            "favorites": [i for i in shelf["favorites"] if i in apps],
            "recent": [i for i in shelf["recent"] if i in apps],
        }

    def edit(self, change):
        _, apps, shelf = self.load()
        match change:
            case {"shortcut": number, "name": title} if "steam" in apps:
                entry = steam_game(apps["steam"], number, title, shortcut=True)
                if entry.id in apps:
                    raise ValueError("That game is already in your library.")
                shelf["shortcuts"][number] = entry.name
            case {"remove": str(key)} if key in apps and apps[key].shortcut:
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
        write(self.state, shelf)
