"""Open only the requested local files in host-approved directories."""

import os
import stat
from contextlib import contextmanager


@contextmanager
def directory(path, *, parent=None):
    handle = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        yield handle
    finally:
        os.close(handle)


def open_regular(folder, filename):
    """Return an owned stream for a regular file with exactly one link."""
    if "/" in filename or filename in ("", ".", ".."):
        raise FileNotFoundError
    # Game folders may contain links, devices and named pipes. Check before
    # opening, then verify the file actually opened in the pinned directory.
    expected = os.stat(filename, dir_fd=folder, follow_symlinks=False)
    if not stat.S_ISREG(expected.st_mode) or expected.st_nlink != 1:
        raise FileNotFoundError
    handle = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    try:
        actual = os.fstat(handle)
        if not os.path.samestat(expected, actual) or actual.st_nlink != 1:
            raise FileNotFoundError
        return os.fdopen(handle, "rb")
    except BaseException:
        os.close(handle)
        raise
