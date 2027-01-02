"""Offline Windows game machines for the opt-in Virtax library entry.

The worker has a private catalog. Its only reusable disk comes from a
disconnected guest which has never accepted input. Every play gets its own
disk and starts a new kernel, X server, audio server and Vulkan context.
"""

import asyncio
import fcntl
import logging
import os
import re
import secrets
import subprocess
from contextlib import ExitStack, closing

from tools import venus
from tools.launcher import community, portable, titles
from tools.launcher.game_volume import Games, archive_identity
from tools.launcher.game_volume import available as volumes_available
from tools.launcher.portable_shaders import ShaderCache, Shaders
from tools.launcher.range_cache import HELPERS, RENDERER, Template
from tools.launcher.range_video import RangeVideo
from tools.launcher.titles import DRAWN_SECONDS, Images, Title
from tools.launcher.usage import READ_USAGE
from tools.launcher.worker import gpu_tools

PREPARE = """cd /opt/venus
touch prepare-range initialized
for i in $(seq 1 600); do
    if test -e range-prepared; then sync; cat app.log; exit 0; fi
    if test -e failed; then break; fi
    sleep .1
done
tail -25 app.log >&2
exit 1"""

START_COPY = """cd /opt/venus
test -e range-prepared
test ! -e failed
test ! -e game/aim.log
mv prepare-range range-copy
# Read the builder's Box64 translations. Avoid rewriting them on a disk
# whose entire lifetime is this play session.
export BOX64_DYNACACHE=2
if test "${VIRTAX_PORTABLE:-}" = 1; then
    until test -s portable; do sleep .05; done
fi
mkdir -p /tmp/.X11-unix
if test -x title-app; then
    exec ./run ./title-app >app.log 2>&1
fi
if test -x armwine/bin/wine; then
    exec ./app --range-player >app.log 2>&1
fi
exec ./run ./app >app.log 2>&1"""

CHECK_COPY = """cd /opt/venus
for i in $(seq 1 4000); do
    if grep -qs '^Guest relay ready' app.log; then
        if test -s portable; then
            grep -q 'Found device: Virtio-GPU Venus (NVIDIA' game/probe.log
            grep -q 'GPU memory and commands verified' game/probe.log
        else
            grep -q 'Found device: Virtio-GPU Venus (NVIDIA' game/aim.log
            grep -q 'Shader cache hit: vs[.]' game/aim.log
            grep -q 'Shader cache hit: fs[.]' game/aim.log
        fi
        cat /proc/sys/kernel/random/boot_id
        if grep -q '^Guest relay ready (vsock video)' app.log; then echo vsock; fi
        exit 0
    fi
    if test -e failed; then break; fi
    sleep .01
done
tail -25 app.log >&2
exit 1"""

# At most two lines of one known digit each, whatever the guest wrote.
DISCOVERED = r"""tail -c 65536 /opt/venus/game/aim.log 2>/dev/null |
    sed -n 's/^Found effect \([12]\) create .*/\1/p' | sort -u | head -n 2"""

SHADER_HITS = """cd /opt/venus
for i in $(seq 1 25); do
    if grep -qs 'Shader cache hit:' program.log; then sleep .15; break; fi
    sleep .05
done
grep -c 'Shader cache hit:' program.log || true"""


def runtime_path(program=None):
    """Only the built-in range can use the optional ARM64 Wine image."""
    dedicated = venus.LAB / "range-arm64" / "runtime.tar.zst"
    if program is None and dedicated.is_file() and os.access(dedicated, os.R_OK):
        host = dedicated.parent / "host"
        # A copied or partly restored build may have lost executable bits.
        # Select one complete set before opening a worker or its template.
        if all(
            (host / name).is_file()
            and os.access(host / name, os.R_OK if name.endswith((".py", ".so.1")) else os.X_OK)
            for name in (*HELPERS, *RENDERER)
        ):
            return dedicated
    return venus.LAB / "runtime.tar.zst"


