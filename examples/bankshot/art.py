"""Draw the table and cache the pieces at startup. No external image assets."""

from functools import cache
from math import cos, hypot, pi, sin
from pathlib import Path
from random import Random

import pygame as pg
from table import BUMPER, BUMPERS, CENTER, H, W

NAVY = "#081b2b"
PAPER = "#fff9df"
GOLD = "#ffda45"
MINT = "#78ffdf"
FONT = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")


def tint(a, b, fraction):
    return pg.Color(a).lerp(pg.Color(b), min(1, max(0, fraction)))


def point(x, y, r, angle):
    return x + cos(angle) * r, y + sin(angle) * r


@cache
def font(size, italic):
    face = pg.font.Font(str(FONT) if FONT.exists() else None, size)
    face.italic = italic
    return face


class Art:
    """Draw in game coordinates and antialias once when baking a sprite."""

    def __init__(self, width, height, scale=2):
        self.size = width, height
        self.s = scale
        self.canvas = pg.Surface((width * scale, height * scale), pg.SRCALPHA)

    def pos(self, x, y):
        return round(x * self.s), round(y * self.s)

    def circle(self, c, x, y, r, line=0):
        pg.draw.circle(self.canvas, c, self.pos(x, y), round(r * self.s), round(line * self.s))

    def box(self, c, x, y, w, h, radius=0, line=0):
        area = *self.pos(x, y), *self.pos(w, h)
        pg.draw.rect(self.canvas, c, area, round(line * self.s), round(radius * self.s))

    def line(self, c, a, b, width=1):
        pg.draw.line(self.canvas, c, self.pos(*a), self.pos(*b), round(width * self.s))

    def shape(self, c, coords):
        pg.draw.polygon(self.canvas, c, [self.pos(x, y) for x, y in coords])

    def stroke(self, c, x, y, r, a, b, width):
        pts = [self.pos(*point(x, y, r, a + (b - a) * i / 40)) for i in range(41)]
        pg.draw.lines(self.canvas, c, False, pts, round(width * self.s))

    def gradient(self, x, y, r, inner, outer):
        for step in range(r, 0, -1):
            self.circle(tint(inner, outer, step / r), x, y, step)

    def text(self, word, x, y, size, color=PAPER, align="center", italic=False):
        text = font(size * self.s, italic).render(word, True, color)
        box = text.get_rect(**{align: self.pos(x, y)})
        self.canvas.blit(text, box)
        return box.right / self.s

    def bake(self):
        return pg.transform.smoothscale(self.canvas, self.size).convert_alpha()


def rail(a):
    # A stepped anodised edge and a narrow rubber cushion.
    for inset, color in [
        (0, "#061421"),
        (3, "#537586"),
        (5, "#2c5167"),
        (12, "#1a344a"),
        (15, "#0e2339"),
        (19, "#0a1c30"),
        (22, "#76ebd3"),
        (26, "#34b9aa"),
        (31, "#197d7c"),
        (36, "#0e454f"),
        (40, "#082735"),
    ]:
        a.box(color, 20 + inset, 94 + inset, 1240 - inset * 2, 616 - inset * 2, 98 - inset)
    for y in (105, 698):
        for x in (135, 292, 451, 640, 829, 988, 1145):
            a.circle("#0a2639", x, y, 5)
            a.circle("#7d9baa", x, y - 1, 3)
            a.line("#294158", (x - 2, y + 1), (x + 2, y - 2), 1.5)
        for x in (176, 500, 691, 1015):
            for k in range(6):
                p = x + 11 * k
                a.shape("#527284", [(p, y + 4), (p + 5, y - 4), (p + 11, y - 4), (p + 6, y + 4)])
    for x in (31, 1249):
        for y in (190, 275, 529, 614):
            a.circle("#0e2538", x, y, 4)
            a.circle("#7391a4", x, y - 1, 2.5)
        a.box("#0a2434", x - 6, 336, 12, 132, 6)
        for k in range(7):
            a.box("#70f3d5", x - 2, 346 + 17 * k, 4, 10, 2)


