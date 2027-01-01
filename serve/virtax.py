"""Manager for one private playtest on the ARM64 Virtax GPU worker.

HTTP for lifecycle and input, vx over a local Unix socket for file copies,
the renderer's read-only P operation for moving video. No worker authority
is delegated to the browser.
"""

import asyncio
import contextlib
import fcntl
import functools
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import time
from pathlib import Path

import aiohttp

from tools.stage import WEB_RUNTIMES, WINDOW_COMMON, WINDOW_RUNTIMES, verify_stage, verify_windows

from . import recovery, runtimes
from .bundle import variant_args
from .game import ASSETS, BUILD, PPM_SIZE, Game, Point, milliseconds
from .library import StorageFull
from .retirement import Retirements
from .sizing import GUEST_GIB, POINT_GIB, RoomBudget
from .storage import GIB, LOCAL, directory, gib_setting, regular, sync_dir

HOME = Path(os.environ.get("VIRTAX_HOME", Path.home() / "infrastructure/virtax-gpu")).resolve()
IMAGE = os.environ.get("VIRTAX_IMAGE", "docker.io/library/ubuntu:24.04")
OWNERS = LOCAL / "workers"
log = logging.getLogger(__name__)

LAUNCH = """cd /opt
while ! test -e quay/start; do sleep 0.05; done
cd quay
exec ./game --virtax "$@"\n"""
INSTALL_RUNTIME = """cd /opt/virtax-mesa
tar -xf packages.tar --no-same-owner
rm packages.tar
sha256sum --quiet -c SHA256SUMS
if [ "$#" -gt 0 ]; then
    tar -xf windows.tar --no-same-owner
    rm windows.tar
    # The minimal image excludes manuals. LÖVE registers its packaged manual
    # with update-alternatives, which needs the file and parent directory.
    mkdir -p /usr/share/man/man6
    echo 'path-include=/usr/share/man/man6/love*' > /etc/dpkg/dpkg.cfg.d/zz-ptm
fi
export APT_CONFIG=$PWD/apt.conf DEBIAN_FRONTEND=noninteractive
apt-get -q update
apt-get -q -o DPkg::Options::=--force-unsafe-io install --yes libegl1 libgbm1 libgl1-mesa-dri libopengl0 "$@" >install.log 2>&1 || {
    tail -40 install.log >&2
    exit 1
}
"""
START_GAME = """cd /opt/quay
tar -xf game.tar --no-same-owner
chmod 755 game
rm game.tar
touch start
# A large web export can spend up to 16 seconds opening its window, plus
# the selected startup delay and the first monitor read.
for i in $(seq 1 850); do test ! -s reply || exit 0; sleep 0.03; done
echo 'no initial game state' >&2
exit 1"""
INSTALL = INSTALL_RUNTIME + START_GAME
EMPTY_GAME = 'test -d /opt/quay && test -z "$(ls -A /opt/quay)"'
# All values arrive as positional arguments, never interpolated shell.
INPUT = r"""cd /opt/quay
printf '%s %s %s\n' "$1" "$2" "$3" > next
mv next request
i=0
until grep -q "^{\"seq\":$1," reply; do
  i=$((i+1)); test "$i" -lt 2000 || exit 2; sleep 0.01
done
cat reply"""


def needs_space(gib):
    """Budget overlapping worker writes, including simultaneous viewer reports."""

    def decorate(method):
        @functools.wraps(method)
        async def guarded(self, *args, **kwargs):
            with self.disk_budget(gib * GIB):
                return await method(self, *args, **kwargs)

        return guarded

    return decorate


def boot_spec(runtime, extra=()):
    return {
        "image": IMAGE,
        "cpus": 2,
        "memory_mib": 1024 if runtime == "godot4-web" else 768,
        "disk_mib": 1536,
        "command": ["/bin/sh", "-ec", LAUNCH, "ptm", *extra],
    }


async def dependencies(runtime):
    if not runtime:
        return None, ()
    layer = "web" if runtime in WEB_RUNTIMES else "windows"
    archive = await asyncio.to_thread(verify_windows, layer=layer)
    return archive, (*WINDOW_COMMON, *WINDOW_RUNTIMES[runtime])


