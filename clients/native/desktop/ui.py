"""Draw the app's pages and turn keyboard, mouse and controller input into choices.

Pages are plain data. One function builds each page from the current state, and
this module lays it out, paints it with Pillow and moves the focus. Sizes are in
units of a 1280 by 720 page and scale with the window.
"""

import math
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFont

ROOT = Path(__file__).parents[3]
FONTS = ROOT / "web/fonts"
# Covers of the built-in games. range.webp is examples/launcher/range.svg, drawn once.
COVERS = {
    "slipstream": ROOT / "examples/launcher/slipstream.png",
    "range": Path(__file__).parent / "assets/range.webp",
}
INK, DIM, MINT = (247, 249, 252), (157, 164, 180), (116, 240, 198)
BACK, PANEL, RAISED, EDGE = (12, 14, 19), (24, 27, 35), (36, 41, 53), (45, 50, 62)
WARN, DARK = (255, 183, 116), (8, 30, 23)
FINE = 4  # Draw text this much larger, then reduce it.
MAX_HEIGHT = 1440  # Let the GPU enlarge pages beyond this.


@dataclass
class Item:
    """Something the player can choose. Its result ends the page or changes a setting."""

    result: object
    label: str
    box: tuple = (0, 0, 0, 0)
    kind: str = "button"  # button, primary, quiet, card, choice, field, key
    detail: str = ""
    value: str = ""
    adjust: object = None  # Called with -1 or 1.
    enabled: bool = True
    image: object = None
    more: object = None  # The result of X on a controller or the right mouse button.


@dataclass
class View:
    """A page. paint(canvas) draws everything that cannot take focus."""

    name: str
    items: list
    paint: object = None
    cancel: object = None
    focus: object = None
    dialog: bool = False
    hints: tuple = (("A", "Select"), ("B", "Back"))
    clear: bool = False  # Show the game behind this page.
    height: float = 0  # Taller than the window when it scrolls.


def font_files():
    """Installed fonts for names our bundled Latin fonts can't show."""
    if sys.platform == "win32":
        folder = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
        return [folder / n for n in ("segoeui.ttf", "msyh.ttc", "malgun.ttf", "seguisym.ttf")]
    if sys.platform == "darwin":
        return [Path("/System/Library/Fonts/Supplemental/Arial Unicode.ttf")]
    return []


@lru_cache(64)
def system_font(code, size):
    files = font_files()
    if sys.platform.startswith("linux"):
        try:
            query = ["fc-match", "-f", "%{file}", f":charset={code:x}"]
            files = [subprocess.run(query, capture_output=True, timeout=3, check=True, text=True).stdout]
        except (OSError, subprocess.SubprocessError):
            files = []
    for path in files:
        try:
            return ImageFont.truetype(str(path), size)
        except OSError:
            continue
    return None


@lru_cache(256)
def font(size, weight=500, title=False):
    name = "space-grotesk" if title else "manrope"
    face = ImageFont.truetype(FONTS / f"{name}-latin-wght-normal.woff2", size)
    face.set_variation_by_axes([weight])
    return face


@lru_cache(1)
def covered():
    """Characters in the bundled fonts: Latin with accents and common punctuation."""
    return frozenset(
        (
            *range(32, 127),
            *range(160, 384),
            0x2013,
            0x2014,
            0x2018,
            0x2019,
            0x201C,
            0x201D,
            0x2026,
            0x2022,
            0x20AC,
        )
    )


@lru_cache(256)
def rounded(w, h, r):
    """An antialiased mask for a rounded rectangle."""
    mask = Image.new("L", (w * 4, h * 4))
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w * 4 - 1, h * 4 - 1), r * 4, fill=255)
    return mask.resize((w, h), Image.Resampling.BOX)


@lru_cache(64)
def outline(w, h, r, thick):
    mask = rounded(w, h, r).copy()
    if w > 2 * thick and h > 2 * thick:
        hole = Image.new("L", (w, h))
        hole.paste(rounded(w - 2 * thick, h - 2 * thick, max(1, r - thick)), (thick, thick))
        mask = ImageChops.subtract(mask, hole)
    return mask


