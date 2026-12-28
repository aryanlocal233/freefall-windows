"""Paste long text into Windows 11 Notepad instead of typing it.

Notepad drops and repeats characters of long simulated typing even one
character at a time (public #1260 slowed it down). Pasting goes through the
clipboard: the user's copied text is put back afterwards. A copied picture or
file cannot be put back.
"""

from __future__ import annotations

import ctypes
import os
import time
from ctypes import wintypes

PASTE_APPS = {"notepad.exe"}
PASTE_FROM_CHARS = 40
_CF_UNICODETEXT = 13


def _libs():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
    ]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HANDLE
    kernel32.GlobalLock.argtypes = [wintypes.HANDLE]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HANDLE]
    kernel32.GlobalFree.argtypes = [wintypes.HANDLE]
    return user32, kernel32


def foreground_app() -> str:
    """The front window's program file name in lower case, or "" when unknown."""
    user32, kernel32 = _libs()
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), ctypes.byref(pid))
    process = kernel32.OpenProcess(0x1000, False, pid.value)
    if not process:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        if not kernel32.QueryFullProcessImageNameW(process, 0, buf, ctypes.byref(size)):
            return ""
        return os.path.basename(buf.value).lower()
    finally:
        kernel32.CloseHandle(process)


def _open(user32) -> bool:
    # Another program may hold the clipboard for a moment.
    for _ in range(10):
        if user32.OpenClipboard(None):
            return True
        time.sleep(0.02)
    return False


def get_text() -> str | None:
    """The copied text, or None when the clipboard holds no text."""
    user32, kernel32 = _libs()
    if not _open(user32):
        return None
    try:
        handle = user32.GetClipboardData(_CF_UNICODETEXT)
        pointer = kernel32.GlobalLock(handle) if handle else None
        if not pointer:
            return None
        try:
            return ctypes.wstring_at(pointer)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def set_text(text: str) -> bool:
    user32, kernel32 = _libs()
    data = text.encode("utf-16-le", "surrogatepass") + b"\0\0"
    if not _open(user32):
        return False
    try:
        user32.EmptyClipboard()
        handle = kernel32.GlobalAlloc(0x2, len(data))  # GMEM_MOVEABLE
        pointer = kernel32.GlobalLock(handle) if handle else None
        if not pointer:
            return False
        ctypes.memmove(pointer, data, len(data))
        kernel32.GlobalUnlock(handle)
        if not user32.SetClipboardData(_CF_UNICODETEXT, handle):
            kernel32.GlobalFree(handle)
            return False
        return True
    finally:
        user32.CloseClipboard()


def paste(text: str, press_ctrl_v) -> bool:
    """Put `text` in the front app with Ctrl+V. False: nothing was pasted."""
    before = get_text()
    if not set_text(text.replace("\n", "\r\n")):
        return False
    try:
        press_ctrl_v()
        time.sleep(0.5)  # the app reads the clipboard after the keys arrive
    finally:
        if before is not None:
            set_text(before)
    return True
