"""Draw the original Neon Quay atlas at two monitor pixels per texel."""

import itertools
import math
import random
import sys
from pathlib import Path

from PIL import Image, ImageColor, ImageDraw

rng = random.Random(8102)
rand = rng.randint
size = (640, 360)
sky = Image.new("RGB", size)
d = ImageDraw.Draw(sky)


def box(x, y, w, h, color):
    d.rectangle((x, y, x + w - 1, y + h - 1), fill=color)


def line(points, color, width=1):
    d.line(points, fill=color, width=width)


def gradient(ramp):
    for (top, a), (bottom, b) in itertools.pairwise(ramp):
        channels = list(zip(ImageColor.getrgb(a), ImageColor.getrgb(b), strict=True))
        for k in range(top, bottom):
            t = (k - top) / (bottom - top)
            box(0, k, 640, 1, tuple(round(x + (y - x) * t) for x, y in channels))


def glow(target, x, y, r, rgb, power):
    # Pre-bake atmospheric scattering into the painted sky.
    buf = target.load()
    for u in range(max(0, x - r), min(x + r + 1, 640)):
        for v in range(max(0, y - r), min(y + r + 1, 360)):
            k = power * max(0, 1 - math.hypot(u - x, v - y) / r) ** 2
            a = buf[u, v]
            buf[u, v] = tuple(min(255, round(a[i] + rgb[i] * k)) for i in range(3))


gradient(
    [
        (0, "#171644"),
        (55, "#573893"),
        (117, "#f37595"),
        (165, "#ffc185"),
        (217, "#fb7284"),
        (360, "#180c3f"),
    ]
)
for _ in range(230):
    x, y = rand(0, 640), rand(0, 92)
    box(x, y, 1, 1, rng.choice(["#ac84df", "#8260ca", "#ffcdb2"]))
for x, y in ((84, 44), (350, 36), (544, 61), (309, 89), (484, 22), (192, 24)):
    box(x - 2, y, 5, 1, "#fbb4da")
    box(x, y - 2, 1, 5, "#fff4df")
glow(sky, 230, 119, 161, (245, 93, 54), 0.95)
for i in range(-65, 65):
    w = int(math.sqrt(65**2 - i * i))
    if i < 5 or i % 8 > i // 13:
        box(
            230 - w,
            111 + i,
            2 * w + 1,
            1,
            (255, 251 - int(86 * (i + 65) / 130), 192 - int(82 * (i + 65) / 130)),
        )
for y in (82, 103, 124, 141):
    for _ in range(6):
        x = rand(-100, 692)
        w = rand(42, 197)
        yy = y + rand(-8, 4)
        for _ in range(rand(7, 18)):
            box(
                x + rand(0, w),
                yy - rand(0, 4),
                rand(9, 53),
                rand(1, 4),
                "#ffbe98" if yy > 100 else "#ff8d9f",
            )
        box(x, yy, w, 1, "#ffdfab" if y > 100 else "#ffa099")
for x, y in ((37, 33), (318, 49), (473, 79)):
    line([(x, y + 5), (x + 32, y)], "#e785b1")
    box(x + 30, y, 5, 1, "#fff3c6")
