"""Save API keys for this Windows user in Windows Credential Manager.

Each key is a generic credential whose target name is
``<service>:<ENV_NAME>`` (service ``ai.freefall.app`` unless
``FREEFALL_KEYCHAIN_SERVICE`` overrides it, as on macOS). Keys are stored as
UTF-16LE, persisted for the local machine so they survive sign-out and
restart, and readable only by this Windows user on this machine (Windows
protects them with DPAPI). Values are never printed, logged or written to a
config file: callers get the value back and the error messages name only the
env var, never the key.

The module uses ctypes directly, so the Windows MSI needs no extra package
(the bundled brain prunes pywin32 to what mcp imports). On other platforms
`available()` is False and reads return nothing; saving raises KeyStoreError.
"""

from __future__ import annotations

import os
import re
import sys
from types import SimpleNamespace

# Same service the Mac app uses for its login Keychain items.
DEFAULT_SERVICE = "ai.freefall.app"
SERVICE_ENV = "FREEFALL_KEYCHAIN_SERVICE"

CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2
ERROR_NOT_FOUND = 1168
# CRED_MAX_CREDENTIAL_BLOB_SIZE is 5 * 512 bytes.
MAX_BLOB_BYTES = 5 * 512
# API keys are ASCII and fit well under the blob limit (UTF-16LE: 2 bytes each).
MAX_KEY_CHARS = 1024

_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_SERVICE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")

_lib: SimpleNamespace | None = None


class KeyStoreError(RuntimeError):
    """A saved key could not be read, written or removed. Never holds a key value."""


def available() -> bool:
    """True on Windows, where keys can be saved in Credential Manager."""
    # os.name is not changed by tests that patch sys.platform to exercise
    # Windows wording on another OS, so those never reach advapi32.
    return os.name == "nt" and sys.platform == "win32"


def service() -> str:
    """The credential service name (macOS Keychain service on Windows)."""
    raw = (os.environ.get(SERVICE_ENV) or "").strip() or DEFAULT_SERVICE
    if not _SERVICE.match(raw):
        raise KeyStoreError(
            f"invalid {SERVICE_ENV} {raw!r}: use letters, digits, '.', '_' or '-' (at most 100 characters)"
        )
    return raw


def canonical_env(name: str) -> str:
    """Validate an env var name and return its canonical upper-case spelling.

    Windows environment names are case-insensitive, so the store always uses
    upper case and a lookup with a lower-case config key still finds it."""
    if not isinstance(name, str):
        raise KeyStoreError("the key name must be an environment variable name such as OPENAI_API_KEY")
    env = name.strip().upper()
    if not _ENV_NAME.match(env):
        raise KeyStoreError(
            f"invalid key name {name!r}: use an env var name such as OPENAI_API_KEY "
            "(letters, digits and underscores, starting with a letter or underscore)"
        )
    return env


def clean_key(value: str) -> str:
    """Trim outer whitespace and refuse anything that is not one printable ASCII token."""
    if not isinstance(value, str):
        raise KeyStoreError("the API key must be text")
    key = value.strip()
    if not key:
        raise KeyStoreError("the API key is empty; nothing was saved")
    if len(key) > MAX_KEY_CHARS:
        raise KeyStoreError(f"the API key is too long (at most {MAX_KEY_CHARS} characters)")
    if any(ord(ch) < 0x21 or ord(ch) > 0x7E for ch in key):
        raise KeyStoreError("the API key contains spaces or control characters; paste only the key itself")
    return key


def target(name: str) -> str:
    """Credential Manager target name for env var `name`."""
    return f"{service()}:{canonical_env(name)}"


def _load_lib() -> SimpleNamespace:
    global _lib
    if _lib is not None:
        return _lib
    if not available():
        raise KeyStoreError("Windows Credential Manager is only available on Windows")
    import ctypes
    from ctypes import wintypes

    class FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    class CREDENTIALW(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.c_void_p),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    api = ctypes.WinDLL("advapi32", use_last_error=True)
    api.CredWriteW.argtypes = [ctypes.POINTER(CREDENTIALW), wintypes.DWORD]
    api.CredWriteW.restype = wintypes.BOOL
    api.CredReadW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.POINTER(CREDENTIALW)),
    ]
    api.CredReadW.restype = wintypes.BOOL
    api.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    api.CredDeleteW.restype = wintypes.BOOL
    api.CredEnumerateW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(ctypes.POINTER(ctypes.POINTER(CREDENTIALW))),
    ]
    api.CredEnumerateW.restype = wintypes.BOOL
    api.CredFree.argtypes = [ctypes.c_void_p]
    api.CredFree.restype = None
    _lib = SimpleNamespace(ctypes=ctypes, wintypes=wintypes, CREDENTIALW=CREDENTIALW, api=api)
    return _lib


