"""Install, use, upgrade and remove the Windows or macOS package on a disposable CI desktop.

python -m clients.native.packaging.verify_app OLD NEW --shots FOLDER

It installs for the current user, opens windows, presses keys and trusts a test
certificate. It refuses to start without VIRTAX_TEST_DESKTOP, which only the CI
workflow sets. The library is the offline fixture with simulated games.
"""

import argparse
import asyncio
import ctypes as ct
import os
import sys
from pathlib import Path

from . import journey
from .host import Library
from .journey import run

NAME = "Virtax Gaming"
ENVIRONMENT = {**os.environ, "SDL_AUDIODRIVER": "dummy"}


class Input(ct.Structure):
    """A key in the system's INPUT structure, which also has room for a mouse movement."""

    _fields_ = (
        ("type", ct.c_uint32),
        ("gap", ct.c_uint32),
        ("vk", ct.c_uint16),
        ("scan", ct.c_uint16),
        ("flags", ct.c_uint32),
        ("time", ct.c_uint32),
        ("extra", ct.c_uint64),
        ("unused", ct.c_uint64),
    )


WINDOWS_KEYS = {"Return": 0x0D, "Up": 0x26, "Down": 0x28, "F12": 0x7B, "r": 0x52}
MAC_KEYS = {"Return": 36, "Up": 126, "Down": 125, "F12": 111, "r": 15, "q": 12}


class Windows(journey.Desktop):
    def __init__(self, shots):
        super().__init__(shots)
        self.user = ct.WinDLL("user32", use_last_error=True)
        self.visitor = ct.WINFUNCTYPE(ct.c_bool, ct.c_void_p, ct.c_ssize_t)
        self.user.EnumWindows.argtypes = self.visitor, ct.c_ssize_t
        self.user.GetWindowThreadProcessId.argtypes = ct.c_void_p, ct.c_void_p
        self.user.GetForegroundWindow.restype = ct.c_void_p
        for name in ("SetForegroundWindow", "IsWindowVisible"):
            getattr(self.user, name).argtypes = (ct.c_void_p,)
        self.user.PostMessageW.argtypes = ct.c_void_p, ct.c_uint, ct.c_size_t, ct.c_ssize_t
        self.user.SendInput.argtypes = ct.c_uint, ct.c_void_p, ct.c_int

    def window(self):
        """The app's visible window. Its title names the game during play, and it may be replaced."""
        found = []

        @self.visitor
        def visit(window, _):
            owner = ct.c_uint32()
            self.user.GetWindowThreadProcessId(window, ct.byref(owner))
            if owner.value == self.process.pid and self.user.IsWindowVisible(window):
                found.append(window)
            return True

        self.user.EnumWindows(visit, 0)
        return found[0] if found else None

    async def start(self):
        return await asyncio.create_subprocess_exec(
            str(SYSTEM.program), stderr=asyncio.subprocess.PIPE, env=ENVIRONMENT
        )

    async def visible(self):
        return self.window() is not None

    async def focus(self):
        # Windows only lets the last program that got input change the focus.
        for _ in range(10):
            self.send((0x12, 0, 0), (0x12, 0, 2))
            self.user.SetForegroundWindow(self.window())
            await asyncio.sleep(0.5)
            if self.user.GetForegroundWindow() == self.window():
                return
        raise AssertionError("The app's window could not get the focus")

    async def quit(self):
        self.user.PostMessageW(self.window(), 0x0010, 0, 0)  # WM_CLOSE

    def send(self, *keys):
        """Each key is a virtual key, a scan code and flags."""
        items = (Input * len(keys))(*(Input(1, 0, *key) for key in keys))
        if self.user.SendInput(len(keys), items, ct.sizeof(Input)) != len(keys):
            raise ct.WinError(ct.get_last_error())

    async def key(self, name):
        vk = WINDOWS_KEYS[name]
        extended = 1 if name in ("Up", "Down") else 0
        scan = self.user.MapVirtualKeyW(vk, 0)
        self.send((vk, scan, extended))
        await asyncio.sleep(0.05)
        self.send((vk, scan, extended | 2))

    async def text(self, text):
        for letter in text:
            self.send((0, ord(letter), 4), (0, ord(letter), 6))
            await asyncio.sleep(0.02)

    async def shot(self, name):
        from PIL import ImageGrab

        ImageGrab.grab().save(self.shots / f"{name}.png")


class WindowsSystem:
    desktop = Windows
    keeps_sign_in = True
    folder = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / NAME
    program = folder / f"{NAME}.exe"
    settings = Path(os.environ.get("APPDATA", "")) / NAME / "settings.json"
    shortcut = Path(os.environ.get("APPDATA", "")) / f"Microsoft/Windows/Start Menu/Programs/{NAME}.lnk"
    key = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\io.github.wezn.VirtaxGaming"

    async def trust(self, certificate):
        await run("certutil", "-addstore", "-f", "Root", certificate)

    def entry(self, name):
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.key) as key:
            return winreg.QueryValueEx(key, name)[0]

    async def install(self, package):
        await run(package, "/S", limit=300)
        assert self.program.is_file() and self.shortcut.is_file()
        return self.entry("DisplayVersion")

    async def check(self):
        return await run(self.program, "--check", env=ENVIRONMENT, limit=90)

    async def opened(self, address):
        await opened("msedge.exe", "tasklist", "/FI", "IMAGENAME eq msedge.exe")
        # Its first-run page covers the screen and takes the focus back.
        await run("taskkill", "/F", "/T", "/IM", "msedge.exe", check=False)
        await asyncio.sleep(1)

    def readable(self, secrets):
        return readable([self.settings.parent, self.folder], secrets)

    async def remove(self):
        await run(self.folder / "uninstall.exe", "/S", f"_?={self.folder}", limit=120)
        # With _? the uninstaller waits, and so can't delete itself.
        (self.folder / "uninstall.exe").unlink(missing_ok=True)
        if self.folder.exists() and not any(self.folder.iterdir()):
            self.folder.rmdir()

    def left(self):
        left = [p for p in (self.folder, self.shortcut) if p.exists()]
        try:
            return [*left, self.entry("DisplayVersion")]
        except FileNotFoundError:
            return left


