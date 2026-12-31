"""Check independent cached Windows game boots on a local GPU worker."""

import hashlib
import os
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from tools.launcher.vm_demo import check_idle
from tools.launcher.windows_vm import WindowsMachine

MARKER = "/opt/venus/history.test"


@contextmanager
def worker():
    check_idle()
    vm = WindowsMachine()
    try:
        vm.open()
        vm.prepare()
        yield vm
    finally:
        vm.close()


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").digest()


def launch(vm):
    check_idle()
    start = time.monotonic()
    vm.create()
    vm.check_copy()
    seconds = time.monotonic() - start
    assert vm.cached and vm.template.valid()
    assert not list((vm.worker.home / "images").glob("*/base.ext4"))
    vm.worker.script(vm.vm, 'test ! -e "$1"', "clean game", MARKER)
    disk = vm.worker.home / "disks" / vm.vm / "volume.ext4"
    info = disk.stat()
    if vm.template.private_boot:
        assert info.st_size == 512 and disk.read_bytes().startswith(b"VIRTAX-GAMECAST-1\n")
    else:
        assert info.st_size == 4096 << 20
    print(
        f"{vm.details['start']}, booted in {seconds:.2f}s, local disk file uses {info.st_blocks // 2} KiB"
    )
    return vm.boot_id


def run():
    # Warm the builder if necessary, then leave it completely before any
    # player tests. Every launch below must use the detached template.
    with worker() as builder:
        assert builder.template.valid()
        base = builder.template.path / "volume.ext4"
    original = digest(base)
    with tempfile.TemporaryDirectory() as tmp, worker() as first, worker() as second:
        source = Path(tmp) / "data"
        a, b = os.urandom(65537), os.urandom(131073)
        first_id = launch(first)
        source.write_bytes(a)
        first.worker.write(first.vm, source, MARKER)
        first.worker.script(first.vm, "sync", "flush first game")
        first.pause()
        second_id = launch(second)
        source.write_bytes(b)
        second.worker.write(second.vm, source, MARKER)
        second.worker.script(second.vm, "sync", "flush second game")
        second.pause()
        first.resume()
        assert first.worker.read(first.vm, MARKER) == a
        first.discard()
        replacement_id = launch(first)
        assert len({first_id, second_id, replacement_id}) == 3
        second.resume()
        assert second.worker.read(second.vm, MARKER) == b
        first.discard()
        second.discard()
    assert digest(base) == original
    print("Pause preserved both writes. A fresh game saw neither. The complete template is unchanged.")


if __name__ == "__main__":
    os.umask(0o077)
    run()