class Virtax:
    hardware = True
    label = "Virtax GPU"

    def __init__(self, home=HOME, *, bundle=None, restore_only=False, resume=None, screen=(b"P", PPM_SIZE)):
        self.monitor, self.picture = screen  # Which picture to ask the monitor for, and its bytes.
        self.bundle = bundle
        self.restore_only = restore_only
        self.resume = resume
        self.home = home
        self.prefix = "ptm-" + secrets.token_hex(5)
        self.lock = None
        self.client = None
        self.net_serial = None
        self.machines = set()
        self.points = set()
        self.writing = 0
        self.retired = Retirements(self)

    @contextlib.contextmanager
    def disk_budget(self, estimate):
        reserve = gib_setting("PTM_RESERVE_GIB", 4)
        if shutil.disk_usage(self.home).free < reserve + self.writing + estimate:
            raise StorageFull("Not enough worker disk space for this operation.")
        self.writing += estimate
        try:
            yield
        finally:
            self.writing -= estimate

    async def check_room(self, seats, *, captures=0):
        node = (await self.api())["node"]
        budget = RoomBudget(seats, gib_setting("PTM_RESERVE_GIB", 4), captures=captures)
        budget.check(node["available_kib"] * 1024, shutil.disk_usage(self.home).free - self.writing)

    async def connect(self):
        address = (self.home / "url").read_text().strip()
        if not re.fullmatch(r"http://127\.0\.0\.1:\d+", address):
            raise RuntimeError("Only a local worker is supported")
        token = (self.home / "token").read_text().strip()
        self.client = aiohttp.ClientSession(
            base_url=address + "/api/v1/", headers={"Authorization": "Bearer " + token}
        )
        try:
            self.node = node = (await self.api())["node"]
            if not node["display"] or not node["virgl"] or not node["vgpu"]:
                raise RuntimeError("Install and run the GPU worker with --gpu --virgl")
            log.info(
                "Worker %s / Linux %s, %s MiB available",
                node["arch"],
                node["kernel"],
                node["available_kib"] // 1024,
            )
        except BaseException:
            await self.client.close()
            raise

    async def __aenter__(self):
        if self.resume:
            return await self.reconnect(self.resume)
        await self.connect()
        try:
            if not self.restore_only:
                self.stage = await asyncio.to_thread(verify_stage)
            directory(LOCAL)
            directory(OWNERS)
            self.lock = (OWNERS / self.prefix).open("x+")
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.save()
            created = await self.api(
                "networks",
                {
                    "name": self.prefix,
                    "vgpu": True,
                    "virgl": True,
                    "display": True,
                    "internet": False,
                    "vgpu_memory_mib": 256,
                },
            )
            if not created.get("serial") or created.get("name") != self.prefix:
                raise RuntimeError("Unexpected network identity")
            self.net_serial = created["serial"]
            self.save()
            net = await self.record("networks", self.prefix)
            if net["serial"] != self.net_serial or net["internet"] or not net["display"]:
                raise RuntimeError("Unexpected network permissions")
            return self
        except BaseException:
            await self.__aexit__(None, None, None)
            raise

    def save(self):
        # Keep the flock on a separate inode so a killed writer can leave only
        # the old or new manifest visible, never a half-written cleanup plan.
        path = OWNERS / self.prefix
        temp = path.with_suffix(".tmp")
        state = {
            "home": str(self.home),
            "machines": sorted(self.machines),
            "points": sorted(self.points),
            "serial": self.net_serial,
        }
        with temp.open("w") as f:
            json.dump(state, f)
            f.flush()
            os.fsync(f.fileno())
        temp.replace(path.with_suffix(".json"))
        sync_dir(OWNERS)

    async def api(self, path="inventory", data=None, *, delete=False, timeout=180):  # noqa: ASYNC109
        method = "DELETE" if delete else "POST" if data is not None else "GET"
        async with self.client.request(
            method, path, json=data, timeout=aiohttp.ClientTimeout(total=timeout), allow_redirects=False
        ) as r:
            if r.status != 200:
                raise RuntimeError(f"Virtax {method} {path} {r.status} {(await r.text())[:550]}")
            return await r.json()

    async def record(self, kind, name):
        for row in (await self.api())[kind]:
            if row["name"] == name:
                return row
        raise RuntimeError(f"Missing {kind}/{name}")

    async def script(self, vm, script, *args, timeout=40):  # noqa: ASYNC109
        reply = await self.api(
            f"machines/{vm}/exec",
            {"command": ["/bin/sh", "-euc", script, "ptm", *map(str, args)], "timeout": timeout},
            timeout=timeout + 10,
        )
        if reply["code"] != 0:
            raise RuntimeError(
                f"Guest command failed in {vm} ({reply['code']} signal {reply.get('signal')}) {reply['stderr'][-500:]}"
            )
        return reply["stdout"]

    async def send(self, vm, file, dest):
        proc = await asyncio.create_subprocess_exec(
            self.home / "bin/vx",
            "machine",
            "fs",
            "write",
            vm,
            dest,
            "--input",
            file,
            "--mode",
            "644",
            env={**os.environ, "VIRTAX_LOCAL_SOCKET": str(self.home / "control.sock")},
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, err = await asyncio.wait_for(proc.communicate(), 180)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        if proc.returncode:
            raise RuntimeError(err.decode(errors="replace")[-500:])

    def reserve(self, kind):
        self.retired.check()
        pool = self.points if kind == "p" else self.machines
        for _ in range(16):
            name = self.prefix + "-" + kind + secrets.token_hex(3)
            if name not in pool and name not in self.retired.pending:
                break
        else:
            raise RuntimeError("Could not reserve a unique worker resource")
        pool.add(name)
        self.save()
        return name

    async def boot(self, vm, runtime, windows, extra, *, memory_mib=None):
        spec = boot_spec(runtime, extra)
        if memory_mib is not None:
            spec["memory_mib"] = memory_mib
        await self.api(
            "machines",
            {
                "name": vm,
                "network": self.prefix,
                "network_serial": self.net_serial,
                **spec,
            },
            timeout=600,
        )
        log.info("Booted %s, staging Mesa", vm)
        await self.script(vm, "mkdir -p /opt/virtax-mesa /opt/quay")
        await self.send(vm, self.stage, "/opt/virtax-mesa/packages.tar")
        if windows:
            await self.send(vm, windows, "/opt/virtax-mesa/windows.tar")

    def runtime_identity(self, runtime, windows, packages):
        spec = {**boot_spec(runtime), "install": INSTALL_RUNTIME, "packages": packages}
        return runtimes.fingerprint(self.home, self.node, self.stage, windows, spec)

    @needs_space(GUEST_GIB)
    async def prepare_runtime(self, runtime):
        """Only a fresh, dedicated network can produce an empty runtime."""
        if self.bundle or self.restore_only or self.resume or self.machines or self.points:
            raise ValueError("Prepare a runtime in a fresh session without a game")
        runtime = runtimes.profile(runtime)
        windows, packages = await dependencies(runtime)
        recipe = await asyncio.to_thread(self.runtime_identity, runtime, windows, packages)
        vm = self.reserve("s")
        await self.boot(vm, runtime, windows, ())
        await self.script(vm, INSTALL_RUNTIME + EMPTY_GAME, *packages, timeout=120)
        image = (await self.record("disks", vm))["image"]["digest"]
        point, _ = await self.capture(vm)
        await self.remove(vm)
        return await runtimes.save(self, runtime, point, recipe, image)

    async def clone(self, point, vm):
        if point not in self.points or vm not in self.machines:
            raise ValueError("Unknown restore point or guest")
        await self.api(
            f"points/{point}/clone",
            {"name": vm, "network": self.prefix, "network_serial": self.net_serial},
        )

    @needs_space(GUEST_GIB)
    async def start(self, *, variant=None):
        if self.restore_only:
            raise RuntimeError("This session can only review saved runs.")
        extra = variant_args(self.bundle, variant)
        import tarfile
        import tempfile

        t = time.monotonic()
        runtime = self.bundle.window if self.bundle else None
        # Only the operator's approved build can select a fixed runtime.
        # Verify the package layer before creating any VM resources.
        windows, packages = await dependencies(runtime)
        vm = self.reserve("s")
        try:
            point = None
            if runtime and not extra:
                point = await runtimes.load(
                    self, runtime, functools.partial(self.runtime_identity, runtime, windows, packages)
                )
            if point:
                try:
                    await self.clone(point, vm)
                finally:
                    await self.discard(point)
                await self.script(vm, EMPTY_GAME)
                log.info("Restored prepared %s runtime for %s", runtime, vm)
            else:
                await self.boot(vm, runtime, windows, extra)
            with tempfile.TemporaryDirectory() as temp:
                path = Path(temp) / "game.tar"
                root, files = (self.bundle.root, self.bundle.files) if self.bundle else (BUILD, ASSETS)
                with tarfile.open(path, "w", dereference=True) as archive:
                    for item in files:
                        dest = "game" if not self.bundle and item == "quay" else item
                        archive.add(root / item, arcname=dest, recursive=False)
                await self.send(vm, path, "/opt/quay/game.tar")
            if point:
                await self.script(vm, START_GAME)
            else:
                await self.script(vm, INSTALL, *packages, timeout=120)
            game = await Game(self, vm).initialize()
            if not game.state["renderer"].startswith("virgl"):
                raise RuntimeError("The guest is not rendering via VirGL")
            game.ready_ms = milliseconds(t)
            log.info("Game running on %s (%d ms)", game.state["renderer"], game.ready_ms)
            return game
        except BaseException:
            with contextlib.suppress(Exception):
                log.error("Guest output: %s", str(await self.api(f"machines/{vm}/logs"))[-900:])
            await self.retired.abandon(vm)
            raise

    async def input(self, vm, seq, op, power):
        if op == "patch":
            await self.send(vm, BUILD / "gate.so", "/opt/quay/gate.so")
        return json.loads(await self.script(vm, INPUT, seq, op, power))

    async def renderer(self, vm, cmd: bytes):
        if vm not in self.machines or cmd not in (b"I", self.monitor):
            raise ValueError("Unknown monitor")
        async with asyncio.timeout(6):
            reader, writer = await asyncio.open_unix_connection(self.home / "machines" / vm / "virgl.ctrl")
            try:
                writer.write(cmd)
                await writer.drain()
                parts = bytearray()
                while chunk := await reader.read(256 * 1024):
                    parts += chunk
                    if len(parts) > self.picture:
                        raise ValueError("Oversize renderer reply")
                if cmd == self.monitor and len(parts) != self.picture:
                    raise RuntimeError(f"Screen unavailable {bytes(parts[:120])!r}")
                return bytes(parts)
            finally:
                writer.close()
                await writer.wait_closed()

    async def screen(self, vm):
        return await self.renderer(vm, self.monitor)

    @needs_space(POINT_GIB)
    async def capture(self, vm):
        info = json.loads(await self.renderer(vm, b"I"))
        if not info["checkpointable"]:
            raise RuntimeError("The graphics journal cannot be saved. Start a new run.")
        point = self.reserve("p")
        try:
            await self.api(f"machines/{vm}/capture", {"name": point})
            record = await self.record("points", point)
            if not (record["virgl"] and record["virgl_bytes"] and record["display"]):
                raise RuntimeError("Missing graphics checkpoint or scanout")
            return point, record
        except BaseException:
            await self.retired.abandon(point, checkpoint=True)
            raise

    @needs_space(GUEST_GIB)
    async def restore(self, point: Point):
        if point.name not in self.points:
            raise ValueError("Unknown restore point")
        vm = self.reserve("v")
        t = time.monotonic()
        try:
            await self.clone(point.name, vm)
            game = await Game(self, vm, point.commands).initialize(point)
            game.ready_ms = milliseconds(t)
            log.info(
                "Restored %s from %s in %d ms, verified monitor %s",
                vm,
                point.name,
                game.ready_ms,
                game.frame.sha[:10],
            )
            return game
        except BaseException:
            await self.retired.abandon(vm)
            raise

    async def write_archive(self, point, path, *, maximum, reserve):
        name = point if isinstance(point, str) else point.name
        if name not in self.points:
            raise ValueError("Unknown saved point")
        timeout = aiohttp.ClientTimeout(total=600)
        async with self.client.get(
            f"points/{name}/archive", allow_redirects=False, timeout=timeout, read_bufsize=1024 * 1024
        ) as response:
            if response.status != 200 or response.content_type != "application/octet-stream":
                raise RuntimeError("Worker could not export the VM")
            digest = hashlib.sha256()
            with path.open("xb") as f:
                check_at = 0

                def append(chunk):
                    nonlocal check_at
                    if f.tell() + len(chunk) > maximum:
                        raise StorageFull("The archive would exceed the storage budget.")
                    if f.tell() >= check_at:
                        if shutil.disk_usage(path.parent).free < reserve + (64 << 20):
                            raise StorageFull("The storage reserve has been reached.")
                        check_at = f.tell() + (64 << 20)
                    digest.update(chunk)
                    f.write(chunk)

                async for block in response.content.iter_chunked(1024 * 1024):
                    await asyncio.to_thread(append, block)
                f.flush()
                await asyncio.to_thread(os.fsync, f.fileno())
            return digest.hexdigest()

    @needs_space(POINT_GIB)
    async def load_archive(self, path):
        name = self.reserve("p")
        try:
            with path.open("rb") as data:
                async with self.client.post(
                    f"points/{name}/import/{self.prefix}",
                    data=data,
                    allow_redirects=False,
                    timeout=aiohttp.ClientTimeout(total=600),
                ) as response:
                    if response.status != 200 or (await response.json()).get("name") != name:
                        raise runtimes.ArchiveRejected(
                            "Could not import this archive. Check the worker, kernel and GPU."
                        )
            return name
        except BaseException:
            await self.retired.abandon(name, checkpoint=True)
            raise

    async def discard(self, point):
        name = point if isinstance(point, str) else point.name
        if name in self.points:
            inv = await self.api()
            self.check_ownership(inv)
            if any(p["name"] == name for p in inv["points"]):
                try:
                    await self.api(f"points/{name}", delete=True)
                except Exception:
                    # A lost response must never put an already-deleted point back
                    # into the recovery journal. Reconcile before reporting failure.
                    current = await self.api()
                    self.check_ownership(current)
                    if any(p["name"] == name for p in current["points"]):
                        raise
            self.points.discard(name)
            self.save()

    async def remove(self, vm):
        if vm not in self.machines:
            return
        inv = await self.api()
        self.check_ownership(inv)
        machine = next((m for m in inv["machines"] if m["name"] == vm), None)
        if machine:
            if machine["phase"] != "stopped":
                await self.api(f"machines/{vm}/force-stop", {})
            await self.api(f"machines/{vm}", delete=True)
        if any(row["name"] == vm for row in inv["disks"]):
            await self.api(f"disks/{vm}", delete=True)
        self.machines.remove(vm)
        self.save()

    async def release_resources(self):
        if self.recovery_file.exists():
            await self.standby(recovery.Snapshot.read(self.recovery_file))
            log.info("Retained protected session %s", self.prefix)
            return
        await self.cleanup()

    async def cleanup(self):
        net = await self.validate_ownership()
        for name in list(self.machines):
            await self.remove(name)
        for name in list(self.points):
            await self.discard(name)
        if net:
            await self.api(f"networks/{self.prefix}", delete=True)
        for suffix in (".tmp", ".json", ""):
            (OWNERS / self.prefix).with_suffix(suffix).unlink(missing_ok=True)

    async def __aexit__(self, *ignored):
        try:
            if self.lock:
                await self.release_resources()
        finally:
            if self.lock:
                self.lock.close()
            await self.client.close()

    @property
    def recovery_file(self):
        return (OWNERS / self.prefix).with_suffix(".room")

    def claim(self, prefix):
        """Load an exact, unlocked lease. No mutations before identity checks."""
        if not re.fullmatch(recovery.LEASE, prefix):
            raise ValueError("Invalid studio session ID")
        directory(OWNERS)
        lease = OWNERS / prefix
        if not regular(lease):
            raise ValueError("Unexpected worker lease")
        lock = lease.open("r+")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if not os.path.samestat(lease.stat(), os.fstat(lock.fileno())):
                raise RuntimeError("Worker lease changed")
            manifest = lease.with_suffix(".json")
            if not manifest.is_file():
                if not os.fstat(lock.fileno()).st_size:
                    return False
                spec = json.load(lock)
            elif regular(manifest):
                spec = json.loads(manifest.read_text())
            else:
                raise RuntimeError("Unexpected lease manifest")
            if spec["home"] != str(self.home):
                return False
            self.prefix = prefix
            self.machines = set(spec["machines"])
            self.points = set(spec["points"])
            self.net_serial = spec["serial"]
            for kind, items in (("[sv]", self.machines), ("p", self.points)):
                if any(not re.fullmatch(prefix + "-" + kind + "[0-9a-f]{6}", item) for item in items):
                    raise RuntimeError("Unexpected resource in lease")
            self.lock = lock
            return True
        finally:
            if self.lock is not lock:
                lock.close()

    async def validate_ownership(self, snapshot=None):
        return self.check_ownership(await self.api(), snapshot)

    def check_ownership(self, inv, snapshot=None):
        net = next((n for n in inv["networks"] if n["name"] == self.prefix), None)
        if net and (not self.net_serial or self.net_serial != net["serial"]):
            raise RuntimeError("Network has changed ownership")
        if not net and (
            any(m["name"] in self.machines for m in (*inv["machines"], *inv["disks"]))
            or any(p["name"] in self.points for p in inv["points"])
        ):
            raise RuntimeError("Cannot verify resource ownership without the original network")
        for machine in inv["machines"]:
            if machine["name"] in self.machines and (
                machine["network"] != self.prefix or machine["disk"] != machine["name"]
            ):
                raise RuntimeError("Unexpected machine ownership")
        for disk in inv["disks"]:
            if disk["name"] in self.machines and disk.get("machine") not in ("", None, disk["name"]):
                raise RuntimeError("Unexpected disk ownership")
        for point in inv["points"]:
            if point["name"] in self.points and (
                point["network"] != self.prefix or point["network_serial"] != self.net_serial
            ):
                raise RuntimeError("Unexpected point ownership")
        if snapshot:
            if (
                not net
                or not self.net_serial
                or net["internet"]
                or not net["display"]
                or snapshot.meta["home"] != str(self.home)
                or not snapshot.points <= self.points
                or not snapshot.points <= {item["name"] for item in inv["points"]}
            ):
                raise RuntimeError("Cannot find the original worker network or all protected points.")
        return net

    async def standby(self, snapshot):
        """Release guest resources. Keep only the points covered by the durable journal."""
        await self.validate_ownership(snapshot)
        for name in list(self.machines):
            await self.remove(name)
        for name in self.points - snapshot.points:
            await self.discard(name)

    async def reconnect(self, snapshot):
        await snapshot.check_game(self.bundle)
        if not self.claim(snapshot.prefix):
            raise RuntimeError("Wrong worker for this recovery")
        try:
            current = recovery.Snapshot.read(self.recovery_file)
            if current.meta != snapshot.meta:
                raise RuntimeError("Recovery changed. Start the studio again.")
            await self.connect()
            if not self.restore_only:
                self.stage = await asyncio.to_thread(verify_stage)
            await self.standby(snapshot)
            return self
        except BaseException:
            if self.client:
                await self.client.close()
            self.lock.close()
            raise

    @classmethod
    async def reap(cls, home=HOME, *, discard=None):
        """Recover exact resources from a crashed process. Skip active leases."""
        if discard is not None and not re.fullmatch(recovery.LEASE, discard):
            raise ValueError("Expected a session ID from ./ptm recoveries")
        if not OWNERS.is_dir() and discard is None:
            return
        directory(OWNERS)
        leases = [OWNERS / discard] if discard else sorted(OWNERS.glob("ptm-*"))
        for lease in leases:
            if not re.fullmatch(recovery.LEASE, lease.name):
                continue
            v = cls(home)
            try:
                claimed = v.claim(lease.name)
            except (BlockingIOError, FileNotFoundError) as exc:
                if discard:
                    raise RuntimeError("No stopped recovery with that ID") from exc
                continue
            if not claimed:
                if discard:
                    raise RuntimeError("Cannot find a recovery for this worker")
                continue
            with v.lock:
                await v.connect()
                try:
                    if discard:
                        saved = recovery.Snapshot.read(v.recovery_file)
                        await v.validate_ownership(saved)
                        recovery.Journal(v.recovery_file, saved.meta["port"]).clear()
                    await v.release_resources()
                finally:
                    await v.client.close()
