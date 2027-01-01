"""Host-selected limits for private VM services sharing a Linux user manager."""

import fcntl
import os
import stat
from contextlib import contextmanager
from dataclasses import dataclass

TOTAL = "VIRTAX_GAME_VM_LIMIT"
KEPT = "VIRTAX_GAME_KEEP_LIMIT"
RESUME = "VIRTAX_GAME_RESUME_LIMIT"


@dataclass(frozen=True)
class Limits:
    total: int
    kept: int
    resume: int | None = None

    def environment(self):
        values = {TOTAL: self.total, KEPT: self.kept}
        if self.resume is not None:
            values[RESUME] = self.resume
        return values


def configured():
    """Only the operator can configure this. Never use a viewer's request."""
    if not any(key in os.environ for key in (TOTAL, KEPT, RESUME)):
        return None
    try:
        total = int(os.environ[TOTAL])
        kept = int(os.environ.get(KEPT, total))
        resume = int(os.environ[RESUME]) if RESUME in os.environ else None
        if 0 <= kept <= total <= 64 and total > 0 and (resume is None or 0 <= resume <= total):
            return Limits(total, kept, resume)
    except (KeyError, ValueError):
        pass
    raise ValueError(
        f"Set {TOTAL} between 1 and 64 and both {KEPT} and {RESUME} between 0 and the VM limit."
    )


@contextmanager
def reserve(runtime, limits, *, keep):
    """Charge every resident once and every kept game against its own limit.

    The next free VM slot may have any index after earlier games exit.
    Never move a running VM or infer its policy from that index.
    """
    if limits is None:
        yield True
        return
    permits = range(limits.kept) if keep else None
    with _reserve(runtime, "keep", permits) as admitted:
        if not admitted:
            yield False
            return
        with _reserve(runtime, "slot", range(limits.total)) as resident:
            yield resident


def reserve_resume(runtime, limits):
    """Only an unused encoder on a paused VM competes for these slots."""
    slots = None if limits is None or limits.resume is None else range(limits.resume)
    return _reserve(runtime, "resume", slots)


@contextmanager
def _reserve(runtime, pool, slots):
    if slots is None:
        yield True
        return
    for index in slots:
        # Use a stable inode under the private user runtime directory. Leave
        # the empty file in place. Closing the descriptor releases the slot
        # even on a crash, and children must not inherit it across exec.
        path = runtime / f"virtax-game-{pool}-{index}.lock"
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