class WindowsMachine:
    """Synchronous worker operations. Call serially, away from the HTTP loop."""

    def __init__(
        self,
        *,
        markers=False,
        program=None,
        shared="off",
        point=None,
        build=None,
        review=None,
        prepared_only=False,
    ):
        self.stack = ExitStack()
        if shared not in community.MODES or (program and shared != "off"):
            raise ValueError("Unknown shared shader setting")
        self.shared = shared
        # A generation of shared shaders, pinned until close.
        self.point = point
        # Only the offline builder and its checks set these two masks.
        self.build = build
        self.review = review
        self.weather = shared != "off" or point is not None or build is not None or review is not None
        self.found = 0
        self.offered = self.paused = False
        self.markers = markers
        self.prepared_only = prepared_only
        self.program = program
        self.memory = 4096 if program else 2048
        # A game's own threads share the VM with DXVK, X and the capture. With
        # two CPUs they delay each other in busy scenes.
        self.cpus = 4 if program else 2
        self.title = program if isinstance(program, Title) else None
        if self.title:
            self.memory, self.cpus = program.kind.memory, program.kind.cpus
        # Whether a player ever saw this copy, and could have changed its saves.
        self.entered = False
        self.archive = None
        self.volume = None
        self.data = None
        # Identical for the same executable name and file contents, on any
        # host. Caches can use it to recognize one build of a game.
        self.build_id = None
        self.shaders = None
        self.hits = 0
        self.worker = None
        self.disk = None
        self.vm = None
        self.boot_id = None
        self.cached = False
        self.published_range = False
        self.video = RangeVideo()

    @property
    def details(self):
        disk = "Copy-on-write disk" if self.cached and self.template.private_boot else "Private disk copy"
        start = f"{disk} · 2 shader hits"
        if self.point:
            count = self.point.effects.bit_count()
            start += f" · {count} shared shader" + ("s" if count != 1 else "")
        if self.program:
            start = f"{disk} · {'online' if self.title and self.title.internet else 'offline'}"
            if self.hits:
                start += f" · {self.hits} shader hit" + ("s" if self.hits != 1 else "")
            elif self.program.shader_cache:
                start += " · No startup hits observed" if self.shaders else " · No reusable shaders"
        return {
            "graphics": (
                self.title.kind.graphics
                if self.title
                else "Wine · DXVK · Venus"
                if self.program
                else "Direct3D 11 · DXVK · Venus"
            ),
            "start": start,
            "memoryMiB": self.memory,
            "cpus": self.cpus,
        }

    def open(self):
        if not venus.LAB.is_dir():
            raise RuntimeError("Build the Venus runtime before enabling Keep ready")
        lock = self.stack.enter_context((venus.LAB / "lock").open("a"))
        # Each game has an independent worker. Exclude the standalone lab
        # but serialize only the initial template read or rebuild.
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        runtime = runtime_path(self.program)
        if not runtime.is_file():
            raise RuntimeError("Build the Venus runtime before enabling Keep ready")
        self.build_lock = self.stack.enter_context((venus.LAB / "template.lock").open("a"))
        fcntl.flock(self.build_lock, fcntl.LOCK_EX)
        args = venus.arguments([])
        vx = gpu_tools("venus_vm")
        self.template = Template(vx, runtime)
        self.workers = self.stack.enter_context(ExitStack())
        if self.shared != "off" and not self.point:
            from tools.launcher.range_shared import STORE

            self.point = self.stack.enter_context(STORE.pinned())
        if self.point:
            fcntl.flock(self.build_lock, fcntl.LOCK_UN)
            self.template.path = self.point.folder
            try:
                self.use_template()
                return
            except Exception:
                self.leave_point()
            fcntl.flock(self.build_lock, fcntl.LOCK_EX)
        self.open_ordinary(vx, args, runtime)

    def leave_point(self):
        """Stop using a generation which does not start. The ordinary disk still can."""
        logging.warning("Starting Vector Range without shared shaders", exc_info=True)
        self.point.invalidate()
        self.point, self.vm = None, None
        self.cached = False
        self.workers.close()
        self.template.path = self.template.ordinary

    def start_ordinary(self):
        """Replace a failed shared start within the same launch."""
        self.leave_point()
        fcntl.flock(self.build_lock, fcntl.LOCK_EX)
        self.open_ordinary(self.template.vx, venus.arguments([]), runtime_path())
        self.prepare()
        self.start_copy()

    def open_ordinary(self, vx, args, runtime):
        if self.build is None and self.template.valid():
            if self.prepared_only and not self.template.private_boot:
                raise RuntimeError("Expected a prepared private Range boot")
            self.use_template()
            fcntl.flock(self.build_lock, fcntl.LOCK_UN)
            return
        if self.prepared_only:
            raise RuntimeError("Expected a prepared Range template")
        if self.build is not None:
            # This disk never becomes the ordinary one. Let players start.
            fcntl.flock(self.build_lock, fcntl.LOCK_UN)
        args.vmm = self.template.vmm
        self.worker = self.workers.enter_context(venus.guest(vx, args))
        self.builder = vx.VM
        self.worker.write(self.builder, runtime, "/opt/venus/runtime.tar.zst")
        self.worker.script(self.builder, venus.START, "Wine initialization", timeout=120)

    def use_template(self):
        needs = (
            {
                "memory": self.memory,
                "hostmem": self.title.kind.hostmem,
                "internet": self.title.internet,
            }
            if self.title
            else {}
        )
        self.worker = self.workers.enter_context(self.template.worker(**needs))
        self.disk = self.template.vx.VM
        self.cached = True

    def prepare(self):
        if not self.cached:
            self.prepare_disk()
        if self.program:
            self.prepare_game()
            if self.program.shader_cache:
                self.prepare_shaders()

    def prepare_game(self):
        if self.title:
            return self.prepare_title()
        # Freeze the exact host-selected files for this reservation. Clean
        # copies after End never include a previous game's saves.
        if self.template.game_volumes and volumes_available():
            if not self.cached and self.template.valid():
                # The builder's own worker has a full disk, not a ticket.
                self.workers.close()
                self.use_template()
            if self.cached and self.prepare_volume():
                return
        self.archive = self.worker.home / "portable.tar"
        self.program.pack(self.archive)
        self.build_id = archive_identity(self.archive, self.program.executable.name)

    def prepare_title(self):
        if not self.template.game_volumes or not titles.available():
            raise RuntimeError("Titles need a VMM with game volumes, e2fsprogs, bubblewrap and xwd")
        # A first import reads the whole game. Finish before starting a worker
        # so that the host's file cache is free again for the GPU.
        self.workers.close()
        self.volume = self.stack.enter_context(closing(Images(venus.LAB / "titles").prepare(self.title)))
        if not self.template.valid():
            raise RuntimeError("The prepared Windows runtime changed. Try again.")
        self.use_template()
        self.data = self.template.attach_game(self.worker, self.volume.image)
        self.build_id = self.volume.identity

    def prepare_volume(self):
        games = Games(venus.LAB / "portable-games")
        try:
            self.volume = self.stack.enter_context(closing(games.prepare(self.program)))
        except (OSError, subprocess.SubprocessError):
            # Small games can still use an archive inside the guest.
            sizes = (info.st_size for _, _, info in self.program.entries(max_bytes=1 << 62))
            if sum(sizes) > portable.MAX_BYTES:
                raise
            logging.warning("Will copy this game into each VM instead", exc_info=True)
            return False
        self.data = self.template.attach_game(self.worker, self.volume.image)
        self.build_id = self.volume.identity
        return True

    def prepare_disk(self):
        worker, vm = self.worker, self.builder
        chosen = "" if self.build is None else f"echo {int(self.build)} > /opt/venus/effects\n"
        result = worker.script(vm, chosen + PREPARE, "shader preparation", timeout=80)
        if (
            "Finished shader pass" not in result
            or "Found device: Virtio-GPU Venus (NVIDIA" not in result
            or "three 640x360 frames verified and presented" not in result
        ):
            raise RuntimeError("The offline range did not pass the D3D and shader checks")
        self._check_memory(vm)
        disk = worker.record("machines", vm)["disk"]
        worker.api(f"machines/{vm}/stop", {})
        worker.api(f"machines/{vm}", delete=True)
        if worker.record("disks", disk)["machine"]:
            raise RuntimeError("The prepared disk is still in use")
        self.disk = disk
        if disk == vm and self.build is None:
            try:
                self.template.save(worker)
                self.published_range = not self.program and self.template.private_boot
            except (OSError, subprocess.SubprocessError):
                logging.warning("Could not keep the offline template for next time", exc_info=True)
        fcntl.flock(self.build_lock, fcntl.LOCK_UN)

    def prepare_shaders(self):
        cache = ShaderCache(
            venus.LAB / "portable-shaders", self.program, self.build_id, self.template.version
        )
        self.shaders = cache.load()
        if self.shaders:
            return
        # An unattended launch in its own disposable VM. The game never
        # sees a player, and this disk never supplies a player machine.
        try:
            self.start_copy(build=True)
            self.shaders = Shaders.collect(self.worker, self.vm)
        finally:
            if self.vm:
                self.discard()
        if self.shaders:
            try:
                cache.save(self.shaders)
            except OSError:
                logging.warning("Could not keep startup shaders for next time", exc_info=True)

    def start_copy(self, *, build=False):
        if self.vm or not self.disk:
            raise RuntimeError("Expected one detached template and no player")
        if self.published_range:
            # An offline preparation ends before this point. For the first
            # actual player, retire the full builder catalog and boot from
            # the same private mapping that subsequent players will use.
            self.published_range = False
            fcntl.flock(self.build_lock, fcntl.LOCK_SH)
            try:
                if self.template.valid():
                    self.worker = self.disk = None
                    self.workers.close()
                    self.use_template()
            finally:
                fcntl.flock(self.build_lock, fcntl.LOCK_UN)
        worker = self.worker
        vm = ("portable-" if self.program else "range-") + secrets.token_hex(6)
        subprocess.run(
            [worker.home / "bin/vx", "disk", "copy", self.disk, "--name", vm],
            env={**os.environ, "VIRTAX_LOCAL_SOCKET": str(worker.home / "control.sock")},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            check=True,
            timeout=60,
        )
        worker.api(
            "machines",
            {
                "name": vm,
                "disk": vm,
                **({"data": self.data} if self.data else {}),
                "network": "graphics",
                "cpus": self.cpus,
                "memory_mib": self.memory,
                "command": [
                    "/bin/sh",
                    "-ec",
                    ("" if self.markers else "export VIRTAX_PLAYER=1\n")
                    + ("export VIRTAX_PORTABLE=1\n" if self.program else "")
                    + self.weather_script()
                    + START_COPY,
                ],
            },
        )
        self.vm = vm
        if self.program:
            self.program.stage(
                worker, vm, archive=self.archive, volume=self.volume, build=build, shaders=self.shaders
            )

    def weather_script(self):
        if not self.weather:
            return ""
        chosen = str(self.point.effects if self.point else 0)
        if self.review is not None:
            chosen += f" {int(self.review)}"
        return f"echo {chosen} > /opt/venus/effects\n"

    def create(self):
        """Boot a clean copy. prime() verifies it before it can be paused or offered."""
        self.found, self.offered, self.paused, self.entered = 0, False, False, False
        try:
            self.start_copy()
        except Exception:
            if not self.point:
                raise
            self.start_ordinary()
        self.connect_video()

    def connect_video(self):
        path = self.worker.home / "machines" / self.vm / "gamecast.sock"
        self.video = RangeVideo(path if path.is_socket() else None)

    def check_copy(self):
        worker, vm = self.worker, self.vm
        try:
            result = worker.script(vm, CHECK_COPY, "start Windows game", timeout=60)
            boot_id, _, transport = result.strip().partition("\n")
        except Exception:
            # A new runtime or a failed graphics check must never leave a
            # broken template permanently selected on subsequent attempts.
            if not self.program and not self.prepared_only:
                fcntl.flock(self.build_lock, fcntl.LOCK_EX)
                try:
                    if self.template.valid():
                        self.template.invalidate()
                finally:
                    fcntl.flock(self.build_lock, fcntl.LOCK_UN)
            raise
        if not boot_id or boot_id == self.boot_id:
            raise RuntimeError("Expected a new player VM")
        self.boot_id = boot_id
        self._check_memory(vm)
        if self.title:
            self.wait_for_picture()
        if self.shaders:
            self.hits = int(worker.script(vm, SHADER_HITS, "startup shader hits", timeout=5) or 0)
        return transport == "vsock"

    def wait_for_picture(self):
        """Large titles load for a while. Offer one that failed to draw anyway."""
        for _ in range(DRAWN_SECONDS // 20):
            state = self.worker.script(
                self.vm,
                "cd /opt/venus\nfor i in $(seq 1 100); do\n"
                "if test -e failed; then tail -25 app.log program.log >&2; exit 1; fi\n"
                "if test -e drawn; then echo drawn; exit 0; fi\nsleep .2\ndone",
                "first picture",
                timeout=30,
            )
            if state.strip() == "drawn":
                return
        logging.warning("This title has not drawn a picture yet")

    def keep_saves(self):
        """Ask the guest for its saves once, before its disk disappears."""
        if not self.title or not self.entered:
            return
        self.entered = False
        try:
            if self.paused:
                self.resume()
                self.entered = False
            self.title.collect(self.worker, self.vm)
        except Exception:
            logging.exception("Could not keep this session's saves. The previous ones remain.")

    async def prime(self, **settings):
        try:
            await self.verify(**settings)
        except Exception:
            if not self.point:
                raise
            await self.video.close()
            await asyncio.to_thread(self.start_ordinary)
            self.connect_video()
            await self.verify(**settings)
        self.offered = True

    async def verify(self, **settings):
        # The dedicated socket can initialize NVENC on a discarded host
        # frame while Wine boots. The first guest credit must wait for the
        # GPU, shader, memory and fresh-boot checks.
        if self.video.direct and not self.program:
            async with asyncio.TaskGroup() as group:
                group.create_task(self.video.prepare(self.worker, self.vm, paused=True, **settings))
                checked = group.create_task(asyncio.to_thread(self.check_copy))
            direct = checked.result()
        else:
            direct = await asyncio.to_thread(self.check_copy)
        if not direct:
            self.video.direct = None
        if not self.video.direct or not self.video.key:
            await self.video.prepare(self.worker, self.vm, **settings)
        if not self.program:
            await self.video.capture_opening()

    async def prepare_resume(self, **settings):
        await self.video.prepare(self.worker, self.vm, paused=True, **settings)

    def _check_memory(self, vm):
        if self.worker.script(vm, venus.OOM_COUNT, "memory check", timeout=5).strip() != "0":
            raise RuntimeError("The VM ran out of memory")

    def discovered(self):
        """Read which known variants this guest met. Nothing else leaves its disk."""
        if self.shared != "contribute" or not self.offered or self.paused:
            return
        try:
            seen = self.worker.script(self.vm, DISCOVERED, "shader discoveries", timeout=3)
            if not re.fullmatch(r"(?:[12]\n){0,2}", seen):
                raise ValueError("Unexpected shader report")
            mask = sum({1 << int(line) - 1 for line in seen.split()})
            if new := mask & ~self.found:
                from tools.launcher.range_shared import STORE

                self.found |= new
                STORE.submit(new)
        except Exception:
            # A stopped or hostile guest only loses its own contribution.
            logging.warning("Could not record a shader discovery", exc_info=True)

    def pause(self):
        self.discovered()
        self.worker.api(f"machines/{self.vm}/pause", {})
        if self.worker.record("machines", self.vm)["phase"] != "paused":
            raise RuntimeError("The game VM did not pause")
        self.paused = True

    def resume(self):
        self.worker.api(f"machines/{self.vm}/resume", {})
        self.paused = False
        self.entered = True

    def running(self):
        # The guest app leaves a failure marker if the game, relay or
        # private audio service exits, including a user closing the game.
        status = self.worker.script(
            self.vm, "test -e /opt/venus/failed || echo running", "game status", timeout=5
        )
        return status.strip() == "running"

    def usage(self):
        return self.worker.script(self.vm, READ_USAGE, "VM counters", timeout=3)

    async def stream(self, ws, **settings):
        await self.video.stream(self.worker, self.vm, ws, desktop=bool(self.program), **settings)

    def discard(self):
        # No files from this disk can re-enter the template.
        vm = self.vm
        if not vm or vm == self.disk:
            raise RuntimeError("No player disk")
        self.discovered()
        self.keep_saves()
        self.worker.api(f"machines/{vm}/force-stop", {})
        self.worker.api(f"machines/{vm}", delete=True)
        self.worker.api(f"disks/{vm}", delete=True)
        self.vm = None

    def close(self):
        # Ending a game without keeping it ready comes straight here.
        if self.vm:
            self.discovered()
            self.keep_saves()
        # The private worker also handles partial starts and failed boots.
        self.stack.close()