@lru_cache(512)
def letters(text, face):
    """A mask for one line, drawn larger and reduced so that letter spacing stays exact."""
    pad = FINE * 4
    wide = math.ceil((face.getlength(text) + 2 * pad) / FINE)
    half = math.ceil(face.size * 0.85 / FINE)
    mask = Image.new("L", (wide * FINE, half * 2 * FINE))
    ImageDraw.Draw(mask).text((pad, half * FINE), text, 255, face, anchor="lm")
    return mask.resize((wide, half * 2), Image.Resampling.BOX), pad // FINE, half


@lru_cache(8)
def logo(size):
    """The project's mark, from examples/launcher/virtax.svg."""
    unit = size * 4 / 46
    mask = Image.new("L", (size * 4, size * 4))
    draw = ImageDraw.Draw(mask)
    for points in (
        ((1, 4), (12.8, 4), (23.1, 21.5), (33.4, 4), (45, 4), (25, 38), (21, 38)),
        ((17, 4), (29, 4), (23, 14)),
    ):
        draw.polygon([(x * unit, (y + 2) * unit) for x, y in points], fill=255)
    mark = Image.new("RGBA", (size, size), (*MINT, 0))
    mark.putalpha(mask.resize((size, size), Image.Resampling.LANCZOS))
    return mark


