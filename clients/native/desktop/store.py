"""Settings in a private file. Device grants only in the operating system's credential store."""

import json
import os
import re
import sys
import tempfile
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from ..protocol import RATES, TIERS

NAME = "virtax-gaming-desktop"


def folder(environ=os.environ, platform=sys.platform):
    home = Path(environ.get("HOME") or Path.home())
    if platform == "win32":
        return Path(environ.get("APPDATA") or Path.home() / "AppData/Roaming") / "Virtax Gaming"
    if platform == "darwin":
        return home / "Library/Application Support/Virtax Gaming"
    config = environ.get("XDG_CONFIG_HOME", "")
    return (Path(config) if os.path.isabs(config) else home / ".config") / NAME


CHOICES = {
    "fps": (0, *RATES),  # Zero follows the display.
    "quality": TIERS,
    "codec": ("auto", "av1-10", "av1", "h264"),
    "decoder": ("auto", "cpu"),
}


@dataclass
class Settings:
    origin: str = ""
    fps: int = 0
    quality: str = "balanced"
    codec: str = "auto"
    decoder: str = "auto"
    fullscreen: bool = True
    vsync: bool = False
    muted: bool = False
    volume: int = 100
    output: str = ""

    @classmethod
    def load(cls, directory):
        """Ignore anything unreadable or out of range. A bad file never blocks the app."""
        try:
            data = json.loads((directory / "settings.json").read_bytes()[:65536])
        except (OSError, ValueError, RecursionError):
            data = {}
        result = cls()
        for field in fields(cls) if isinstance(data, dict) else ():
            value = data.get(field.name)
            if type(value) is not type(field.default):
                continue
            if field.name in CHOICES and value not in CHOICES[field.name]:
                continue
            if field.name == "volume" and not 0 <= value <= 100:
                continue
            if isinstance(value, str) and (len(value) > 300 or not value.isprintable()):
                continue
            setattr(result, field.name, value)
        return result

    def save(self, directory):
        """Replace the file in one step, so an interrupted write keeps the old settings."""
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor, name = tempfile.mkstemp(dir=directory, prefix=".settings-")
        try:
            with os.fdopen(descriptor, "w") as file:
                json.dump(asdict(self), file, indent=2)
            os.replace(name, directory / "settings.json")
        except BaseException:
            Path(name).unlink(missing_ok=True)
            raise


class Unavailable(RuntimeError):
    """No usable credential store. The caller keeps the session in memory."""


class Memory:
    """Nothing is stored. Used when the system has no credential store."""

    name = ""

    def get(self, origin):
        return None

    def set(self, origin, secret):
        raise Unavailable

    def delete(self, origin):
        pass


class SecretService:
    """GNOME Keyring, KWallet and others through libsecret."""

    name = "your system keyring"

    def __init__(self, library="libsecret-1.so.0"):
        import ctypes as ct

        try:
            self.lib, self.glib = ct.CDLL(library), ct.CDLL("libglib-2.0.so.0")
        except OSError:
            raise Unavailable from None
        ptr, text = ct.c_void_p, ct.c_char_p
        for lib, name, result, *args in (
            (self.glib, "g_hash_table_new", ptr, ptr, ptr),
            (self.glib, "g_hash_table_insert", ct.c_int, ptr, ptr, ptr),
            (self.glib, "g_hash_table_unref", None, ptr),
            (self.glib, "g_error_free", None, ptr),
            (self.lib, "secret_schema_newv", ptr, text, ct.c_int, ptr),
            (self.lib, "secret_password_storev_sync", ct.c_int, ptr, ptr, text, text, text, ptr, ptr),
            (self.lib, "secret_password_lookupv_sync", ptr, ptr, ptr, ptr, ptr),
            (self.lib, "secret_password_clearv_sync", ct.c_int, ptr, ptr, ptr, ptr),
            (self.lib, "secret_password_free", None, ptr),
        ):
            function = getattr(lib, name)
            function.restype, function.argtypes = result, args
        self.ct = ct
        self.key = ct.create_string_buffer(b"server")
        self.schema = self.lib.secret_schema_newv(
            b"io.github.wezn.VirtaxGaming", 0, self.table((self.key, None))
        )

    def table(self, *pairs):
        address = self.ct.addressof
        table = self.glib.g_hash_table_new(self.glib.g_str_hash, self.glib.g_str_equal)
        for key, value in pairs:
            self.glib.g_hash_table_insert(table, address(key), address(value) if value else None)
        return table

    def call(self, function, origin, *extra):
        value = self.ct.create_string_buffer(origin.encode())
        table = self.table((self.key, value))
        error = self.ct.c_void_p()
        try:
            result = function(self.schema, table, *extra, None, self.ct.byref(error))
        finally:
            self.glib.g_hash_table_unref(table)
        if error:
            # The message can name the user's collections. Do not repeat it.
            self.glib.g_error_free(error)
            raise Unavailable
        return result

    def get(self, origin):
        found = self.call(self.lib.secret_password_lookupv_sync, origin)
        if not found:
            return None
        try:
            return self.ct.string_at(found).decode()
        finally:
            self.lib.secret_password_free(found)

    def set(self, origin, secret):
        label = b"Virtax Gaming sign-in"
        store = self.lib.secret_password_storev_sync
        if not self.call(store, origin, b"default", label, secret.encode()):
            raise Unavailable

    def delete(self, origin):
        self.call(self.lib.secret_password_clearv_sync, origin)


