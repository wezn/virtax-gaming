"""Host-selected limits for private VM services sharing a Linux user manager."""

import fcntl
import os
import stat
from contextlib import contextmanager
from dataclasses import dataclass

TOTAL = "VIRTAX_GAME_VM_LIMIT"
KEPT = "VIRTAX_GAME_KEEP_LIMIT"


@dataclass(frozen=True)
class Limits:
    total: int
    kept: int

    def environment(self):
        return {TOTAL: self.total, KEPT: self.kept}


def configured():
    """Only the operator can configure this. Never use a viewer's request."""
    if TOTAL not in os.environ and KEPT not in os.environ:
        return None
    try:
        total = int(os.environ[TOTAL])
        kept = int(os.environ.get(KEPT, total))
        if 0 <= kept <= total <= 64 and total > 0:
            return Limits(total, kept)
    except (KeyError, ValueError):
        pass
    raise ValueError(f"Set {TOTAL} between 1 and 64 and {KEPT} between 0 and the VM limit.")


@contextmanager
def reserve(runtime, limits, *, keep):
    """Hold one slot through teardown, including every pause and Keep ready reset.

    Kept VMs can occupy the first slots. One-off games try the other end
    first and can borrow any remaining space. Never evict a live VM.
    """
    if limits is None:
        yield True
        return
    slots = range(limits.kept) if keep else reversed(range(limits.total))
    for index in slots:
        # Use a stable inode under the private user runtime directory. Leave
        # the empty file in place. Closing the descriptor releases the slot
        # even on a crash, and children must not inherit it across exec.
        path = runtime / f"virtax-game-slot-{index}.lock"
        flags = os.O_RDONLY | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(path, flags, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
                raise ValueError("Invalid VM reservation file")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            if not os.path.samestat(info, path.lstat()):
                raise ValueError("VM reservation changed")
            yield True
            return
        finally:
            os.close(fd)
    yield False
