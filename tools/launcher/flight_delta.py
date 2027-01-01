"""Changed pages of a played Slipstream checkpoint against its prepared opening.

Hardware experiments only. A file is readable only with the exact opening it
was written against, and the caller must check the whole file's digest first.
"""

import hashlib
import os
import shutil
import struct
import zlib

from serve.library import StorageFull
from tools.launcher.flight_cache import FILES

PAGE = 4096
STRIPE = 256 * PAGE
MAGIC = b"flight-pages-1\0\0"
U64 = struct.Struct("<Q")
U16 = struct.Struct("<H")
MAX_FILE = 2 << 30


def check(ok, reason="Damaged page archive"):
    if not ok:
        raise ValueError(reason)


def write(folder, base, path, *, maximum, reserve):
    """Store changed pages in order, then each component's size and full digest."""
    if shutil.disk_usage(path.parent).free < maximum + reserve:
        raise StorageFull("Not enough free space for a page archive")
    changed = {}
    with path.open("xb") as out:
        os.fchmod(out.fileno(), 0o600)

        def put(data):
            if out.tell() + len(data) > maximum:
                raise StorageFull("The page archive reached its limit")
            out.write(data)

        put(MAGIC)
        for name in FILES:
            size = (folder / name).stat().st_size
            check(0 < size <= MAX_FILE, "Unexpected checkpoint component")
            put(U64.pack(size))
            digest, count = hashlib.sha256(), 0
            with (folder / name).open("rb") as source, (base / name).open("rb") as clean:
                for start in range(0, size, STRIPE):
                    raw, peer = source.read(STRIPE), clean.read(STRIPE)
                    check(len(raw) == min(STRIPE, size - start), "Checkpoint changed during capture")
                    digest.update(raw)
                    if raw == peer:
                        continue
                    for i in range(0, len(raw), PAGE):
                        page = raw[i : i + PAGE]
                        if page != peer[i : i + PAGE]:
                            packed = zlib.compress(page, level=1)
                            body = packed if len(packed) < len(page) else page
                            put(U64.pack(start + i) + U16.pack(len(body)) + body)
                            count += len(page)
            # The size can never be a page offset, so it ends the list.
            put(U64.pack(size) + digest.digest())
            changed[name] = count
        out.flush()
        os.fsync(out.fileno())
    return changed


def unpack(body, size):
    if len(body) == size:
        return body
    stream = zlib.decompressobj()
    try:
        page = stream.decompress(body, size + 1)
    except zlib.error:
        raise ValueError("Damaged page archive") from None
    check(len(page) == size and stream.eof and not stream.unused_data)
    return page


def apply(path, folder):
    """Rebuild in a private copy of the opening. Every component must match in full."""
    with path.open("rb") as file:

        def read(size):
            data = file.read(size)
            check(len(data) == size)
            return data

        check(read(len(MAGIC)) == MAGIC)
        for name in FILES:
            (size,) = U64.unpack(read(8))
            check(0 < size <= MAX_FILE)
            # Never follow a link out of the private copy.
            fd = os.open(folder / name, os.O_RDWR | os.O_NOFOLLOW)
            with os.fdopen(fd, "r+b") as result:
                check(os.fstat(fd).st_nlink == 1, "Expected a private copy")
                result.truncate(size)
                last = -1
                while (offset := U64.unpack(read(8))[0]) != size:
                    check(last < offset < size and offset % PAGE == 0)
                    length, (stored,) = min(PAGE, size - offset), U16.unpack(read(2))
                    check(0 < stored <= length)
                    result.seek(offset)
                    result.write(unpack(read(stored), length))
                    last = offset
                result.flush()
                result.seek(0)
                actual = hashlib.file_digest(result, "sha256").digest()
            check(actual == read(32), "The rebuilt checkpoint does not match")
        check(not file.read(1))
