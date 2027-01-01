"""Vector Range's backgrounds, prepared on a clean builder's stopped disk.

Venus cannot save a running Vulkan guest, so this is not a VM snapshot. Each
player boots a private copy-on-write disk. It holds the game's DXBC and
DXVK's intermediate shaders. Every boot creates its own Vulkan pipelines, in
its own Vulkan context, before the opening frame.
"""

import asyncio
import re
from contextlib import closing
from functools import lru_cache

from tools import venus
from tools.launcher import community, vulkan_ids
from tools.launcher.range_cache import FILES, Template, copy_files
from tools.launcher.windows_vm import WindowsMachine, runtime_path
from tools.launcher.worker import gpu_tools

PICTURES = """cd /opt/venus/game
for i in $(seq 1 200); do
    if test "$(grep -c '^Picture ' aim.log)" -ge 3; then break; fi
    sleep .05
done
grep -E '^(Picture|Found effect) ' aim.log
echo "Hits $(grep -c 'Shader cache hit: fs[.]' aim.log)"
echo "Random $(head -c 32 /dev/urandom | sha256sum | head -c 64)"
"""


@lru_cache(maxsize=1)
def vulkan(driver):
    """The driver's UUIDs only change with its version, which names this result."""
    return vulkan_ids.identities()


def report(text, variants):
    """Read a clean test VM's own log. No player machine is ever asked for this."""
    pictures = dict(re.findall(r"^Picture ([0-9]) ([0-9a-f]{16})$", text, re.MULTILINE))
    if "0" not in pictures:
        raise RuntimeError("Vector Range did not draw its test pictures")
    found = {int(n) for n in re.findall(r"^Found effect ([0-9]) ", text, re.MULTILINE)}
    return (
        pictures.pop("0"),
        {variants[int(n) - 1]: value for n, value in sorted(pictures.items())},
        sum(1 << n - 1 for n in found),
        int(re.search(r"^Hits ([0-9]+)$", text, re.MULTILINE)[1]),
        re.search(r"^Random ([0-9a-f]{64})$", text, re.MULTILINE)[1],
    )


async def blocking(operation, *args):
    """Finish the current VM step before a cancelled builder cleans up after it."""
    task = asyncio.create_task(asyncio.to_thread(operation, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.wait([task])
        raise


class RangeStore(community.Store):
    title = "range"
    # The bit order matches effects[] in tools/windows/aim.c.
    variants = ("nebula", "ember")
    files = FILES
    # The ordinary clean disk already holds the startup shaders.
    startup = False
    build_seconds = 600

    def game_build(self):
        # The packed game has no separate file on the host. A new package is a new build.
        return community.digest(community.stamp(runtime_path()))

    def template(self):
        return Template(gpu_tools("venus_vm"), runtime_path())

    def identity(self):
        version = self.template().version
        return {**version, "vulkan": vulkan(version["driver"])}

    def validate(self, path, name, effects):
        if not self.template().is_builder_disk(path):
            raise ValueError("Unexpected shared Vector Range disk")

    def review(self, machine, mask):
        machine.start_copy()
        machine.check_copy()
        return report(
            machine.worker.script(machine.vm, PICTURES, "test pictures", timeout=20), self.variants
        )

    def reproduce(self, effects, expected):
        # Compile each variant on first use, as the player did.
        with closing(WindowsMachine(review=effects)) as cold:
            cold.open()
            cold.prepare()
            opening, pictures, found, _, _ = self.review(cold, effects)
        if found != effects or len({opening, *pictures.values()}) != effects.bit_count() + 1:
            raise RuntimeError("The clean builder could not reproduce these variants")
        with closing(WindowsMachine(build=effects)) as builder:
            builder.open()
            builder.prepare()
            disk = builder.worker.home / "disks" / builder.disk
            opening = community.digest(opening)
            return self.save(
                lambda path: copy_files(disk, path), builder.disk, opening, effects, expected, pictures
            )

    def check(self, path, expected):
        """Two private disks on separate networks must draw without compiling."""
        point = self.open(path, expected)
        with (
            closing(WindowsMachine(point=point, review=point.effects)) as first,
            closing(WindowsMachine(point=point, review=point.effects)) as second,
        ):
            draws = set()
            for machine in (first, second):
                machine.open()
                opening, pictures, found, hits, random = self.review(machine, point.effects)
                if (
                    machine.point is not point
                    or community.digest(opening) != point.opening
                    or pictures != point.pictures
                    or found
                    or hits < 1 + point.effects.bit_count()
                ):
                    raise RuntimeError("A disk copy did not keep every shared shader")
                draws.add(random)
            if len(draws) != 2 or first.boot_id == second.boot_id:
                raise RuntimeError("Two disk copies shared their identity")

    async def produce(self, effects, expected):
        return await blocking(self.reproduce, effects, expected)

    async def rehearse(self, path, expected):
        await blocking(self.check, path, expected)


STORE = RangeStore(venus.LAB / "community")


if __name__ == "__main__":
    from tools.launcher.flight_shared import main

    main(STORE)
