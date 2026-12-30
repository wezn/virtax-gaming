"""Predict an integer camera pan. Only the subsequent full RGB comparison is authoritative."""

import re

from PIL import Image, ImageChops

# Look in different parts of the playfield to avoid relying on a fixed HUD or
# on a single moving sprite. The search is bounded even on an unrelated scene.
ANCHORS = ((342, 216), (857, 477), (691, 318), (271, 498), (983, 192), (539, 417))


def stationary(delta):
    with delta.resize((16, 9), Image.Resampling.NEAREST) as sample:
        return next((n for n, color in sample.getcolors() if color == (0, 0, 0)), 0)


def displacement(base, raw, header):
    stride = base.width * 3
    votes = set()
    for x, y in ANCHORS:
        with base.crop((x, y, x + 24, y + 1)) as row:
            marker = row.tobytes()
        center = header + y * stride + x * 3
        if marker == marker[:3] * 24 or raw.startswith(marker, center):
            continue
        # Try horizontal scrolling first. Search only nearby rows for a
        # vertical pan. A row crossing, channel mismatch or duplicate can
        # only lead to a rejected guess or a larger residual patch.
        at = raw.find(marker, center - 192 * 3, center + (192 + 24) * 3)
        if at < 0:
            at = raw.find(marker, center - 128 * stride - 192 * 3, center + 128 * stride + (192 + 24) * 3)
        if at < 0 or (at - header) % 3:
            continue
        line, col = divmod((at - header) // 3, base.width)
        offset = col - x, line - y
        if abs(offset[0]) > 192 or abs(offset[1]) > 128:
            continue
        if offset in votes:
            return offset
        votes.add(offset)
    return None


def predict(image, base, raw, header, delta):
    # A one-pixel pan on a gradient can leave over half the pixels equal.
    matches = stationary(delta)
    if matches >= 126:
        return None
    offset = displacement(base, raw, header)
    if offset:
        # Keep the original pixels at the newly exposed edges, just as the
        # browser does. Include any difference there in the lossless update.
        with base.copy() as shifted:
            shifted.paste(base, offset)
            residual = ImageChops.difference(image, shifted)
        # Keep the prediction only if it explains at least two thirds of
        # the sampled picture and improves on the stationary reference.
        if stationary(residual) >= max(96, matches + 16):
            return offset, residual
        residual.close()
    return None


def gap(delta, rect):
    """Find a wide band with no corrections, e.g. between a HUD and a new edge."""
    if (rect[2] - rect[0]) * (rect[3] - rect[1]) <= 32 * 1024:
        return None
    best, saving = None, 0.4
    for axis, projection in enumerate(delta.getprojection()):
        # A zero in a projection means every pixel in that row or column
        # is an exact match, even if its neighbours differ by just one bit.
        occupied = bytes(projection[rect[axis] : rect[axis + 2]])
        for match in re.finditer(rb"\x00{32,}", occupied):
            length = match.end() - match.start()
            if length > saving * len(occupied):
                best, saving = (axis, match.start(), length), length / len(occupied)
    return best


def crop(image, rect, gap):
    """Pack two strips together without resampling or sending the gap."""
    if not gap:
        return image.crop(rect)
    axis, at, skip = gap
    first, last = list(rect), list(rect)
    first[axis + 2] -= skip
    last[axis] += at + skip
    packed = image.crop(first)
    with image.crop(last) as strip:
        packed.paste(strip, (at, 0) if axis == 0 else (0, at))
    return packed
