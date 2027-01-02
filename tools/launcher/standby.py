"""Owner controls for independently supervised, preloaded Virtax games."""

import asyncio
import secrets
from dataclasses import dataclass

from aiohttp import ClientError, ClientSession, ClientTimeout, UnixConnector

from serve.virtax import HOME, IMAGE
from tools.launcher import admission, flight_save, identity, player_profile
from tools.launcher.community import configured
from tools.launcher.library import CONFIG, ROOT, RUNTIME, read, vm_apps
from tools.launcher.portable import Portable
from tools.launcher.quality import options
from tools.launcher.titles import Title
from tools.stage import CHECKOUT, STAGE


@dataclass(frozen=True)
class Game:
    name: str
    height: int
    portable: Portable | Title | None = None


GAMES = {"range": Game("Vector Range", 1080), "slipstream": Game("Slipstream", 1080)}


def game_spec(key, config):
    if key in GAMES:
        return GAMES[key]
    app = vm_apps(read(config))[key]
    return Game(app.name, 1080, app.portable)


class Standby:
    """Only the host selects the program, unit and working directory."""

    def __init__(
        self, unit=None, *, game="range", config=CONFIG / "library.json", owner_pid=None, player=None
    ):
        if owner_pid is not None and not (unit and ("-test-" in unit or "-demo-" in unit)):
            raise ValueError("Only temporary units may follow the launching process")
        if player is not None and (owner_pid is not None or unit != identity.unit(player, game)):
            raise ValueError("A player's VM needs its own unit")
        self.owner_pid = owner_pid
        # The internal player ID from tools.launcher.accounts, never a provider identity.
        self.player = player
        self.saves = None
        self.profile = None
        self.config = config
        self.spec = game_spec(game, config)
        if player is not None and isinstance(self.spec.portable, Title):
            # Their saves and sign-ins belong to the host's owner.
            raise ValueError("Only the host's owner can open this title")
        self.game = game
        self.unit = unit or f"virtax-{game}"
        self.directory = RUNTIME / self.unit
        self.socket = self.directory / "game.sock"

    def state(self):
        if self.player:
            try:
                state = identity.vm_state(self.directory, self.player, self.game)
            except (OSError, ValueError):
                return {"phase": "unavailable", "ticket": "", "session": None}
        else:
            state = read(self.directory / "state.json")
        if state is None:
            return {"phase": "off", "ticket": "", "session": None}
        launcher = player_profile.NAME if self.profile else None
        if state.get("player") != self.player or state.get("playerLauncher") != launcher:
            # Never offer another identity's machine or silently switch profile modes.
            return {"phase": "unavailable", "ticket": "", "session": None}
        return state

    async def enable(self, *, fps=60, codec="av1", quality="balanced", keep=True, capacity=False):
        if self.state()["phase"] != "off":
            raise ValueError("The VM is already starting or in use.")
        ticket = secrets.token_hex(8)
        video = options(
            {"fps": str(fps), "codec": codec, "quality": quality}, self.spec.height, 60, virtual=True
        )
        # systemd-run inherits the user manager's environment, which may
        # differ from the terminal that just ran the worker checks. Pass
        # only the game worker paths and image, never a whole environment.
        worker = {"VIRTAX_SRC": CHECKOUT, "VIRTAX_MESA": STAGE}
        if self.game == "slipstream":
            worker.update(VIRTAX_HOME=HOME, VIRTAX_IMAGE=IMAGE)
        if self.saves:
            worker[flight_save.ENV] = self.saves.build
        if self.profile:
            worker.update(self.profile.environment(self.player, self.game))
            worker["VIRTAX_SHARED_SHADERS"] = "off"
        elif not self.spec.portable:
            shared = configured(read(self.config, {}))
            if self.player and shared == "contribute":
                # The host's choice is not an invited player's consent.
                shared = "use"
            worker["VIRTAX_SHARED_SHADERS"] = shared
        if policy := admission.configured():
            worker.update(policy.environment())
        limits = []
        if capacity:
            if not self.owner_pid or "-test-" not in self.unit or self.spec.portable:
                raise ValueError("Capacity trials require a disposable built-in game")
            limits = [
                "--property=MemoryHigh=6G",
                "--property=MemoryMax=8G",
                "--property=CPUQuota=600%",
                "--property=RuntimeMaxSec=180",
                "--property=StandardError=null",
                "--setenv=VIRTAX_CAPACITY_TRIAL=1",
            ]
        child = await asyncio.create_subprocess_exec(
            "systemd-run",
            "--user",
            "--collect",
            "--quiet",
            f"--unit={self.unit}.service",
            "--property=Type=exec",
            "--property=UMask=0077",
            f"--property=RuntimeDirectory={self.unit}",
            "--property=RuntimeDirectoryMode=0700",
            "--property=KillMode=mixed",
            "--property=TimeoutStopSec=180",
            "--property=TasksMax=4096",
            *limits,
            *(f"--setenv={name}={value}" for name, value in worker.items()),
            *([f"--setenv=VIRTAX_GAME_CATALOG={self.config}"] if self.spec.portable else []),
            *([f"--setenv=VIRTAX_GAME_TEMPORARY_OWNER={self.owner_pid}"] if self.owner_pid else []),
            *([f"--setenv={identity.ENV}={self.player}"] if self.player else []),
            f"--working-directory={ROOT}",
            str(ROOT / ".venv/bin/python"),
            "-m",
            "tools.launcher.vm_service",
            self.game,
            "keep" if keep else "once",
            ticket,
            video["codec"],
            str(video["fps"]),
            video["quality"],
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
        )
        if await child.wait() == 0:
            for _ in range(100):
                current = self.state()
                if current["ticket"] == ticket:
                    if current.get("full"):
                        if keep:
                            raise ValueError("Keep ready is full. Release an unused VM or try Play.")
                        raise ValueError("The host's VM slots are full. Release an unused VM or try later.")
                    return
                await asyncio.sleep(0.05)
        raise ValueError("Could not prepare a Virtax VM. Try again in a moment.")

    async def request(self, action, data):
        connector = UnixConnector(path=str(self.socket))
        try:
            async with ClientSession(connector=connector, timeout=ClientTimeout(total=6)) as client:
                async with client.post("http://localhost/" + action, json=data) as response:
                    if (
                        action == "export"
                        and response.status == 200
                        and response.content_length == flight_save.FLIGHT.size
                    ):
                        return await response.read()
                    if response.status != 204 or action == "export":
                        raise ValueError("The VM changed. Refresh your library and try again.")
        except (ClientError, TimeoutError) as exc:
            raise ValueError("The VM is unavailable. Refresh your library and try again.") from exc

    async def disable(self, ticket):
        await self.request("release", {"ticket": ticket})

    async def claim(self, ticket, fps, *, load=None):
        data = {"ticket": ticket, "fps": fps}
        if load is None:
            return await self.request("claim", data)
        if (
            not self.saves
            or not isinstance(load, str)
            or not flight_save.REVISION.fullmatch(load)
            or self.state().get("saveBuild") != self.saves.build
        ):
            raise ValueError("This saved flight is unavailable.")
        try:
            # A pending write from another library must not replace this
            # revision between the read and the guest's import receipt.
            with self.saves.pinned(load) as flight:
                data.update(build=self.saves.build, flight=flight.hex())
                await self.request("claim", data)
        except OSError:
            raise ValueError("Could not read the saved flight.") from None

    def progress(self, state):
        slot = self.saves
        info = slot.describe()
        available = state.get("saveBuild") == slot.build
        paused = state["phase"] == "paused" and available and state.get("park")
        can_save = bool(paused and info["status"] not in ("damaged", "unavailable"))
        return {
            **info,
            "slot": slot.slot,
            "canSave": can_save,
            "canSaveAndRelease": can_save and state.get("releaseSaved") is True,
            "canLoad": bool(
                info.get("revision")
                and (state["phase"] == "off" or (available and state["phase"] == "ready"))
            ),
            **({"park": paused} if paused else {}),
        }

    async def save(self, sid, park, revision, *, release=False, check_access=None):
        if not self.saves:
            raise ValueError("This game has no save slot.")
        if release and self.state().get("releaseSaved") is not True:
            raise ValueError("This VM can only save in place.")
        claim = {"sid": sid, "park": park, "build": self.saves.build}
        data = await self.request("export", claim)
        if check_access:
            check_access()
        try:
            saved = await asyncio.to_thread(self.saves.save, data, revision)
            if release:
                if await asyncio.to_thread(flight_save.build_id) != self.saves.build:
                    raise ValueError("The game build changed. Keep this VM paused.")
                # Reopen from disk, then hold the nonblocking shared lock
                # until the service has checked the exact same paused tick.
                with self.saves.pinned(saved) as current:
                    if current != data:
                        raise ValueError("The saved flight changed. Keep this VM paused.")
                    if check_access:
                        check_access()
                    await self.request("release-saved", {**claim, "flight": current.hex()})
        except OSError:
            raise ValueError("Couldn't verify the save. Keep this VM paused and check storage.") from None

    async def end(self, sid, *, release=False):
        await self.request("end", {"sid": sid, "release": release})
