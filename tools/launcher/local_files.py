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


def private(fd):
    """Only the service user may have access."""
    info = os.fstat(fd)
    if info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise PermissionError("Expected private player storage")
    return info


def private_entry(folder, name):
    """Distinguish a missing record from an unsafe link, pipe or shared file."""
    if "/" in name or name in ("", ".", ".."):
        raise ValueError("Invalid private filename")
    try:
        info = os.stat(name, dir_fd=folder, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or info.st_uid != os.geteuid()
        or info.st_mode & 0o077
        or info.st_dev != os.fstat(folder).st_dev
    ):
        raise PermissionError("Unsafe private file")
    return info


def private_bytes(folder, name, limit):
    if private_entry(folder, name) is None:
        return None
    with open_regular(folder, name) as source:
        private(source.fileno())
        raw = source.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("Invalid private record")
    return raw


def publish(folder, name, staging, raw):
    """Install one private record under the caller's writer lock."""
    private_entry(folder, name)
    if private_entry(folder, staging) is not None:
        os.unlink(staging, dir_fd=folder)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(staging, flags, 0o600, dir_fd=folder)
    try:
        with os.fdopen(fd, "wb") as file:
            if file.write(raw) != len(raw):
                raise OSError("Incomplete private write")
            file.flush()
            os.fsync(file.fileno())
        os.replace(staging, name, src_dir_fd=folder, dst_dir_fd=folder)
        os.fsync(folder)
    finally:
        try:
            os.unlink(staging, dir_fd=folder)
        except FileNotFoundError:
            pass
