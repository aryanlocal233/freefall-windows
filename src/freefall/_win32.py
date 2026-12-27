"""Small Win32 helpers shared by the Windows-only backends.

ctypes only: no new dependency, and nothing here is imported on other platforms
except for the shared tag constant (which is plain data).
"""

from __future__ import annotations

import ctypes
import sys

# Marks our own injected events in dwExtraInfo so the input hook can tell
# agent input from real user input, like Quartz's kCGEventSourceUserData tag.
OUR_TAG = 0x05C7D1FE

_DPI_AWARE = False


def ensure_dpi_aware() -> None:
    """Put the process in per-monitor DPI-aware mode (once).

    Display rects, cursor positions and mouse injection then all share the
    same physical virtual-screen pixel space instead of being virtualized by
    Windows at non-100% scaling.
    """
    global _DPI_AWARE
    if _DPI_AWARE or sys.platform != "win32":
        return
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    # Windows 10 1703+ supports per-monitor awareness v2.
    set_context = getattr(user32, "SetProcessDpiAwarenessContext", None)
    if set_context and set_context(ctypes.c_void_p(-4)):
        _DPI_AWARE = True
        return

    # Earlier builds support v1. If the host already set a DPI mode, Windows
    # rejects changes. Verify that the current mode still gives physical pixels.
    shcore = ctypes.WinDLL("shcore", use_last_error=True)
    per_monitor = 2
    if shcore.SetProcessDpiAwareness(per_monitor) != 0:
        current = ctypes.c_int()
        if shcore.GetProcessDpiAwareness(None, ctypes.byref(current)) != 0 or current.value != per_monitor:
            raise RuntimeError("Per-monitor DPI awareness unavailable. Run Freefall in a fresh Python process.")
    _DPI_AWARE = True


# Who may change a program we are about to run: LocalSystem, Administrators,
# TrustedInstaller, OWNER RIGHTS (the owner is checked separately) and this user.
_TRUSTED_SIDS = {
    "S-1-5-18",
    "S-1-5-32-544",
    "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464",
}
# Write data / add file, append / add folder, delete child, delete, change the
# permissions or owner, and the generic write and all rights.
_WRITE_MASK = 0x2 | 0x4 | 0x40 | 0x10000 | 0x40000 | 0x80000 | 0x10000000 | 0x40000000


def only_trusted_can_write(path: str) -> bool:
    """True when `path` is owned by, and writable only by, this user, the system
    or administrators. Anything that cannot be read or understood is False."""
    if sys.platform != "win32":
        return False
    from ctypes import wintypes

    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    pvoid = ctypes.c_void_p
    ppvoid = ctypes.POINTER(pvoid)
    kernel.LocalFree.argtypes = [pvoid]
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    adv.ConvertSidToStringSidW.argtypes = [pvoid, ctypes.POINTER(wintypes.LPWSTR)]
    adv.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    adv.GetTokenInformation.argtypes = [
        wintypes.HANDLE, ctypes.c_int, pvoid, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)
    ]
    adv.GetNamedSecurityInfoW.argtypes = [
        wintypes.LPCWSTR, ctypes.c_int, wintypes.DWORD, ppvoid, ppvoid, ppvoid, ppvoid, ppvoid
    ]
    adv.GetNamedSecurityInfoW.restype = wintypes.DWORD
    adv.GetAce.argtypes = [pvoid, wintypes.DWORD, ppvoid]

    def sid_text(sid: int) -> str | None:
        out = wintypes.LPWSTR()
        if not adv.ConvertSidToStringSidW(sid, ctypes.byref(out)):
            return None
        try:
            return out.value
        finally:
            kernel.LocalFree(ctypes.cast(out, pvoid))

    token = wintypes.HANDLE()
    if not adv.OpenProcessToken(kernel.GetCurrentProcess(), 0x8, ctypes.byref(token)):
        return False
    try:
        buf = ctypes.create_string_buffer(256)
        size = wintypes.DWORD()
        if not adv.GetTokenInformation(token, 1, buf, len(buf), ctypes.byref(size)):
            return False
        me = sid_text(pvoid.from_buffer(buf).value)
    finally:
        kernel.CloseHandle(token)
    if not me:
        return False
    trusted = _TRUSTED_SIDS | {me}

    owner, dacl, sd = pvoid(), pvoid(), pvoid()
    if adv.GetNamedSecurityInfoW(
        str(path), 1, 0x1 | 0x4, ctypes.byref(owner), None, ctypes.byref(dacl), None, ctypes.byref(sd)
    ):
        return False
    try:
        if not dacl.value or sid_text(owner.value) not in trusted:  # no DACL: everyone may write
            return False
        count = ctypes.c_ushort.from_address(dacl.value + 4).value
        for i in range(count):
            ace = pvoid()
            if not adv.GetAce(dacl, i, ctypes.byref(ace)):
                return False
            kind = ctypes.c_ubyte.from_address(ace.value).value
            flags = ctypes.c_ubyte.from_address(ace.value + 1).value
            if flags & 0x8 or kind == 1:  # inherit-only, or a deny entry
                continue
            if kind != 0:
                return False
            mask = ctypes.c_uint32.from_address(ace.value + 4).value
            if mask & _WRITE_MASK and sid_text(ace.value + 8) not in trusted | {"S-1-3-4"}:
                return False
        return True
    finally:
        kernel.LocalFree(sd)