def icon(size):
    """The mark on a dark tile, for the window and the application menu."""
    tile = Image.new("RGBA", (size, size), (*BACK, 0))
    tile.putalpha(rounded(size, size, size // 5))
    mark = logo(size * 7 // 10)
    tile.alpha_composite(mark, (size * 3 // 20, size * 3 // 20))
    return tile


class Canvas:
    def __init__(self, width, height, scale, clear=False):
        self.scale = scale
        self.image = Image.new("RGBA", (width, height), (0, 0, 0, 0) if clear else (*BACK, 255))
        self.draw = ImageDraw.Draw(self.image)
        self.width, self.height = width / scale, height / scale
        self.shift = 0  # Scrolled distance.

    def px(self, *values):
        return [round(v * self.scale) for v in values]

    def area(self, box):
        x, y, w, h = box
        left, top, right, bottom = self.px(x, y - self.shift, x + w, y - self.shift + h)
        return left, top, max(1, right - left), max(1, bottom - top)

    def fill(self, box, color, radius=14, alpha=255, edge=None):
        x, y, w, h = self.area(box)
        r = min(self.px(radius)[0], w // 2, h // 2)
        mask = rounded(w, h, r)
        if alpha < 255:
            mask = mask.point(lambda v: v * alpha // 255)
        if (
            self.image.getpixel(
                (
                    min(max(x + w // 2, 0), self.image.width - 1),
                    min(max(y + h // 2, 0), self.image.height - 1),
                )
            )[3]
            < 255
        ):
            layer = Image.new("RGBA", (w, h), (*color, 0))
            layer.putalpha(mask)
            self.image.alpha_composite(layer, (max(0, x), max(0, y)), (max(0, -x), max(0, -y)))
        else:
            self.image.paste((*color, 255), (x, y), mask)
        if edge:
            self.ring(box, edge, radius, 1)

    def ring(self, box, color, radius=14, thick=3):
        x, y, w, h = self.area(box)
        line = max(1, self.px(thick)[0])
        mask = outline(w, h, min(self.px(radius)[0], w // 2, h // 2), line)
        self.image.paste((*color, 255), (x, y), mask)

    def picture(self, source, box, radius=14, shade=0, cut=0):
        """Cover the box without stretching. cut keeps only that much of its top."""
        x, y, w, h = self.area(box)
        if y > self.image.height or y + h < 0:
            return
        mask = rounded(w, h, min(self.px(radius)[0], w // 2, h // 2))
        if cut:
            h = self.px(cut)[0]
            mask = mask.crop((0, 0, w, h))
        self.image.paste(cover(source, w, h, shade), (x, y), mask)

    def face(self, text, size, weight, title):
        pixels = max(6, round(size * self.scale * 2) / 2)
        if not all(ord(c) in covered() for c in text):
            strange = next(ord(c) for c in text if ord(c) not in covered())
            if found := system_font(strange, round(pixels * FINE)):
                return found
        return font(round(pixels * FINE), weight, title)

    def measure(self, text, size, weight=500, title=False):
        return self.face(text, size, weight, title).getlength(text) / FINE / self.scale

    def text(self, x, y, text, size=16, color=INK, weight=500, title=False, width=0, align="left"):
        """One line, cut with an ellipsis. Return its width."""
        face = self.face(text, size, weight, title)
        room = width * self.scale * FINE
        if width and face.getlength(text) > room:
            while text and face.getlength(text + "…") > room:
                text = text[:-1]
            text = text.rstrip() + "…"
        length = face.getlength(text) / FINE / self.scale
        if align == "center":
            x -= length / 2
        elif align == "right":
            x -= length
        if text:
            mask, left, half = letters(text, face)
            left, top = round(x * self.scale) - left, round((y - self.shift) * self.scale) - half
            self.image.paste((*color, 255), (left, top), mask)
        return length

    def paragraph(self, x, y, text, width, size=17, color=DIM, weight=500, align="left"):
        """Wrapped text from its first line's middle. Return the y after the last line."""
        for block in text.split("\n"):
            line = ""
            for word in block.split(" "):
                trial = f"{line} {word}" if line else word
                if line and self.measure(trial, size, weight) > width:
                    self.text(x, y, line, size, color, weight, align=align, width=width)
                    y += size * 1.5
                    line = word
                else:
                    line = trial
            self.text(x, y, line, size, color, weight, align=align, width=width)
            y += size * 1.5
        return y

    def logo(self, x, y, size):
        mark = logo(self.px(size)[0])
        self.image.paste(mark, self.px(x, y - self.shift), mark)


@lru_cache(64)
def _cover(source, w, h, shade):
    image = source.image
    ratio = max(w / image.width, h / image.height)
    size = max(w, round(image.width * ratio)), max(h, round(image.height * ratio))
    image = image.resize(size, Image.Resampling.LANCZOS)
    left, top = (size[0] - w) // 2, (size[1] - h) // 2
    image = image.crop((left, top, left + w, top + h)).convert("RGBA")
    if shade:
        # Darken toward the left, where the text goes.
        ramp = Image.linear_gradient("L").rotate(90).resize((w, h))
        ramp = ramp.point(lambda v: min(255, int(v * 2.1)) * shade // 255)
        image.paste((*BACK, 255), (0, 0), ramp)
    return image


@dataclass(frozen=True, eq=False)
class Art:
    """Compared by identity, so that scaled copies can be cached."""

    image: object = field(repr=False)


def cover(source, w, h, shade=0):
    return _cover(source, w, h, shade)


# Controller buttons in SDL's order, which names them as on an Xbox pad.
A, B, X, Y, BACK_BUTTON, _, START, _, _, LEFT, RIGHT = (1 << i for i in range(11))
UP_PAD, DOWN_PAD, LEFT_PAD, RIGHT_PAD = (1 << i for i in range(11, 15))
UP_STICK, DOWN_STICK, LEFT_STICK, RIGHT_STICK = (1 << i for i in range(24, 28))
MOVES = (
    (UP_PAD | UP_STICK, (0, -1)),
    (DOWN_PAD | DOWN_STICK, (0, 1)),
    (LEFT_PAD | LEFT_STICK, (-1, 0)),
    (RIGHT_PAD | RIGHT_STICK, (1, 0)),
)
ENTER, ESCAPE, BACKSPACE, TAB, SPACE, V, KEYPAD_ENTER = 40, 41, 42, 43, 44, 25, 88
ARROWS = {79: (1, 0), 80: (-1, 0), 81: (0, 1), 82: (0, -1)}
CANCEL = object()


def nearest(items, current, x, y):
    """The closest item in a direction, by position, as in the web library."""
    best, score = None, math.inf
    cx, cy = current.box[0] + current.box[2] / 2, current.box[1] + current.box[3] / 2
    for item in items:
        if item is current:
            continue
        dx = item.box[0] + item.box[2] / 2 - cx
        dy = item.box[1] + item.box[3] / 2 - cy
        row = abs(dy) < (current.box[3] + item.box[3]) / 4
        if x:
            if not row or dx * x <= 0:
                continue
            cost = abs(dx)
        else:
            if row or dy * y <= 0:
                continue
            # Count the gap between edges, so a wide item above is still close.
            gap = max(0, abs(dx) - (current.box[2] + item.box[2]) / 2)
            # Of two items below a wide one, choose the one at its left, where reading starts.
            cost = abs(dy) + gap * 2 + abs(item.box[0] - current.box[0]) * 0.05
        if cost < score:
            best, score = item, cost
    return best


class UI:
    """Owns the panel texture and the focus. The caller owns the window and event loop."""

    def __init__(self, player, *, clock=time.monotonic):
        self.player = player
        self.clock = clock
        self.view = None
        self.focused = None
        self.scroll = 0
        self.pad = None
        self.repeat = 0
        self.size = None
        self.spun = 0
        self.pointer = False

    # Layout -------------------------------------------------------------------

    def measure(self):
        window_w, window_h, width, height = self.player.size
        factor = min(1, MAX_HEIGHT / max(1, height))
        width, height = max(64, round(width * factor)), max(64, round(height * factor))
        # Keep text readable in a small window, but never let a page overflow.
        scale = min(width / 1280, height / 720)
        self.size = width, height
        self.scale = scale
        self.ratio = width / scale / max(1, window_w), height / scale / max(1, window_h)
        return width / scale, height / scale

    def show(self, build):
        """Replace the page. The same page keeps its focus and scroll position."""
        size = self.measure()
        view = build(*size)
        same = self.view and self.view.name == view.name
        previous = self.focused
        self.view = view
        if not same:
            self.scroll = 0
        self.canvas_height = size[1]
        choices = self.choices()
        wanted = previous.result if same and previous else view.focus
        self.focused = next((i for i in choices if i.result == wanted), None) or next(
            (i for i in choices if i.result == view.focus), choices[0] if choices else None
        )
        typing = any(i.kind == "field" for i in view.items)
        self.player.lib.vx_typing(self.player.handle, typing)
        self.reveal()
        self.paint()

    def choices(self):
        return [i for i in self.view.items if i.enabled]

    def reveal(self):
        """Scroll just far enough to show the focused item."""
        limit = max(0, self.view.height - self.canvas_height)
        if self.focused and limit:
            _, y, _, h = self.focused.box
            self.scroll = min(self.scroll, max(0, y - 110))
            self.scroll = max(self.scroll, y + h + 70 - self.canvas_height)
        before = self.scroll
        self.scroll = max(0, min(limit, self.scroll))
        return before

    # Painting -----------------------------------------------------------------

    def paint(self):
        canvas = Canvas(*self.size, self.scale, self.view.clear)
        canvas.shift = self.scroll
        if self.view.paint:
            self.view.paint(canvas)
        for item in self.view.items:
            self.item(canvas, item, False)
        canvas.shift = 0
        self.hints(canvas)
        canvas.shift = self.scroll
        self.canvas = canvas
        self.base = canvas.image
        self.highlight(None, full=True)

    def highlight(self, old, *, full=False):
        """Move the focus ring. Only the two changed areas are drawn and uploaded."""
        if full:
            final = self.base.copy()
            if self.focused:
                self.canvas.image, self.canvas.draw = final, ImageDraw.Draw(final)
                self.item(self.canvas, self.focused, True)
                self.canvas.image, self.canvas.draw = self.base, ImageDraw.Draw(self.base)
            self.upload(final, (0, 0, *self.size))
        else:
            for item in (old, self.focused):
                if item:
                    self.refresh(item)
        self.present()

    def refresh(self, item):
        x, y, w, h = self.canvas.area(item.box)
        edge = math.ceil(6 * self.scale)
        box = (
            max(0, x - edge),
            max(0, y - edge),
            min(self.size[0], x + w + edge),
            min(self.size[1], y + h + edge),
        )
        if box[2] <= box[0] or box[3] <= box[1]:
            return
        if item is self.focused:
            final = self.base.copy()
            self.canvas.image, self.canvas.draw = final, ImageDraw.Draw(final)
            self.item(self.canvas, item, True)
            self.canvas.image, self.canvas.draw = self.base, ImageDraw.Draw(self.base)
        else:
            final = self.base
        self.upload(final.crop(box), (box[0], box[1], box[2] - box[0], box[3] - box[1]))

    def upload(self, image, box):
        self.player.lib.vx_panel(self.player.handle, image.tobytes(), *self.size, *box)

    def present(self):
        self.player.lib.vx_layers(self.player.handle, self.view.clear, True)
        self.player.draw()
        self.player.present()

    def item(self, canvas, item, focused):
        kind, (x, y, w, h) = item.kind, item.box
        if y - canvas.shift > canvas.height or y + h - canvas.shift < 0:
            return
        color = INK if item.enabled else DIM
        radius = 16 if kind == "card" else 10 if kind == "key" else 12
        if kind == "card":
            canvas.fill(item.box, RAISED if focused else PANEL, radius, edge=EDGE)
            picture = h - 74
            canvas.picture(item.image, (x, y, w, h), radius, cut=picture)
            canvas.text(x + 18, y + picture + 25, item.label, 18, color, 700, width=w - 36)
            tone = MINT if item.value == "live" else WARN if item.value == "busy" else DIM
            canvas.text(x + 18, y + picture + 51, item.detail, 14, tone, 600, width=w - 36)
            canvas.ring(item.box, EDGE, radius, 1)
        elif kind == "field":
            canvas.fill(item.box, PANEL, radius, edge=EDGE)
            shown = item.value or item.detail
            space = w - 36
            if item.value:
                # Keep the end visible, where the player is typing.
                while canvas.measure(shown, 18) > space and len(shown) > 4:
                    shown = shown[1:]
            length = canvas.text(
                x + 18, y + h / 2, shown, 18, INK if item.value else DIM, width=0 if item.value else space
            )
            if focused:
                canvas.fill((x + (20 + length if item.value else 14), y + h / 2 - 12, 2, 24), MINT, 1)
        elif kind == "choice":
            canvas.fill(item.box, RAISED if focused else PANEL, radius, edge=EDGE)
            canvas.text(x + 20, y + h / 2 - (11 if item.detail else 0), item.label, 17, color, 650)
            if item.detail:
                canvas.text(x + 20, y + h / 2 + 13, item.detail, 13.5, DIM, width=w - 300)
            arrows = item.adjust and focused
            canvas.text(
                x + w - (44 if item.adjust else 20),
                y + h / 2,
                item.value,
                16,
                MINT,
                650,
                align="right",
                width=240,
            )
            if item.adjust:
                tone = MINT if arrows else DIM
                end = x + w - 30
                for px, d in ((end, -1), (end + 12, 1)):
                    mid = canvas.px(px, y + h / 2 - canvas.shift)
                    size = canvas.px(5)[0]
                    canvas.draw.polygon(
                        [
                            (mid[0] + d * size, mid[1]),
                            (mid[0] - d * size // 2, mid[1] - size),
                            (mid[0] - d * size // 2, mid[1] + size),
                        ],
                        fill=(*tone, 255),
                    )
        else:
            fill = MINT if kind == "primary" else RAISED if focused or kind != "quiet" else None
            if not item.enabled:
                fill = PANEL
            if fill:
                canvas.fill(item.box, fill, radius)
            tone = (
                DARK if kind == "primary" and item.enabled else color if kind != "quiet" or focused else DIM
            )
            canvas.text(
                x + w / 2,
                y + h / 2,
                item.label,
                17 if kind != "key" else 19,
                tone,
                700,
                align="center",
                width=w - 12,
            )
        if focused:
            canvas.ring((x - 4, y - 4, w + 8, h + 8), MINT if kind != "primary" else INK, radius + 4)

    def hints(self, canvas):
        """Controller buttons, only while a controller is connected."""
        if self.pad is None or not self.view.hints:
            return
        x = canvas.width - 48
        for letter, text in reversed(self.view.hints):
            x -= canvas.measure(text, 14, 600)
            canvas.text(x, canvas.height - 28, text, 14, DIM, 600)
            x -= 30
            canvas.fill((x, canvas.height - 39, 22, 22), RAISED, 11)
            canvas.text(x + 11, canvas.height - 28, letter, 13, INK, 800, align="center")
            x -= 24

    def spin(self, now, x, y):
        """A small progress mark, a few times a second."""
        if now - self.spun < 0.08:
            return
        self.spun = now
        size = 48
        left, top, w, h = self.canvas.area((x - size / 2, y - size / 2, size, size))
        tile = self.base.crop((left, top, left + w, top + h)).resize((w * 2, h * 2))
        draw = ImageDraw.Draw(tile)
        start = (now * 300) % 360
        box = (8, 8, w * 2 - 9, h * 2 - 9)
        line = max(3, round(8 * self.scale))
        draw.arc(box, 0, 360, (*EDGE, 255), line)
        draw.arc(box, start, start + 90, (*MINT, 255), line)
        self.upload(tile.resize((w, h), Image.Resampling.BOX), (left, top, w, h))
        self.present()

    # Input --------------------------------------------------------------------

    def move(self, x, y):
        old = self.focused
        if x and old and old.adjust:
            return self.adjust(x)
        target = nearest(self.choices(), old, x, y) if old else next(iter(self.choices()), None)
        if target:
            self.select(target)
        elif y and self.view.height > self.canvas_height:
            self.wheel(y)
        return None

    def select(self, target):
        old, self.focused = self.focused, target
        if old is target:
            return
        before = self.scroll
        self.reveal()
        if self.scroll != before:
            self.paint()
        else:
            self.highlight(old)

    def adjust(self, step):
        self.focused.adjust(step)
        return self.focused.result

    def activate(self, item):
        if item.kind == "choice" and item.adjust:
            return self.adjust(1)
        return item.result

    def wheel(self, step):
        before = self.scroll
        self.scroll = max(0, min(max(0, self.view.height - self.canvas_height), self.scroll + step * 90))
        if self.scroll != before:
            self.paint()

    def at(self, x, y):
        x, y = x * self.ratio[0], y * self.ratio[1] + self.scroll
        for item in reversed(self.choices()):
            left, top, w, h = item.box
            if left <= x < left + w and top <= y < top + h:
                return item
        return None

    def type(self, text):
        """Add to the page's field. Newlines and control characters never belong in an address."""
        target = next((i for i in self.view.items if i.kind == "field"), None)
        text = "".join(c for c in text if c.isprintable())
        if target and text:
            # The page is drawn again once per frame, and two letters can arrive before that.
            target.value = target.adjust(target.value + text)
            self.focused = target
        return None

    def event(self, kind, values):
        """Handle one window event. Return a chosen result, CANCEL or None."""
        if kind == 1 and values[1]:
            return self.key(values[0], values[2])
        if kind == 2:
            self.pointer = True
            if (item := self.at(values[0], values[1])) and item is not self.focused:
                old, self.focused = self.focused, item
                self.highlight(old)
        elif kind == 3 and not values[1]:
            if item := self.at(values[2], values[3]):
                self.select(item)
                if values[0] == 2 and item.more is not None:
                    return item.more
                if values[0] == 0:
                    return self.activate(item)
        elif kind == 4:
            self.wheel(values[0])
        elif kind == 9:
            self.type(self.player.lib.vx_text(self.player.handle).decode(errors="ignore"))
        return None

    def key(self, scan, modifiers):
        editing = self.focused and self.focused.kind == "field"
        if scan in ARROWS and not (editing and ARROWS[scan][0]):
            return self.move(*ARROWS[scan])
        if scan in (ENTER, KEYPAD_ENTER) or (scan == SPACE and not editing):
            return self.activate(self.focused) if self.focused else None
        if scan == ESCAPE:
            return CANCEL
        if scan == TAB and self.focused:
            items = self.choices()
            step = -1 if modifiers & 3 else 1
            self.select(items[(items.index(self.focused) + step) % len(items)])
        elif editing and scan == BACKSPACE:
            field = self.focused
            field.value = field.adjust("" if modifiers & 0xCC0 else field.value[:-1])
        elif editing and scan == V and modifiers & 0xCC0:  # Control or Command
            self.paste()
        return None

    def paste(self):
        self.type(self.player.lib.vx_clipboard(self.player.handle).decode(errors="ignore").strip())

    def tick(self, now=None):
        """Poll the controller. A held direction repeats. Buttons act once per press."""
        now = self.clock() if now is None else now
        mask = self.player.lib.vx_buttons(self.player.handle)
        if mask < 0:
            if self.pad is not None:
                self.pad = None
                self.paint()
            return None
        if self.pad is None:
            # Ignore whatever was held when the page opened or the pad connected.
            self.pad = mask
            self.paint()
            return None
        pressed, self.pad = mask & ~self.pad, mask
        for buttons, direction in MOVES:
            if pressed & buttons or (mask & buttons and now >= self.repeat):
                self.repeat = now + (0.38 if pressed & buttons else 0.11)
                return self.move(*direction)
        if pressed & B:
            return CANCEL
        if pressed & A and self.focused:
            return self.activate(self.focused)
        if pressed & X and self.focused and self.focused.more is not None:
            return self.focused.more
        return None
