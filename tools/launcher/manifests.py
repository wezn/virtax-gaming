"""Read game titles only, from host-approved Steam and Prism directories."""

import hashlib
import os
import re
import stat
from contextlib import contextmanager

_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


@contextmanager
def _directory(path, *, parent=None):
    handle = os.open(path, _DIRECTORY, dir_fd=parent)
    try:
        yield handle
    finally:
        os.close(handle)


def _text(folder, filename, limit):
    # A writable games folder can contain links, devices and named pipes.
    # Pin each directory and open the leaf relative to that same descriptor.
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    expected = os.stat(filename, dir_fd=folder, follow_symlinks=False)
    if not stat.S_ISREG(expected.st_mode) or expected.st_nlink != 1:
        return None
    handle = os.open(filename, flags, dir_fd=folder)
    try:
        if not os.path.samestat(expected, os.fstat(handle)):
            return None
        return os.read(handle, limit).decode("utf-8", errors="replace")
    finally:
        os.close(handle)


def steam(directory, only=None):
    with _directory(directory) as root:
        for filename in sorted(os.listdir(root)):
            match = re.fullmatch(r"appmanifest_([1-9][0-9]{0,9})\.acf", filename)
            if not match:
                continue
            number = match[1]
            if only is not None and "steam-" + number not in only:
                continue
            try:
                text = _text(root, filename, 8192)
            except OSError:
                continue
            if not text:
                continue
            app_id = re.search(r'"appid"\s+"([^"]*)"', text, re.I)
            if app_id and app_id[1] != number:
                continue
            title = re.search(r'"name"\s+"([^"\r\n]+)"', text, re.I)
            if title and not title[1].lower().startswith(("steam linux runtime", "proton ", "steamworks ")):
                yield number, title[1]


def prism_id(folder):
    return "mc-" + hashlib.sha256(folder.encode()).hexdigest()[:16]


def prism(directory, only=None, *, legacy=False):
    with _directory(directory) as root:
        for folder in sorted(os.listdir(root)):
            if folder.startswith(("-", ".")) or not folder.isprintable():
                continue
            if only is not None and prism_id(folder) not in only:
                continue
            try:
                with _directory(folder, parent=root) as instance:
                    text = _text(instance, "instance.cfg", 16384)
            except OSError:
                continue
            if text is None:
                continue
            title = re.search(r"(?m)^name=([^\r\n]+)", text)
            if title:
                yield folder, title[1]
            elif legacy:
                yield folder, folder
