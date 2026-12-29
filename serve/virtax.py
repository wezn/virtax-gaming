"""Manager for one private playtest on the ARM64 Virtax GPU worker.

HTTP for lifecycle and input, vx over a local Unix socket for file copies,
the renderer's read-only P operation for moving video. No worker authority
is delegated to the browser.
"""

import asyncio
import contextlib
import fcntl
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

from tools.stage import verify_stage

from .game import ASSETS, BUILD, PPM_SIZE, Game, Point, milliseconds
from .library import StorageFull
from .storage import LOCAL, directory, sync_dir

HOME = Path(os.environ.get("VIRTAX_HOME", Path.home() / "infrastructure/virtax-gpu")).resolve()
IMAGE = os.environ.get("VIRTAX_IMAGE", "docker.io/library/ubuntu:24.04")
OWNERS = LOCAL / "workers"
log = logging.getLogger(__name__)

LAUNCH = """cd /opt
while ! test -e quay/start; do sleep 0.05; done
cd quay
exec ./game --virtax"""
INSTALL = """cd /opt/virtax-mesa
tar -xf packages.tar --no-same-owner
rm packages.tar
sha256sum --quiet -c SHA256SUMS
export APT_CONFIG=$PWD/apt.conf DEBIAN_FRONTEND=noninteractive
apt-get -q update
apt-get -q -o DPkg::Options::=--force-unsafe-io install --yes libegl1 libgbm1 libgl1-mesa-dri libopengl0
cd /opt/quay
tar -xf game.tar --no-same-owner
chmod 755 game
rm game.tar
touch start
for i in $(seq 1 500); do test ! -s reply || exit 0; sleep 0.03; done
echo 'no initial game state' >&2
exit 1"""
# All values arrive as positional arguments, never interpolated shell.
INPUT = r"""cd /opt/quay
printf '%s %s %s\n' "$1" "$2" "$3" > next
mv next request
i=0
until grep -q "^{\"seq\":$1," reply; do
  i=$((i+1)); test "$i" -lt 2000 || exit 2; sleep 0.01
done
cat reply"""