def cloth(a):
    # Build the vignette on a small grid, then clip it to the rounded table.
    sample = pg.Surface((145, 67))
    for j in range(67):
        for i in range(145):
            r = hypot((i - 72) / 94, (j - 32) / 66)
            color = tint("#147678", "#0b394f", r)
            depth = min(1, min(i, 144 - i, j, 66 - j) / 3)
            sample.set_at((i, j), tint("#052939", color, 0.36 + 0.64 * depth))
    felt = pg.transform.smoothscale(sample, a.pos(1160, 536)).convert_alpha()
    mask = pg.Surface(felt.get_size(), pg.SRCALPHA)
    pg.draw.rect(mask, "white", mask.get_rect(), border_radius=58 * a.s)
    felt.blit(mask, (0, 0), special_flags=pg.BLEND_RGBA_MULT)
    a.canvas.blit(felt, a.pos(60, 134))
    rng = Random(45)
    for _ in range(12000):
        x, y = rng.randrange(80, 1200), rng.randrange(151, 653)
        c = a.canvas.get_at(a.pos(x, y))
        a.circle(tint(c, "#96deca" if x % 2 else "#04263d", 0.08), x, y, 0.65)
    a.box("#307481", 79, 153, 1122, 498, 44, 1.5)
    a.box("#276172", 85, 159, 1110, 486, 40, 0.5)
    for x, angle in ((0, 0), (W, pi)):
        a.stroke("#296375", x, 402, 190, angle - 1.14, angle + 1.14, 1.5)
        a.stroke("#286070", x, 402, 180, angle - 1.10, angle + 1.10, 1)
    for x in (228, 1052):
        for y in range(196, 630, 13):
            a.line("#286b76", (x, y), (x, y + 5), 1.5)
    for i in range(16):
        for j in range(6):
            x, y = 130 + i * 68, 202 + j * 80
            a.circle("#388585", x, y, 1.5)
    x, y = CENTER
    for r in (66, 73, 117, 121):
        a.circle("#2b8584", x, y, r, 1.5)
    for i in range(48):
        angle = pi * i / 24
        a.line("#38928b", point(x, y, 99 if i % 3 else 91, angle), point(x, y, 109, angle), 2)
    for direction in (-1, 1):
        for offset in (-5, 5):
            a.line("#2b8082", (x + direction * 121, y + offset), (x + direction * 325, y + offset))
        for d in (156, 173, 190):
            xx = x + direction * d
            for dy in (-10, 10):
                a.line("#3d9690", (xx, y + dy), (xx + direction * 8, y), 3)


def header(a):
    for k, c in enumerate(("#ec6957", GOLD, MINT)):
        x = 40 + 16 * k
        a.shape(c, [(x, 71), (x + 19, 23), (x + 31, 23), (x + 12, 71)])
    right = a.text("BANK", 104, 46, 55, align="midleft", italic=True)
    a.text("SHOT", right - 7, 46, 55, GOLD, "midleft", True)
    a.text("RINGS", 730, 49, 23, "#a8c8d4", "midleft")
    a.line("#345369", (1020, 29), (1020, 69), 2)
    a.text("SHOTS", 1055, 49, 23, "#a8c8d4", "midleft")


def bumper(a, x, y):
    base = a.canvas.get_at(a.pos(x + BUMPER + 10, y + 11))
    for step in range(10, 0, -1):
        a.circle(tint("#041b29", base, step / 11), x, y + 11, BUMPER + step)
    a.circle("#041724", x, y + 7, BUMPER + 2)
    a.circle("#6f293e", x, y + 4, BUMPER)
    a.circle("#ff8767", x, y - 1, BUMPER)
    a.circle("#d53843", x, y, BUMPER - 2)
    a.circle("#ffbb81", x, y - 4, BUMPER - 3)
    a.circle("#ff674c", x, y - 3, BUMPER - 4)
    a.circle("#962d40", x, y - 2, BUMPER - 10)
    a.circle("#ff9170", x, y, BUMPER - 11)
    a.gradient(x, y - 3, BUMPER - 12, "#ff7158", "#e44043")
    for n in range(3):
        theta = -pi / 2 + n * 2 * pi / 3
        a.stroke("#ffdb9c", x, y - 3, 39, theta - 0.35, theta + 0.35, 3)
        a.shape(
            "#ffe1ba",
            [point(x, y - 3, r, theta + t) for r, t in ((11, -0.8), (24, 0), (11, 0.8), (13, 0))],
        )
    a.circle("#a62d40", x, y - 3, 6)
    a.circle("#ff9e73", x, y - 4, 4)


