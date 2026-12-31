"""Read game titles only, from host-approved Steam and Prism directories."""

import hashlib
import os
import re

from tools.launcher.local_files import directory as _directory
from tools.launcher.local_files import open_regular


def _text(folder, filename, limit):
    with open_regular(folder, filename) as stream:
        return stream.read(limit).decode("utf-8", errors="replace")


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
            title = re.search(r"(?m)^name=([^\r\n]+)", text)
            if title:
                yield folder, title[1]
            elif legacy:
                yield folder, folder