class CredentialManager:
    """Windows Credential Manager, for this user on this computer only."""

    name = "Windows Credential Manager"

    def __init__(self):
        import ctypes as ct
        from ctypes import wintypes as wt

        class Credential(ct.Structure):
            _fields_ = (
                ("Flags", wt.DWORD),
                ("Type", wt.DWORD),
                ("TargetName", wt.LPWSTR),
                ("Comment", wt.LPWSTR),
                ("LastWritten", wt.FILETIME),
                ("CredentialBlobSize", wt.DWORD),
                ("CredentialBlob", ct.c_void_p),
                ("Persist", wt.DWORD),
                ("AttributeCount", wt.DWORD),
                ("Attributes", ct.c_void_p),
                ("TargetAlias", wt.LPWSTR),
                ("UserName", wt.LPWSTR),
            )

        self.ct, self.Credential = ct, Credential
        self.api = api = ct.WinDLL("advapi32", use_last_error=True)
        found = ct.POINTER(ct.POINTER(Credential))
        api.CredWriteW.argtypes = ct.POINTER(Credential), wt.DWORD
        api.CredReadW.argtypes = wt.LPCWSTR, wt.DWORD, wt.DWORD, found
        api.CredDeleteW.argtypes = wt.LPCWSTR, wt.DWORD, wt.DWORD
        api.CredFree.argtypes = (ct.c_void_p,)
        api.CredFree.restype = None

    def target(self, origin):
        return f"Virtax Gaming:{origin}"

    def missing(self):
        if self.ct.get_last_error() != 1168:  # ERROR_NOT_FOUND
            raise Unavailable

    def get(self, origin):
        found = self.ct.POINTER(self.Credential)()
        if not self.api.CredReadW(self.target(origin), 1, 0, self.ct.byref(found)):
            return self.missing()
        try:
            entry = found.contents
            return self.ct.string_at(entry.CredentialBlob, entry.CredentialBlobSize).decode()
        finally:
            self.api.CredFree(found)

    def set(self, origin, secret):
        blob = self.ct.create_string_buffer(secret.encode())
        entry = self.Credential(
            Type=1,  # Generic
            TargetName=self.target(origin),
            CredentialBlobSize=len(blob) - 1,
            CredentialBlob=self.ct.addressof(blob),
            Persist=2,  # This computer. Never roams.
            UserName="Virtax Gaming",
        )
        if not self.api.CredWriteW(self.ct.byref(entry), 0):
            raise Unavailable

    def delete(self, origin):
        if not self.api.CredDeleteW(self.target(origin), 1, 0):
            self.missing()


class Keychain:
    """The macOS login keychain."""

    name = "your macOS keychain"
    SERVICE = b"Virtax Gaming"

    def __init__(self):
        import ctypes as ct

        frameworks = "/System/Library/Frameworks/{0}.framework/{0}"
        self.ct = ct
        self.api = api = ct.CDLL(frameworks.format("Security"))
        self.core = ct.CDLL(frameworks.format("CoreFoundation"))
        ptr, text, size = ct.c_void_p, ct.c_char_p, ct.c_uint32
        api.SecKeychainAddGenericPassword.argtypes = ptr, size, text, size, text, size, text, ptr
        api.SecKeychainFindGenericPassword.argtypes = ptr, size, text, size, text, ptr, ptr, ptr
        api.SecKeychainItemDelete.argtypes = (ptr,)
        api.SecKeychainItemFreeContent.argtypes = ptr, ptr
        self.core.CFRelease.argtypes = (ptr,)
        self.core.CFRelease.restype = None
        # Never ask for the keychain password. macOS would after every update of an app
        # without a developer signature. The player signs in again instead.
        api.SecKeychainSetUserInteractionAllowed.argtypes = (ct.c_ubyte,)
        api.SecKeychainSetUserInteractionAllowed(0)

    def find(self, origin, *outputs):
        """Look up the entry. Without outputs for the secret, this needs no permission to read it."""
        account, item = origin.encode(), self.ct.c_void_p()
        outputs = outputs or (None, None)
        status = self.api.SecKeychainFindGenericPassword(
            None, len(self.SERVICE), self.SERVICE, len(account), account, *outputs, self.ct.byref(item)
        )
        if status == -25300:  # errSecItemNotFound
            return None
        if status:
            raise Unavailable
        return item

    def get(self, origin):
        size, data = self.ct.c_uint32(), self.ct.c_void_p()
        item = self.find(origin, self.ct.byref(size), self.ct.byref(data))
        if not item:
            return None
        try:
            return self.ct.string_at(data, size.value).decode()
        finally:
            self.api.SecKeychainItemFreeContent(None, data)
            self.core.CFRelease(item)

    def set(self, origin, secret):
        # Replace the entry, since one from another copy of the app may not be writable.
        self.delete(origin)
        account, data = origin.encode(), secret.encode()
        if self.api.SecKeychainAddGenericPassword(
            None, len(self.SERVICE), self.SERVICE, len(account), account, len(data), data, None
        ):
            raise Unavailable

    def delete(self, origin):
        if item := self.find(origin):
            status = self.api.SecKeychainItemDelete(item)
            self.core.CFRelease(item)
            if status:
                raise Unavailable


def vault():
    try:
        return {"win32": CredentialManager, "darwin": Keychain}.get(sys.platform, SecretService)()
    except (Unavailable, OSError, AttributeError):
        return Memory()


GRANT = re.compile(r"[\x21-\x7e]{20,1024}")


class Grants:
    """At most one remembered session for each library, and only with the player's consent."""

    def __init__(self, store=None):
        self.store = store or vault()

    def load(self, origin):
        try:
            token = self.store.get(origin)
        except (Unavailable, UnicodeDecodeError):
            return None
        return token if token and GRANT.fullmatch(token) else None

    def save(self, origin, token):
        try:
            self.store.set(origin, token)
            return True
        except Unavailable:
            return False

    def forget(self, origin):
        try:
            self.store.delete(origin)
            return True
        except Unavailable:
            return False
