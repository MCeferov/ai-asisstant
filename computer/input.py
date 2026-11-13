"""Keyboard and mouse input.

Text is typed through SendInput with KEYEVENTF_UNICODE rather than through
per-key scancodes. That matters here: the user writes Azerbaijani, and
ə ğ ı ö ş ü ç do not exist on most active keyboard layouts. Unicode injection
delivers the exact character regardless of layout, which scancode-based typing
(including pyautogui's) cannot do.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import time

user32 = ctypes.WinDLL("user32")   # private instance; see computer/desktop.py

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_ABSOLUTE = 0x8000

ULONG_PTR = ctypes.POINTER(ctypes.c_ulong)


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD),
        ("dwFlags", wt.DWORD), ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD),
        ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wt.DWORD), ("u", _INPUTUNION)]


VK_CODES: dict[str, int] = {
    "backspace": 0x08, "tab": 0x09, "enter": 0x0D, "return": 0x0D,
    "shift": 0x10, "ctrl": 0x11, "control": 0x11, "alt": 0x12,
    "pause": 0x13, "capslock": 0x14, "esc": 0x1B, "escape": 0x1B,
    "space": 0x20, "pageup": 0x21, "pagedown": 0x22, "end": 0x23,
    "home": 0x24, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "insert": 0x2D, "delete": 0x2E, "del": 0x2E,
    "win": 0x5B, "windows": 0x5B, "lwin": 0x5B, "rwin": 0x5C, "apps": 0x5D,
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74, "f6": 0x75,
    "f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
    # Media keys: every player that registers with Windows media controls
    # (Spotify, YouTube in a browser, Windows Media Player) obeys these.
    "volume_mute": 0xAD, "volume_down": 0xAE, "volume_up": 0xAF,
    "media_next": 0xB0, "media_prev": 0xB1, "media_stop": 0xB2, "media_play_pause": 0xB3,
}
for _c in "abcdefghijklmnopqrstuvwxyz":
    VK_CODES[_c] = ord(_c.upper())
for _d in "0123456789":
    VK_CODES[_d] = ord(_d)


def _send(*inputs: INPUT) -> int:
    array = (INPUT * len(inputs))(*inputs)
    return int(user32.SendInput(len(inputs), array, ctypes.sizeof(INPUT)))


def _key_input(vk: int, up: bool) -> INPUT:
    return INPUT(type=INPUT_KEYBOARD,
                 ki=KEYBDINPUT(wVk=vk, wScan=0,
                               dwFlags=KEYEVENTF_KEYUP if up else 0,
                               time=0, dwExtraInfo=None))


def _unicode_input(code_unit: int, up: bool) -> INPUT:
    flags = KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if up else 0)
    return INPUT(type=INPUT_KEYBOARD,
                 ki=KEYBDINPUT(wVk=0, wScan=code_unit, dwFlags=flags,
                               time=0, dwExtraInfo=None))


# ── Keyboard ─────────────────────────────────────────────────────────────────

def type_text(text: str, *, interval: float = 0.004) -> bool:
    """Type arbitrary Unicode text into the focused control.

    Newlines are sent as real Enter presses, because a UNICODE-injected \\n is
    ignored by most edit controls. Characters outside the BMP are sent as their
    surrogate pair, which is what the Windows message loop expects.
    """
    if not text:
        return True
    for char in text:
        if char == "\n":
            press_key("enter")
            continue
        if char == "\r":
            continue
        if char == "\t":
            press_key("tab")
            continue
        code = ord(char)
        if code > 0xFFFF:
            offset = code - 0x10000
            units = [0xD800 + (offset >> 10), 0xDC00 + (offset & 0x3FF)]
        else:
            units = [code]
        for unit in units:
            _send(_unicode_input(unit, up=False), _unicode_input(unit, up=True))
        if interval:
            time.sleep(interval)
    return True


def press_key(key: str, *, presses: int = 1) -> bool:
    vk = VK_CODES.get((key or "").lower().strip())
    if vk is None:
        return False
    for _ in range(max(1, presses)):
        _send(_key_input(vk, up=False), _key_input(vk, up=True))
        time.sleep(0.012)
    return True


def hotkey(*keys: str) -> bool:
    """Press keys as a chord, e.g. hotkey('ctrl', 'a')."""
    codes = [VK_CODES.get((k or "").lower().strip()) for k in keys]
    if not codes or any(c is None for c in codes):
        return False
    downs = [_key_input(c, up=False) for c in codes]          # type: ignore[arg-type]
    ups = [_key_input(c, up=True) for c in reversed(codes)]   # type: ignore[arg-type]
    _send(*downs)
    time.sleep(0.03)
    _send(*ups)
    time.sleep(0.03)
    return True


def clear_field() -> bool:
    """Select-all then delete — the reliable way to empty an unknown edit box."""
    if not hotkey("ctrl", "a"):
        return False
    return press_key("delete")


# ── Mouse ────────────────────────────────────────────────────────────────────

def get_cursor_pos() -> tuple[int, int]:
    point = wt.POINT()
    user32.GetCursorPos(ctypes.byref(point))
    return int(point.x), int(point.y)


def move_to(x: int, y: int, *, smooth: bool = True, duration: float = 0.12) -> bool:
    """Move the cursor in physical screen pixels.

    A few interpolated steps are used by default because some applications
    (Electron ones especially) only register hover state on real movement, and
    a hover is often what makes a click target appear.
    """
    x, y = int(x), int(y)
    if smooth and duration > 0:
        sx, sy = get_cursor_pos()
        steps = max(2, int(duration / 0.012))
        for i in range(1, steps + 1):
            user32.SetCursorPos(int(sx + (x - sx) * i / steps),
                                int(sy + (y - sy) * i / steps))
            time.sleep(duration / steps)
    user32.SetCursorPos(x, y)
    return True


def _button_flags(button: str) -> tuple[int, int]:
    b = (button or "left").lower()
    if b == "right":
        return MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
    if b == "middle":
        return MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP
    return MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP


def _button_event(flag: int) -> INPUT:
    return INPUT(type=INPUT_MOUSE,
                 mi=MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=flag,
                               time=0, dwExtraInfo=None))


def mouse_down(button: str = "left") -> bool:
    """Press and hold a button at the current cursor position (drag start)."""
    _send(_button_event(_button_flags(button)[0]))
    return True


def mouse_up(button: str = "left") -> bool:
    _send(_button_event(_button_flags(button)[1]))
    return True


def click(x: int | None = None, y: int | None = None, *,
          button: str = "left", clicks: int = 1, move_first: bool = True) -> bool:
    if x is not None and y is not None and move_first:
        move_to(x, y)
        time.sleep(0.04)
    down, up = _button_flags(button)
    for i in range(max(1, clicks)):
        _send(_button_event(down), _button_event(up))
        if i + 1 < clicks:
            time.sleep(0.06)
    return True


def double_click(x: int | None = None, y: int | None = None) -> bool:
    return click(x, y, clicks=2)


def right_click(x: int | None = None, y: int | None = None) -> bool:
    return click(x, y, button="right")


def scroll(amount: int, x: int | None = None, y: int | None = None) -> bool:
    """Scroll by notches; positive scrolls up, negative down."""
    if x is not None and y is not None:
        move_to(x, y)
        time.sleep(0.04)
    _send(INPUT(type=INPUT_MOUSE,
                mi=MOUSEINPUT(dx=0, dy=0, mouseData=int(amount) * 120,
                              dwFlags=MOUSEEVENTF_WHEEL, time=0, dwExtraInfo=None)))
    return True


def drag(x1: int, y1: int, x2: int, y2: int, *, duration: float = 0.35) -> bool:
    move_to(x1, y1)
    time.sleep(0.06)
    mouse_down("left")
    time.sleep(0.06)
    move_to(x2, y2, smooth=True, duration=duration)
    time.sleep(0.06)
    return mouse_up("left")
