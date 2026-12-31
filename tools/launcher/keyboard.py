"""XKB layouts for the private launcher display and its browser keyboard."""

import asyncio
import ctypes as ct
import shutil
from functools import cache
from pathlib import Path

from tools import gamecast
from tools.launcher.library import read

DISPLAY_LOCK = Path("/tmp/.X94-lock")

# Only these host-defined layout and variant pairs can reach setxkbmap.
LAYOUTS = {
    "us": "US · QWERTY",
    "gb": "UK · QWERTY",
    "fr": "French · AZERTY",
    "be": "Belgian · AZERTY",
    "de": "German · QWERTZ",
    "ch": "Swiss German · QWERTZ",
    "ch:fr": "Swiss French · QWERTZ",
    "us:dvorak": "Dvorak",
    "us:colemak": "Colemak",
    "us:colemak_dh": "Colemak-DH",
    "us:workman": "Workman",
    "fr:bepo": "French · BÉPO",
    "us:intl": "US International",
    "ara": "Arabic",
    "hr": "Croatian",
    "cz": "Czech",
    "dk": "Danish",
    "nl": "Dutch",
    "fi": "Finnish",
    "ca": "French Canadian",
    "gr": "Greek",
    "il": "Hebrew",
    "hu": "Hungarian",
    "it": "Italian",
    "no": "Norwegian",
    "pl": "Polish",
    "pt": "Portuguese",
    "br": "Portuguese (Brazil)",
    "ru": "Russian · ЙЦУКЕН",
    "sk": "Slovak",
    "es": "Spanish",
    "latam": "Spanish (Latin America)",
    "se": "Swedish",
    "tr": "Turkish Q",
    "tr:f": "Turkish F",
    "ua": "Ukrainian",
}

# Printable positions on an evdev PC105 keyboard, in visual row order.
ROWS = (
    (49, *range(10, 22)),
    (*range(24, 36), 51),
    tuple(range(38, 49)),
    (94, *range(52, 62)),
)
# Show the accent on a dead key even though it doesn't emit a character by itself.
DEAD = dict(enumerate("`´^~¯˘˙¨˚˝ˇ¸˛ͺ゛゜", 0xFE50))  # noqa: RUF001


class Names(ct.Structure):
    _fields_ = [(name, ct.c_char_p) for name in ("rules", "model", "layout", "variant", "options")]


def labels(xkb, ctx, key):
    layout, _, variant = key.partition(":")
    names = Names(b"evdev", b"pc105", layout.encode(), variant.encode(), b"")
    keymap = ct.c_void_p(xkb.xkb_keymap_new_from_names(ctx, ct.byref(names), 0))
    if not keymap:
        return None

    def symbol(code, level):
        symbols = ct.POINTER(ct.c_uint32)()
        if xkb.xkb_keymap_key_get_syms_by_level(keymap, code, 0, level, ct.byref(symbols)) != 1:
            return 0
        return symbols[0]

    def glyph(code, level):
        sym = symbol(code, level)
        value = xkb.xkb_keysym_to_utf32(sym)
        return chr(value) if value and chr(value).isprintable() else DEAD.get(sym, " ")

    try:
        # Offer AltGr only when the right Alt key actually selects level three.
        levels = 4 if symbol(108, 0) == 0xFE03 else 2
        return [["".join(glyph(code, level) for code in row) for row in ROWS] for level in range(levels)]
    finally:
        xkb.xkb_keymap_unref(keymap)


@cache
def catalog():
    """Use the same XKB definitions for detection, touch labels and actual input."""
    if not shutil.which("setxkbmap"):
        return {}
    try:
        xkb = ct.CDLL("libxkbcommon.so.0")
    except OSError:
        return {}
    xkb.xkb_context_new.restype = xkb.xkb_keymap_new_from_names.restype = ct.c_void_p
    ctx = ct.c_void_p(xkb.xkb_context_new(0))
    if not ctx:
        return {}
    try:
        return {
            key: {"name": name, "levels": levels}
            for key, name in LAYOUTS.items()
            if (levels := labels(xkb, ctx, key))
        }
    finally:
        xkb.xkb_context_unref(ctx)


class Keyboard:
    """Change only the authenticated viewer's private Xvfb, never the login desktop."""

    def __init__(self, play, sid):
        self.play = play
        self.sid = sid
        self.layout = None

    def target(self):
        if (read(self.play / "current.json") or {}).get("sid") != self.sid:
            return None
        pid = int(DISPLAY_LOCK.read_text())
        display, auth, _ = gamecast.xvfb_target(pid)
        if (display, auth) != (":94", str(self.play / "auth")):
            return None
        return {"DISPLAY": display, "XAUTHORITY": auth}

    async def apply(self, key):
        if key not in LAYOUTS or key == self.layout:
            return
        layout, _, variant = key.partition(":")
        try:
            env = self.target()
            if not env:
                return
            proc = await asyncio.create_subprocess_exec(
                "setxkbmap",
                "-rules",
                "evdev",
                "-model",
                "pc105",
                "-layout",
                layout,
                "-variant",
                variant,
                "-option",
                "",
                env=env,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
            )
            try:
                if await asyncio.wait_for(proc.wait(), timeout=2) == 0:
                    self.layout = key
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
        except (OSError, ValueError, TimeoutError):
            # A desktop may have ended while connecting. Don't redirect input elsewhere.
            return