class Virtax:
    hardware = True
    label = "Virtax GPU"

    def __init__(self, home=HOME, *, bundle=None, restore_only=False):
        self.bundle = bundle
        self.restore_only = restore_only
        self.home = home
        self.prefix = "ptm-" + secrets.token_hex(5)
        self.lock = None
        self.client = None
        self.net_serial = None
        self.machines = set()
        self.points = set()

    async def connect(self):
        address = (self.home / "url").read_text().strip()
        if not re.fullmatch(r"http://127\.0\.0\.1:\d+", address):
            raise RuntimeError("Only a local worker is supported")
        token = (self.home / "token").read_text().strip()
        self.client = aiohttp.ClientSession(
            base_url=address + "/api/v1/", headers={"Authorization": "Bearer " + token}
        )
        try:
            node = (await self.api())["node"]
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
        await self.connect()
        try:
            if not self.restore_only:
                self.stage = await asyncio.to_thread(verify_stage)
            directory(LOCAL)
            directory(OWNERS)
            self.lock = (OWNERS / self.prefix).open("x+")
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.save()
            await self.api(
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
            net = await self.record("networks", self.prefix)
            if net["internet"] or not net["display"]:
                raise RuntimeError("Unexpected network permissions")
            self.net_serial = net["serial"]
            self.save()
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
        name = self.prefix + "-" + kind + secrets.token_hex(3)
        (self.points if kind == "p" else self.machines).add(name)
        self.save()
        return name

    async def start(self):
        if self.restore_only:
            raise RuntimeError("This session can only review saved runs.")
        import tarfile
        import tempfile

        t = time.monotonic()
        vm = self.reserve("s")
        try:
            await self.api(
                "machines",
                {
                    "name": vm,
                    "image": IMAGE,
                    "network": self.prefix,
                    "network_serial": self.net_serial,
                    "cpus": 2,
                    "memory_mib": 768,
                    "disk_mib": 1536,
                    "command": ["/bin/sh", "-ec", LAUNCH],
                },
                timeout=600,
            )
            log.info("Booted %s, staging Mesa", vm)
            await self.script(vm, "mkdir -p /opt/virtax-mesa /opt/quay")
            await self.send(vm, self.stage, "/opt/virtax-mesa/packages.tar")
            with tempfile.TemporaryDirectory() as temp:
                path = Path(temp) / "game.tar"
                root, files = (self.bundle.root, self.bundle.files) if self.bundle else (BUILD, ASSETS)
                with tarfile.open(path, "w", dereference=True) as archive:
                    for item in files:
                        dest = "game" if not self.bundle and item == "quay" else item
                        archive.add(root / item, arcname=dest, recursive=False)
                await self.send(vm, path, "/opt/quay/game.tar")
            await self.script(vm, INSTALL, timeout=120)
            game = await Game(self, vm).initialize()
            if not game.state["renderer"].startswith("virgl"):
                raise RuntimeError("The guest is not rendering via VirGL")
            game.ready_ms = milliseconds(t)
            log.info("Game running on %s (%d ms)", game.state["renderer"], game.ready_ms)
            return game
        except BaseException:
            with contextlib.suppress(Exception):
                log.error("Guest output: %s", str(await self.api(f"machines/{vm}/logs"))[-900:])
            await self.remove(vm)
            raise

    async def input(self, vm, seq, op, power):
        if op == "patch":
            await self.send(vm, BUILD / "gate.so", "/opt/quay/gate.so")
        return json.loads(await self.script(vm, INPUT, seq, op, power))

    async def renderer(self, vm, cmd: bytes):
        if vm not in self.machines or cmd not in (b"I", b"P"):
            raise ValueError("Unknown monitor")
        async with asyncio.timeout(6):
            reader, writer = await asyncio.open_unix_connection(self.home / "machines" / vm / "virgl.ctrl")
            try:
                writer.write(cmd)
                await writer.drain()
                parts = bytearray()
                while chunk := await reader.read(256 * 1024):
                    parts += chunk
                    if len(parts) > PPM_SIZE:
                        raise ValueError("Oversize renderer reply")
                if cmd == b"P" and len(parts) != PPM_SIZE:
                    raise RuntimeError(f"Screen unavailable {bytes(parts[:120])!r}")
                return bytes(parts)
            finally:
                writer.close()
                await writer.wait_closed()

    async def screen(self, vm):
        return await self.renderer(vm, b"P")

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
            await self.discard(point)
            raise

    async def restore(self, point: Point):
        if point.name not in self.points:
            raise ValueError("Unknown restore point")
        vm = self.reserve("v")
        t = time.monotonic()
        try:
            await self.api(
                f"points/{point.name}/clone",
                {"name": vm, "network": self.prefix, "network_serial": self.net_serial},
            )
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
            await self.remove(vm)
            raise

    async def write_archive(self, point, path, *, maximum, reserve):
        if point.name not in self.points:
            raise ValueError("Unknown saved point")
        timeout = aiohttp.ClientTimeout(total=600)
        async with self.client.get(
            f"points/{point.name}/archive", allow_redirects=False, timeout=timeout, read_bufsize=1024 * 1024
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
                        raise RuntimeError(
                            "Could not import this archive. Check the worker, kernel and GPU."
                        )
            return name
        except BaseException:
            await self.discard(name)
            raise

    async def discard(self, point):
        name = point if isinstance(point, str) else point.name
        if name in self.points:
            if any(p["name"] == name for p in (await self.api())["points"]):
                await self.api(f"points/{name}", delete=True)
            self.points.remove(name)
            self.save()

    async def remove(self, vm):
        if vm not in self.machines:
            return
        inv = await self.api()
        machine = next((m for m in inv["machines"] if m["name"] == vm), None)
        if machine:
            if machine["network"] != self.prefix or machine["disk"] != vm:
                raise RuntimeError("Unexpected machine ownership")
            if machine["phase"] != "stopped":
                await self.api(f"machines/{vm}/force-stop", {})
            await self.api(f"machines/{vm}", delete=True)
        if any(row["name"] == vm for row in inv["disks"]):
            await self.api(f"disks/{vm}", delete=True)
        self.machines.remove(vm)
        self.save()

    async def cleanup(self):
        inv = await self.api()
        net = next((n for n in inv["networks"] if n["name"] == self.prefix), None)
        if net and self.net_serial and self.net_serial != net["serial"]:
            raise RuntimeError("Network has changed ownership")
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
                await self.cleanup()
        finally:
            if self.lock:
                self.lock.close()
            await self.client.close()

    @classmethod
    async def reap(cls, home=HOME):
        """Recover exact resources from a crashed process. Skip active leases."""
        for lease in sorted(OWNERS.glob("ptm-*")):
            if not re.fullmatch("ptm-[0-9a-f]{10}", lease.name):
                continue
            with lease.open("r+") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    continue
                manifest = lease.with_suffix(".json")
                if not manifest.is_file():
                    # A new process takes the lock before reserving anything.
                    # Older releases stored the manifest in the lock itself.
                    if not os.fstat(lock.fileno()).st_size:
                        continue
                    spec = json.load(lock)
                else:
                    spec = json.loads(manifest.read_text())
                if spec["home"] != str(home):
                    continue
                v = cls(home)
                v.lock = lock
                v.prefix = lease.name
                v.machines = set(spec["machines"])
                v.points = set(spec["points"])
                v.net_serial = spec["serial"]
                for kind, items in (("[sv]", v.machines), ("p", v.points)):
                    if any(
                        not re.fullmatch(lease.name + "-" + kind + "[0-9a-f]{6}", item) for item in items
                    ):
                        raise RuntimeError("Unexpected resource in lease")
                await v.connect()
                await v.__aexit__(None, None, None)
                log.info("Removed abandoned lease %s", v.prefix)
