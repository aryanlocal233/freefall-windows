"""Click through Windows UI Automation, so the user's mouse pointer stays put.

`click_at` returns False when the element under the point has no action to
invoke; the caller then has to ask before using the real mouse.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from uuid import UUID

CLSID_CUIAUTOMATION = UUID("ff48dba4-60ef-4201-aa87-54103eef594e")
IID_IUIAUTOMATION = UUID("30cbe57d-d9d0-452a-ab13-7ac5ac4825ee")

# vtable slots (UIAutomationClient.h)
_RELEASE = 2
_ELEMENT_FROM_POINT = 7
_SET_FOCUS = 3
_GET_CURRENT_PATTERN = 16
_GET_CONTROL_TYPE = 21
_PATTERN_ACTION = 3

# (pattern id, its action is the first method): Invoke, SelectionItem.Select,
# Toggle, ExpandCollapse.Expand.
_PATTERNS = (10000, 10010, 10015, 10005)
# Edit, Document: a click there means "type here", so focus it.
_TEXT_CONTROLS = (50004, 50030)


def _guid(value: UUID):
    return (ctypes.c_byte * 16).from_buffer_copy(value.bytes_le)


def _method(obj: ctypes.c_void_p, slot: int, *argtypes):
    table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    prototype = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)
    function = prototype(table[slot])
    return lambda *args: function(obj, *args)


def _release(obj: ctypes.c_void_p) -> None:
    if obj:
        _method(obj, _RELEASE)()


def _automation() -> ctypes.c_void_p:
    ole32 = ctypes.OleDLL("ole32")
    try:
        ole32.CoInitializeEx(None, 0)
    except OSError:
        pass  # already initialised on this thread in another mode
    out = ctypes.c_void_p()
    ole32.CoCreateInstance(
        _guid(CLSID_CUIAUTOMATION), None, 1, _guid(IID_IUIAUTOMATION), ctypes.byref(out)
    )
    return out


def click_at(x: int, y: int) -> bool:
    """Do what a left click at screen pixel (x, y) would do, without a mouse."""
    automation = element = None
    try:
        automation = _automation()
        element = ctypes.c_void_p()
        found = _method(automation, _ELEMENT_FROM_POINT, wintypes.POINT, ctypes.POINTER(ctypes.c_void_p))
        if found(wintypes.POINT(int(x), int(y)), ctypes.byref(element)) < 0 or not element:
            return False
        kind = ctypes.c_int()
        _method(element, _GET_CONTROL_TYPE, ctypes.POINTER(ctypes.c_int))(ctypes.byref(kind))
        if kind.value in _TEXT_CONTROLS:
            return _method(element, _SET_FOCUS)() >= 0
        for pattern_id in _PATTERNS:
            pattern = ctypes.c_void_p()
            get = _method(element, _GET_CURRENT_PATTERN, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))
            if get(pattern_id, ctypes.byref(pattern)) < 0 or not pattern:
                continue
            try:
                return _method(pattern, _PATTERN_ACTION)() >= 0
            finally:
                _release(pattern)
        return False
    except OSError:
        return False
    finally:
        _release(element)
        _release(automation)
