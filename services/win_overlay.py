"""Windows pencere: click-through ve HWND yardimcilari."""

from __future__ import annotations

import ctypes
from ctypes import wintypes

GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020

_user32 = ctypes.windll.user32


def get_tk_hwnd(widget) -> int:
    """Tk widget icin gercek HWND."""
    hwnd = int(widget.winfo_id())
    parent = _user32.GetParent(hwnd)
    return int(parent) if parent else hwnd


def set_click_through(hwnd: int, enabled: bool) -> bool:
    """True: fare tiklari alttaki masaustune gecer."""
    try:
        style = _user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        if enabled:
            style |= WS_EX_LAYERED | WS_EX_TRANSPARENT
        else:
            style &= ~WS_EX_TRANSPARENT
            style |= WS_EX_LAYERED
        _user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
        return True
    except Exception:
        return False


def set_topmost(hwnd: int, enabled: bool) -> None:
    HWND_TOPMOST = -1
    HWND_NOTOPMOST = -2
    SWP_NOMOVE = 0x0002
    SWP_NOSIZE = 0x0001
    flag = HWND_TOPMOST if enabled else HWND_NOTOPMOST
    _user32.SetWindowPos(hwnd, flag, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE)
