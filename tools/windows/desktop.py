"""Put a native-resolution test card behind future application windows."""

import io
import os
import subprocess
import sys

from PIL import Image, ImageDraw, ImageFont

from tools.gamecast import xvfb_target


def test_card(size):
    width, height = size
    cx, cy = width // 2, height // 2
    image = Image.new("RGB", size, "#091421")
    draw = ImageDraw.Draw(image)
    for x in range(cx % 96, width, 96):
        draw.line((x, 0, x, height), fill="#0e2030")
    for y in range(cy % 96, height, 96):
        draw.line((0, y, width, y), fill="#0e2030")
    for x, dx in ((40, 1), (width - 41, -1)):
        for y, dy in ((40, 1), (height - 41, -1)):
            draw.line((x, y + dy * 30, x, y, x + dx * 30, y), fill="#4b797f", width=3)

    def label(text, y, font, points, color):
        face = ImageFont.truetype(f"DejaVuSans{font}.ttf", points)
        draw.text((cx, cy + y), text, anchor="mm", font=face, fill=color)

    label("G A M E C A S T", -216, "Mono-Bold", 22, "#68f2d5")
    label("Desktop ready", -112, "-Bold", 88, "#ecf7ff")
    label(f"{width} \N{MULTIPLICATION SIGN} {height}   /   AV1", -15, "Mono", 32, "#bcd3e7")
    # Alternating luminance bars let the viewer check one-to-one pixel mapping.
    for offset, period in enumerate((1, 2, 4)):
        left = cx - 392 + offset * 272
        for x in range(left, left + 240, period * 2):
            draw.rectangle((x, cy + 79, x + period - 1, cy + 134), fill="#bad1e6")
    label("Waiting for an application", 232, "", 26, "#91aec7")
    return image


def main():
    display, auth, size = xvfb_target(int(sys.argv[1]))
    if display != ":94" or display != os.getenv("DISPLAY") or auth != os.getenv("XAUTHORITY"):
        raise SystemExit("Expected the private game desktop")
    # Set the root pixmap once. No client, focus or input grab remains.
    png = io.BytesIO()
    test_card(size).save(png, format="PNG")
    result = subprocess.run(
        ["display", "-display", display, "-window", "root", "png:-"],
        input=png.getvalue(),
        stderr=subprocess.PIPE,
        timeout=10,
    )
    # ImageMagick 6 returns 1 without diagnostics after setting the root pixmap.
    if result.returncode != 1 or result.stderr:
        result.check_returncode()


if __name__ == "__main__":
    main()