class Mac(journey.Desktop):
    def __init__(self, shots):
        super().__init__(shots)
        self.api = ct.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
        self.api.CGEventCreateKeyboardEvent.restype = ct.c_void_p
        self.api.CGEventCreateKeyboardEvent.argtypes = ct.c_void_p, ct.c_uint16, ct.c_bool
        self.api.CGEventKeyboardSetUnicodeString.argtypes = ct.c_void_p, ct.c_ulong, ct.c_void_p
        self.api.CGEventSetFlags.argtypes = ct.c_void_p, ct.c_uint64
        self.api.CGEventPost.argtypes = ct.c_uint32, ct.c_void_p
        self.api.CFRelease.argtypes = (ct.c_void_p,)

    async def start(self):
        return await asyncio.create_subprocess_exec(
            str(SYSTEM.program), stderr=asyncio.subprocess.PIPE, env=ENVIRONMENT
        )

    async def script(self, text, check=True):
        return await run("osascript", "-e", f'tell application "System Events" to {text}', check=check)

    async def visible(self):
        return "true" in await self.script(f'exists window 1 of process "{NAME}"', check=False)

    async def focus(self):
        await self.script(f'set frontmost of process "{NAME}" to true')
        await asyncio.sleep(0.5)

    def post(self, code, flags=0, letter=None):
        for down in (True, False):
            event = self.api.CGEventCreateKeyboardEvent(None, code, down)
            self.api.CGEventSetFlags(event, flags)
            if letter:
                self.api.CGEventKeyboardSetUnicodeString(event, 1, ct.byref(ct.c_uint16(ord(letter))))
            self.api.CGEventPost(0, event)
            self.api.CFRelease(event)

    async def quit(self):
        await self.focus()
        self.post(MAC_KEYS["q"], 1 << 20)  # Command and Q

    async def key(self, name):
        self.post(MAC_KEYS[name])

    async def text(self, text):
        for letter in text:
            self.post(0, letter=letter)
            await asyncio.sleep(0.03)

    async def shot(self, name):
        await run("screencapture", "-x", self.shots / f"{name}.png", check=False)


class MacSystem:
    desktop = Mac
    keeps_sign_in = False  # Until releases have a developer signature. See store.Keychain.
    folder = Path(f"/Applications/{NAME}.app")
    program = folder / "Contents/MacOS" / NAME
    settings = Path.home() / "Library/Application Support" / NAME / "settings.json"

    async def trust(self, certificate):
        # The app brings its own list of certificate authorities, so add to that.
        ENVIRONMENT["SSL_CERT_FILE"] = str(certificate)

    async def install(self, package):
        """Drag the app from the disk image to Applications, replacing any older one."""
        volume = Path("/Volumes") / NAME
        await run("hdiutil", "attach", "-nobrowse", "-readonly", package, limit=120)
        try:
            await run("rm", "-rf", self.folder)
            await run("ditto", volume / f"{NAME}.app", self.folder, limit=120)
        finally:
            await run("hdiutil", "detach", "-force", volume)
        await run("codesign", "--verify", "--deep", "--strict", self.folder)
        plist = self.folder / "Contents/Info.plist"
        return (await run("plutil", "-extract", "CFBundleShortVersionString", "raw", plist)).strip()

    async def check(self):
        return await run(self.program, "--check", env=ENVIRONMENT, limit=90)

    async def opened(self, address):
        await opened("Safari", "pgrep", "-l", "Safari")

    def readable(self, secrets):
        return readable([self.settings.parent, self.folder], secrets)

    async def remove(self):
        await run("codesign", "--verify", "--deep", "--strict", self.folder)  # Running it changed nothing.
        await run("rm", "-rf", self.folder)

    def left(self):
        return [self.folder] if self.folder.exists() else []


async def opened(name, *command):
    """The system's default browser started. Only the Linux check can read the address."""
    for _ in range(100):
        if name in await run(*command, check=False):
            await asyncio.sleep(3)
            return
        await asyncio.sleep(0.2)
    raise AssertionError("No browser opened")


def readable(folders, secrets):
    files = [p for folder in folders for p in folder.rglob("*") if p.is_file() and p.name != "app.lock"]
    return [p for p in files if any(s.encode() in p.read_bytes() for s in secrets)]


SYSTEM = WindowsSystem() if sys.platform == "win32" else MacSystem()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("old", type=Path)
    parser.add_argument("new", type=Path)
    parser.add_argument("--shots", type=Path, required=True)
    parser.add_argument("--host", default=sys.executable, help="Command for a Python that can run host.py")
    options = parser.parse_args()
    if not os.environ.get("VIRTAX_TEST_DESKTOP") or not os.environ.get("CI"):
        sys.exit("Run this only on a disposable CI desktop. It changes the system it runs on")
    options.shots.mkdir(parents=True, exist_ok=True)
    library = Library(*options.host.split(), "-m", "clients.native.packaging.host")
    old, new = options.old.resolve(), options.new.resolve()
    asyncio.run(journey.journey(SYSTEM, library, old, new, options.shots.resolve()))


if __name__ == "__main__":
    main()
