"""Play one generated multi-GiB game in two real Virtax VMs at the same time.

The game is our own DXVK fixture with incompressible generated assets. It goes
beyond both limits of the archive import: total size and number of files. Every
asset is read back inside the guests, and neither VM may see the other's writes.
"""

import argparse
import hashlib
import json
import random
import re
import shutil
import tempfile
import time
from pathlib import Path

from tools import venus
from tools.launcher import portable
from tools.launcher.compat import LOGS
from tools.launcher.portable import Portable
from tools.launcher.vm_demo import check_idle
from tools.launcher.windows_vm import WindowsMachine

GAME = "/opt/venus/launch"
SMALL = 9000
# One digest over every asset, in a fixed order, read through the guest kernel.
READ = f"""cd {GAME}/Assets
echo 3 > /proc/sys/vm/drop_caches
start=$(date +%s%N)
sum=$(find pack small -type f | LC_ALL=C sort | xargs -d '\\n' cat | sha256sum | cut -d' ' -f1)
echo "$sum $((($(date +%s%N) - start) / 1000000))"
"""
MOUNTED = f"readlink {GAME}; findmnt -no FSTYPE --mountpoint /data"


def generate(root, gib):
    """Write the assets. Return the digest a guest must reproduce."""
    source = venus.LAB / "portable-check.exe"
    if not source.is_file():
        raise SystemExit("Run bash tools/windows/venus-build.sh first")
    shutil.copyfile(source, root / "Volume check.exe")
    assets = root / "Assets"
    for name in ("Saves", "pack", "small"):
        (assets / name).mkdir(parents=True)
    (assets / "example.txt").write_text("demo")
    digest = hashlib.sha256()
    dice = random.Random(4731)
    for index in range(gib * 2):
        with (assets / f"pack/{index:03}.bin").open("wb") as file:
            for _ in range(512):
                block = dice.randbytes(1 << 20)
                digest.update(block)
                file.write(block)
    for index in range(SMALL):
        data = dice.randbytes(1 + index % 9000)
        digest.update(data)
        (assets / f"small/{index:05}.bin").write_bytes(data)
    return digest.hexdigest()


def pages(machine):
    """Resident memory of this VM's process in MiB. "written" is its changed disk pages."""
    for process in Path("/proc").glob("[0-9]*"):
        try:
            command = (process / "cmdline").read_bytes()
            if b"--gamecast-data" not in command or machine.vm.encode() not in command:
                continue
            fields = dict(re.findall(r"^(\w+):\s+(\d+) kB", (process / "status").read_text(), re.MULTILINE))
        except OSError:
            continue
        names = {"written": "RssAnon", "shared": "RssFile", "ram": "RssShmem"}
        return {name: int(fields[field]) >> 10 for name, field in names.items()}
    raise RuntimeError("The VM's process is missing")


def run(gib, results):
    check_idle()
    with tempfile.TemporaryDirectory(prefix="volume-game-", dir=venus.LAB) as folder:
        root = Path(folder)
        expected = generate(root, gib)
        program = Portable.parse({"exe": str(root / "Volume check.exe"), "include": ["Assets"]})
        entries = list(program.entries(max_bytes=1 << 62, max_files=1 << 30))
        assert sum(info.st_size for *_, info in entries) > portable.MAX_BYTES
        assert len(entries) > portable.MAX_FILES
        machines = [WindowsMachine(program=program) for _ in range(2)]
        folder = None
        try:
            for name, machine in zip("ab", machines, strict=True):
                machine.open()
                start = time.monotonic()
                machine.prepare()
                results[f"prepare_{name}_s"] = round(time.monotonic() - start, 2)
            first, second = machines
            folder = first.volume.folder
            assert first.volume.image == second.volume.image and first.archive is None
            stamp = first.volume.image.stat()
            for name, machine in zip("ab", machines, strict=True):
                start = time.monotonic()
                boot(machine)
                results[f"start_{name}_s"] = round(time.monotonic() - start, 2)
            check(machines, expected, results)
            relaunch(first, results)
            after = first.volume.image.stat()
            assert (stamp.st_mtime_ns, stamp.st_ctime_ns) == (after.st_mtime_ns, after.st_ctime_ns)
            assert not any((root / "Assets/Saves").iterdir())
        finally:
            for machine in machines:
                machine.close()
            if folder:
                shutil.rmtree(folder)
    results["gib"], results["files"] = gib, len(entries)


def script(machine, text, timeout=120):
    return machine.worker.script(machine.vm, text, "volume check", timeout=timeout).strip()


def boot(machine):
    machine.start_copy()
    try:
        machine.check_copy()
    except Exception:
        print(script(machine, LOGS))
        raise


def check(machines, expected, results):
    first, second = machines
    for name, machine in zip("ab", machines, strict=True):
        assert script(machine, MOUNTED).split() == ["/data/game", "ext4"]
        digest, ms = script(machine, READ).split()
        assert digest == expected, "An asset differs inside the VM"
        results[f"read_{name}_ms"] = int(ms)
        results[f"memory_{name}_mib"] = pages(machine)
    # Overwrite, delete and create in one VM. The other keeps the originals.
    change = f"""cd {GAME}/Assets
echo "only in $1" > Saves/private.txt
echo changed > small/00001.bin
rm small/00002.bin pack/000.bin
sync"""
    first.worker.script(first.vm, change, "change game files", "a")
    script(second, f"cd {GAME}/Assets; test ! -e Saves/private.txt; test -e pack/000.bin")
    assert script(second, READ).split()[0] == expected, "A VM saw another VM's writes"
    # A full disk is an error inside the game. The host stays bounded.
    full = f"cd {GAME}; dd if=/dev/zero of=fill bs=1M count=8192 2>&1 || true; stat -c %s fill; rm fill"
    text = script(second, full)
    assert "No space left" in text, text
    results["writable_mib"] = int(text.splitlines()[-1]) >> 20
    results["memory_full_mib"] = pages(second)


def relaunch(machine, results):
    machine.discard()
    start = time.monotonic()
    boot(machine)
    results["relaunch_s"] = round(time.monotonic() - start, 2)
    script(machine, f"cd {GAME}/Assets; test ! -e Saves/private.txt; test -e pack/000.bin")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gib", type=int, default=3, help="size of the generated assets")
    results = {}
    try:
        run(parser.parse_args().gib, results)
    finally:
        print(json.dumps(results))
    print("A multi-GiB game, shared read-only pages, private writes and a clean relaunch passed")
