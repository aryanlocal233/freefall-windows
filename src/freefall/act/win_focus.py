"""What has keyboard focus, read through UI Automation, so the safety gate can
judge a `type` line by the box it lands in instead of asking about every one.

Deliberately narrow: only text boxes, and only in apps where typing into one
runs nothing. Anything else is None, which keeps the gate's "unknown focus".
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes

from .win_paste import foreground_app
from .win_uia import _automation, _method, _release

_GET_FOCUSED_ELEMENT = 8
_CONTROL_TYPE = 21
_NAME = 23
_PASSWORD = 35

_COMBOBOX, _EDIT, _DOCUMENT = 50003, 50004, 50030
# A browser's Document is the page itself, where letters are shortcuts, so only
# its boxes count. No terminals, editors with terminals, Explorer or Run.
_BOXES = {
    "chrome.exe": (_EDIT, _COMBOBOX),
    "brave.exe": (_EDIT, _COMBOBOX),
    "msedge.exe": (_EDIT, _COMBOBOX),
    "firefox.exe": (_EDIT, _COMBOBOX),
    "searchhost.exe": (_EDIT,),
    "notepad.exe": (_EDIT, _DOCUMENT),
}
# Apps where Return in the text area only starts a new line.
_PLAIN_EDITORS = frozenset({"notepad.exe"})


def describe(app: str | None, control: int, name: str, password: bool) -> dict | None:
    """The element as the safety gate reads it, or None when it must not vouch."""
    if app is None or control not in _BOXES.get(app, ()):
        return None
    if password:
        return {"role": "password", "reported_focus": True}
    element = {"role": "document" if control == _DOCUMENT else "field", "title": " ".join(name.split())[:200]}
    element["reported_focus"] = True  # gate.REPORTED_FOCUS: what keys reach now
    if app in _PLAIN_EDITORS:
        element["plain_editor"] = True
    return element


def focused_box() -> dict | None:
    """The focused text box of the app in front, or None."""
    app = foreground_app()
    if app not in _BOXES:
        return None
    oleaut32 = ctypes.WinDLL("oleaut32")
    oleaut32.SysFreeString.argtypes = [ctypes.c_void_p]
    automation = element = None
    try:
        automation = _automation()
        element = ctypes.c_void_p()
        get = _method(automation, _GET_FOCUSED_ELEMENT, ctypes.POINTER(ctypes.c_void_p))
        if get(ctypes.byref(element)) < 0 or not element:
            return None
        control, password = ctypes.c_int(), wintypes.BOOL()
        if _method(element, _CONTROL_TYPE, ctypes.POINTER(ctypes.c_int))(ctypes.byref(control)) < 0:
            return None
        if _method(element, _PASSWORD, ctypes.POINTER(wintypes.BOOL))(ctypes.byref(password)) < 0:
            return None
        text, name = ctypes.c_void_p(), ""
        if _method(element, _NAME, ctypes.POINTER(ctypes.c_void_p))(ctypes.byref(text)) >= 0 and text:
            name = ctypes.wstring_at(text)
            oleaut32.SysFreeString(text)
        return describe(app, control.value, name, bool(password.value))
    except OSError:
        return None
    finally:
        _release(element)
        _release(automation)