# Four separately lit depths of the skyline. The gaps frame the setting sun.
for layer, (hue, shadow, edge, lights) in enumerate(
    [
        ("#ce608e", "#d4658c", "#ff9b86", ["#ffb087"]),
        ("#934780", "#783e83", "#ef708e", ["#ff9582", "#ffb080"]),
        ("#563674", "#402d66", "#a45489", ["#fa87a6", "#ffaa91", "#8359bd"]),
        ("#2d2657", "#201e4a", "#72508a", ["#76bcce", "#fea78b", "#9050ac"]),
    ]
):
    x = -18
    while x < 640:
        w = rand(9, 22 + layer * 6)
        valley = round(28 * math.exp(-(((x - 211) / 100) ** 2)))
        y = rand(117 + layer * 22, 160 + layer * 15) + valley
        y = min(204, y)
        if rand(0, 3) == 2:
            box(x + w // 2, y - 15, 2, 18, shadow)
            box(x + w // 2, y - 16, 2, 2, "#ff7881")
            box(x + 2, y - 5, w - 5, 6, hue)
        box(x, y, w, 217 - y, hue)
        box(x if x < 230 else x + w * 2 // 3, y, w // 3, 217 - y, shadow)
        box(x, y, w, 1, edge)
        for j in range(x + 2, x + w - 3, 5):
            for k in range(y + 4, 212, 6):
                if rand(1, 10) < 5:
                    box(j, k, rand(1, 3), 2, rng.choice(lights))
        x += w + rand(1, 5)


def tower(x, y, w, sign=False):
    box(x, y, w, 217 - y, "#312555")
    box(x, y, w // 2, 217 - y, "#241d48")
    box(x + w - 3, y, 3, 217 - y, "#99507d")
    for j in range(y + 6, 214, 8):
        box(x + 2, j, w - 6, 4, "#17183b")
        for u in range(x + 5, x + w - 5, 6):
            if rand(1, 6) < 3:
                box(u, j, 4, 2, rng.choice(["#e27a99", "#7952b7", "#ffba76"]))
    box(x - 2, y - 3, w + 4, 4, "#312555")
    box(x - 2, y - 4, w + 4, 1, "#f47891")
    box(x + 4, y - 14, w // 2, 10, "#342450")
    for h in (36, 21):
        xx = x + rand(3, w - 5)
        box(xx, y - h, 2, h, "#292044")
        box(xx, y - h, 2, 2, "#ff7083")
    if sign:
        sx = x + 5
        box(sx, y + 7, w - 10, 51, "#1b183e")
        box(sx + 2, y + 9, w - 14, 47, "#62345e")
        for k in range(3):
            sy = y + 13 + k * 14
            for t in range(4):
                box(sx + 6 + t * 2, sy + t, 3, 5, "#ff956d")
                box(sx + 18 - t * 2, sy + t, 3, 5, "#ffcc97")
        glow(sky, x + w // 2, y + 30, 43, (232, 62, 77), 0.4)


tower(-6, 81, 42)
tower(44, 114, 27)
tower(446, 117, 36)
tower(490, 148, 21)
tower(582, 74, 38, True)
tower(625, 42, 44)
# Suspended rail line with pylons on the far shore.
for x in (30, 134, 425, 569):
    box(x, 166, 5, 53, "#412858")
    box(x - 3, 170, 11, 3, "#5c3266")
    box(x, 164, 5, 2, "#ff7f6b")
for x0, x1 in ((30, 134), (134, 425), (425, 569)):
    for x in range(x0, x1):
        t = (x - x0) / (x1 - x0)
        y = 169 + int(t * (1 - t) * 82)
        box(x, y, 1, 1, "#342353")
        if (x - x0) % 10 == 0:
            box(x, y, 1, 191 - y, "#573567")
box(0, 191, 640, 4, "#402852")
for x in range(0, 640, 20):
    box(x, 191, 4, 1, "#ffd483")
for x in range(227, 339, 28):
    box(x, 185, 27, 6, "#523359")
    box(x + 2, 186, 22, 2, "#ffda9b")
    for i in [9, 17]:
        box(x + i, 186, 2, 2, "#472c51")
# The world shader replaces reflections below the quay with the simulated tide.
for y in range(215, 360):
    dx = rand(-9, 9)
    for x in range(640):
        c = sky.getpixel(((x + dx) % 640, 214 - int((y - 215) * 0.96)))
        f = math.pow((360 - y) / 145, 0.7)
        sky.putpixel((x, y), tuple(int(c[i] * f * 0.66 + a) for i, a in enumerate((10, 14, 43))))
    for _ in range(12):
        box(rand(-25, 636), y, rand(3, 42), 1, "#4c3372" if y < 273 else "#262056")
# Cables hang from the upper corners, never across the actual gate opening.
for x0, y0, x1, y1, drop in [
    (-6, 28, 100, 72, 13),
    (-6, 44, 100, 73, 23),
    (425, 50, 655, 10, 49),
    (426, 54, 655, 18, 31),
]:
    for x in range(x0, x1):
        t = (x - x0) / (x1 - x0)
        box(x, y0 + (y1 - y0) * t + 4 * t * (1 - t) * drop, 1, 2, "#1e1938")
for x, y in ((99, 72), (424, 51)):
    box(x, y - 3, 4, 62, "#261a41")
    box(x - 6, y, 16, 3, "#221b3e")
    box(x - 3, y + 3, 4, 3, "#ff7565")
    box(x - 17, y + 57, 36, 90, "#362456")
    box(x - 14, y + 59, 16, 82, "#241e48")
    for yy in range(y + 62, y + 135, 7):
        box(x + 6, yy, 8, 2, "#dc628a" if rand(0, 2) else "#704799")
# Atlas contains foreground structures with transparency.
fg = Image.new("RGBA", size)
d = ImageDraw.Draw(fg)
dark = "#100f2a"
for x in (12, 84, 272, 392, 558, 612):
    box(x, 274, 22, 86, dark)
    box(x + 3, 274, 4, 77, "#302454")
    box(x + 19, 285, 3, 57, "#2f2650")
    box(x - 3, 313, 28, 5, "#211937")
    line([(x + 9, 317), (x + 52, 276)], dark, 7)
for x0, x1 in ((105, 280), (281, 397), (397, 570)):
    for x in range(x0, x1):
        t = (x - x0) / (x1 - x0)
        box(x, 278 + 4 * t * (1 - t) * 41, 2, 3, dark)
        box(x, 278 + 4 * t * (1 - t) * 26, 1, 1, "#432655")
# Service walkway.
box(0, 258, 640, 25, dark)
box(0, 257, 640, 2, "#b796db")
for x in range(0, 640, 40):
    box(x, 256, 39, 2, "#fff1b6" if x < 325 else "#b090d5")
    box(x, 259, 38, 5, "#523a6f")
    box(x, 265, 39, 10, "#241d41")
    box(x + 2, 268, 26, 3, "#141332")
    box(x + 32, 268, 4, 3, "#695384")
    if x % 80 == 0:
        box(x + 4, 268, 19, 2, "#5bf8c8")
        box(x + 3, 275, 25, 1, "#215866")
    for a in (7, 15, 23):
        line([(x + a, 260), (x + a - 2, 262)], "#201a35")
for i in range(3):
    x = 175 + i * 16
    line([(x, 231), (x + 7, 239), (x, 247)], "#fdb888", 3)
for x in (13, 47, 574, 605):
    box(x, 226, 5, 31, dark)
    box(x - 1, 225, 7, 7, "#392557")
    box(x, 225, 5, 3, "#ffb780")
for x in (6, 574):
    box(x, 235, 65, 3, dark)
    box(x, 245, 65, 2, dark)
# Gate and energy cell footings.
for y in (133, 251):
    box(357, y - 5, 38, 11, dark)
    box(360, y - 4, 32, 7, "#693359")
    box(364, y - 2, 24, 4, "#ff4b7b")
    box(368, y - 1, 16, 2, "#fff0c9")
    box(352, y - 1, 5, 3, "#ff697d")
    box(395, y - 1, 5, 3, "#ff697d")
for x in (365, 372, 379, 386):
    line([(x, 122), (x - 3, 126)], "#ff9285", 3)
box(514, 252, 36, 4, dark)
box(517, 250, 30, 3, "#efd596")
box(522, 248, 20, 2, "#ffb54b")
# Vents and suspended service lines.
for x in (0, 588):
    box(x, 318, 66, 48, dark)
    box(x + 3, 319, 56, 3, "#502c5b")
    for y in range(329, 358, 7):
        box(x + 6, y, 47, 3, "#251e47")
    for j in [12, 34]:
        box(x + j, 303, 5, 15, dark)
# Courier sprite at the top left of the transparent texture, read separately.
sprite = [
    "     00000000    ",
    "   00WWWWWWWW00  ",
    "  0WWWWWWWWWWAW0 ",
    "  0WWAA000000000 ",
    " 0AAWA0DDDDDDDD0 ",
    " 0GABA0DDGGDDGG0 ",
    " 0GABA0DDGGDDGG0 ",
    "  0ABA0DDDDDDDD0 ",
    "  00BAA00000000  ",
    "    0RRRRRYR00   ",
    "   0BYAAWWAA0    ",
    "  0WAAWGA0AWW0   ",
    "  0AB0AAA0BAA0   ",
    "   00B000BB00    ",
    "    0B00 ABB0    ",
    "   0AAW0 0AWW0   ",
    "   00000 00000   ",
]
ink = {
    "0": "#10102c",
    "A": "#94e1eb",
    "B": "#4e729a",
    "W": "#fffae0",
    "D": "#101d36",
    "G": "#55ffdd",
    "R": "#ff5545",
    "Y": "#ffc572",
}
for y, row in enumerate(sprite):
    for x, s in enumerate(row):
        if s in ink:
            box(x, y, 1, 1, ink[s])

out = Path(sys.argv[1])
out.write_bytes(sky.convert("RGBA").tobytes() + fg.tobytes())
if "--layers" in sys.argv:
    sky.save(out.with_suffix(".png"))
    fg.save(out.with_suffix(".fg.png"))