def _error(lib: SimpleNamespace, code: int, what: str) -> KeyStoreError:
    try:
        detail = lib.ctypes.FormatError(code).strip()
    except Exception:
        detail = ""
    if not detail:
        detail = "Windows error"
    return KeyStoreError(f"Credential Manager could not {what} the key ({detail}, error {code})")


def save(name: str, value: str) -> None:
    """Save (or replace) the key for env var `name` in Credential Manager."""
    env = canonical_env(name)
    key = clean_key(value)
    lib = _load_lib()
    ctypes = lib.ctypes
    blob = key.encode("utf-16-le")
    buf = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
    cred = lib.CREDENTIALW()
    cred.Flags = 0
    cred.Type = CRED_TYPE_GENERIC
    cred.TargetName = target(env)
    cred.Comment = f"Freefall API key for {env}. Read by Freefall; never shown."
    cred.CredentialBlobSize = len(blob)
    cred.CredentialBlob = ctypes.cast(buf, ctypes.c_void_p)
    cred.Persist = CRED_PERSIST_LOCAL_MACHINE
    cred.AttributeCount = 0
    cred.Attributes = None
    cred.TargetAlias = None
    cred.UserName = env
    try:
        if not lib.api.CredWriteW(ctypes.byref(cred), 0):
            raise _error(lib, ctypes.get_last_error(), "save")
    finally:
        # Scrub the copy of the key this call made before letting it go.
        ctypes.memset(buf, 0, len(blob))


def load(name: str) -> str | None:
    """The saved key for env var `name`, or None when none is saved."""
    env = canonical_env(name)
    if not available():
        return None
    lib = _load_lib()
    ctypes = lib.ctypes
    pcred = ctypes.POINTER(lib.CREDENTIALW)()
    if not lib.api.CredReadW(target(env), CRED_TYPE_GENERIC, 0, ctypes.byref(pcred)):
        code = ctypes.get_last_error()
        if code == ERROR_NOT_FOUND:
            return None
        raise _error(lib, code, "read")
    try:
        blob = pcred.contents
        size = int(blob.CredentialBlobSize)
        if size <= 0 or size > MAX_BLOB_BYTES or size % 2 or not blob.CredentialBlob:
            return None
        raw = ctypes.string_at(blob.CredentialBlob, size)
        try:
            value = raw.decode("utf-16-le")
        except UnicodeDecodeError:
            return None
    finally:
        lib.api.CredFree(ctypes.cast(pcred, ctypes.c_void_p))
    return value or None


def delete(name: str) -> bool:
    """Remove the saved key for env var `name`. True when one was removed."""
    env = canonical_env(name)
    if not available():
        return False
    lib = _load_lib()
    ctypes = lib.ctypes
    if not lib.api.CredDeleteW(target(env), CRED_TYPE_GENERIC, 0):
        code = ctypes.get_last_error()
        if code == ERROR_NOT_FOUND:
            return False
        raise _error(lib, code, "remove")
    return True


def accounts() -> list[str]:
    """Env var names of the keys saved under this service, sorted."""
    if not available():
        return []
    lib = _load_lib()
    ctypes, wintypes = lib.ctypes, lib.wintypes
    svc = service()
    prefix = f"{svc}:"
    count = wintypes.DWORD(0)
    out = ctypes.POINTER(ctypes.POINTER(lib.CREDENTIALW))()
    if not lib.api.CredEnumerateW(prefix + "*", 0, ctypes.byref(count), ctypes.byref(out)):
        code = ctypes.get_last_error()
        if code == ERROR_NOT_FOUND:
            return []
        raise _error(lib, code, "list")
    names: set[str] = set()
    try:
        for i in range(count.value):
            cred = out[i]
            if not cred or cred.contents.Type != CRED_TYPE_GENERIC:
                continue
            target_name = cred.contents.TargetName or ""
            if target_name[: len(prefix)].casefold() != prefix.casefold():
                continue
            env = target_name[len(prefix) :].upper()
            if _ENV_NAME.match(env):
                names.add(env)
    finally:
        lib.api.CredFree(ctypes.cast(out, ctypes.c_void_p))
    return sorted(names)


def load_all() -> dict[str, str]:
    """Every saved key under this service, for scrubbing them from error text."""
    if not available():
        return {}
    out: dict[str, str] = {}
    for name in accounts():
        try:
            value = load(name)
        except KeyStoreError:
            continue
        if value:
            out[name] = value
    return out