def star(a, x, y, radius, color):
    a.shape(
        color,
        [point(x, y, radius * (0.46 if i % 2 else 1), i * pi / 4) for i in range(8)],
    )


def target():
    a = Art(152, 152)
    x = y = 76
    for step in range(28, 0, -1):
        a.circle((255, 211, 61, round(110 * (1 - step / 28) ** 2)), x, y, 47 + step)
    a.circle("#4b573b", x, y + 3, 48)
    a.circle("#ffc030", x, y, 48)
    a.circle("#fff8ad", x, y - 2, 46)
    a.circle(GOLD, x, y, 44)
    a.circle("#cc741c", x, y, 36)
    a.gradient(x, y + 1, 34, "#77632d", "#122f37")
    star(a, x, y + 2, 22, "#99591d")
    star(a, x, y, 22, "#fff7b4")
    for i in range(4):
        angle = i * pi / 2
        a.stroke("#f2b533", x, y, 55, angle - 0.42, angle + 0.42, 2)
        a.circle("#ffdf69", *point(x, y, 56, angle + pi / 4), 2)
        a.stroke("#ffffce", x, y, 44, angle - 0.42, angle - 0.14, 3)
    return a.bake()


def empty_ring():
    a = Art(152, 152)
    a.circle((6, 49, 69, 105), 76, 76, 46)
    a.circle("#3e918e", 76, 76, 47, 2)
    a.circle("#267375", 76, 76, 38, 2)
    a.line(MINT, (61, 75), (72, 86), 5)
    a.line(MINT, (71, 86), (92, 65), 5)
    return a.bake()


def hit(age):
    a = Art(140, 140)
    a.circle((255, 237, 200, 248 - age * 35), 70, 70, 47 + age * 3, 4 - age / 2)
    return a.bake()


def spark(age):
    a = Art(152, 152)
    for j in range(10):
        p = point(76, 76, 40 + age * 5, j * pi / 5)
        a.circle((255, 227, 105, 250 - 26 * age), *p, 7 - age)
    return a.bake()


def trail(age):
    a = Art(40, 40)
    a.circle((120, 255, 223, 199 - age * 26), 20, 20, 19 - age * 2.6)
    return a.bake()


def puck():
    a = Art(96, 96, 4)
    for i in range(14, 0, -1):
        a.circle((0, 15, 32, 140 - i * 10), 48, 57, 26 + i)
    a.circle("#051c2e", 48, 54, 26)
    a.circle("#56c1ce", 48, 51, 26)
    a.circle("#ffffff", 48, 47, 26)
    a.circle("#e4f9f7", 48, 48, 25)
    a.circle("#accbd2", 48, 48, 21)
    a.circle("#ffffff", 48, 49, 20)
    a.gradient(48, 47, 19, "#2b5870", "#081d31")
    a.shape(MINT, [(51, 32), (38, 49), (47, 49), (44, 62), (59, 44), (49, 44)])
    return a.bake()


def counter(shots):
    a = Art(88, 86)
    a.text(f"{shots:02}", 44, 42, 41 if shots < 100 else 28, PAPER, italic=True)
    return a.bake()


def lamps(bits):
    a = Art(170, 62)
    for i in range(3):
        x = 28 + i * 54
        lit = bits & (1 << i)
        a.circle("#29465b", x, 31, 18)
        a.circle(GOLD if lit else "#7194a5", x, 30, 18, 0 if lit else 2)
        star(a, x, 30, 11, NAVY if lit else "#7194a5")
    return a.bake()


def banner(shots):
    a = Art(630, 174)
    a.box((3, 17, 30, 165), 0, 10, 630, 163, 30)
    a.box("#0c2134", 1, 1, 628, 162, 29)
    a.box(MINT, 1, 1, 628, 162, 29, 4)
    a.text("CLEAN SWEEP", 315, 53, 54, GOLD, italic=True)
    a.text(f"{shots} shots   /   Any arrow starts a new table", 315, 115, 23, PAPER)
    return a.bake()


def board():
    a = Art(W, H)
    a.canvas.fill(NAVY)
    header(a)
    rail(a)
    cloth(a)
    for x, y in BUMPERS:
        bumper(a, x, y)
    return a.bake().convert()
