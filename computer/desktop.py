"""Windows window and process control.

Built on ctypes rather than pywin32: the calls needed here are a handful of
user32 entry points, and the project already talks to user32 this way, so
adding a compiled dependency would buy nothing.

DPI awareness matters more than it looks. An unaware process is lied to by
Windows — it sees virtualised coordinates, so a click computed from a
screenshot lands in the wrong place on any display that is not at 100%
scaling. Everything in this package assumes ensure_dpi_awareness() ran first.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import time
from dataclasses import dataclass

import psutil

# Private DLL instances, not ctypes.windll: windll's function objects are shared
# process-wide and other libraries change their restype/argtypes, which once
# broke handle passing in computer/screen.py mid-session.
user32 = ctypes.WinDLL("user32")
kernel32 = ctypes.WinDLL("kernel32")
gdi32 = ctypes.WinDLL("gdi32")

# ShowWindow
SW_HIDE = 0
SW_SHOWNORMAL = 1
SW_SHOWMINIMIZED = 2
SW_MAXIMIZE = 3
SW_SHOW = 5
SW_MINIMIZE = 6
SW_RESTORE = 9

WM_CLOSE = 0x0010

_dpi_ready = False


# ── DPI ──────────────────────────────────────────────────────────────────────

def ensure_dpi_awareness() -> str:
    """Opt into per-monitor DPI awareness. Safe to call more than once.

    Must run before any window is created, so callers invoke it at import time
    of the application entry point.
    """
    global _dpi_ready
    if _dpi_ready:
        return "already"
    _dpi_ready = True
    # Per-Monitor v2 (Windows 10 1703+) is the only mode where window rects and
    # screenshot pixels agree on a mixed-DPI multi-monitor setup.
    try:
        DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)
        if user32.SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2):
            return "per-monitor-v2"
    except (AttributeError, OSError):
        pass
    try:
        # PROCESS_PER_MONITOR_DPI_AWARE = 2
        if ctypes.windll.shcore.SetProcessDpiAwareness(2) == 0:
            return "per-monitor"
    except (AttributeError, OSError):
        pass
    try:
        if user32.SetProcessDPIAware():
            return "system"
    except (AttributeError, OSError):
        pass
    return "none"


def get_scale_factor() -> float:
    """UI scale of the primary monitor (1.0 = 100%, 1.5 = 150%)."""
    try:
        dc = user32.GetDC(0)
        LOGPIXELSX = 88
        dpi = gdi32.GetDeviceCaps(dc, LOGPIXELSX)
        user32.ReleaseDC(0, dc)
        if dpi:
            return round(dpi / 96.0, 4)
    except OSError:
        pass
    return 1.0


def get_screen_size() -> tuple[int, int]:
    """Primary monitor size in physical pixels."""
    return int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))


def get_virtual_screen() -> tuple[int, int, int, int]:
    """Bounding box of all monitors as (left, top, width, height).

    Left/top can be negative when a secondary monitor sits above or to the left
    of the primary one.
    """
    SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN = 76, 77
    SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 78, 79
    return (
        int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN)),
        int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN)),
        int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)),
        int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)),
    )


# ── Windows ──────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    title: str
    pid: int
    process: str
    rect: tuple[int, int, int, int]  # left, top, right, bottom
    minimized: bool

    @property
    def width(self) -> int:
        return self.rect[2] - self.rect[0]

    @property
    def height(self) -> int:
        return self.rect[3] - self.rect[1]

    @property
    def center(self) -> tuple[int, int]:
        return ((self.rect[0] + self.rect[2]) // 2, (self.rect[1] + self.rect[3]) // 2)


def _window_title(hwnd: int) -> str:
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value.strip()


def _window_pid(hwnd: int) -> int:
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def _process_name(pid: int) -> str:
    try:
        return psutil.Process(pid).name()
    except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError):
        return ""


def _window_rect(hwnd: int) -> tuple[int, int, int, int]:
    rect = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))


def _build_info(hwnd: int) -> WindowInfo:
    pid = _window_pid(hwnd)
    return WindowInfo(
        hwnd=int(hwnd),
        title=_window_title(hwnd),
        pid=pid,
        process=_process_name(pid),
        rect=_window_rect(hwnd),
        minimized=bool(user32.IsIconic(hwnd)),
    )


def list_windows(*, visible_only: bool = True, titled_only: bool = True) -> list[WindowInfo]:
    """Every top-level window, most recently active first."""
    found: list[int] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def callback(hwnd, _lparam):
        if visible_only and not user32.IsWindowVisible(hwnd):
            return True
        if titled_only and user32.GetWindowTextLengthW(hwnd) <= 0:
            return True
        found.append(int(hwnd))
        return True

    user32.EnumWindows(callback, 0)
    return [_build_info(h) for h in found]


def get_active_window() -> WindowInfo | None:
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    return _build_info(hwnd)


def find_window(
    *,
    title_contains: str = "",
    process: str = "",
    exclude_hwnd: int = 0,
) -> WindowInfo | None:
    """Best match for a window: exact title first, then the largest window.

    Size is the tiebreaker rather than title length because applications spawn
    small auxiliary windows (Opera's "Picture in Picture", tooltips, splash
    screens) whose titles are short; the main window is the big one.
    """
    needle = (title_contains or "").casefold().strip()
    proc = (process or "").casefold().strip().removesuffix(".exe")
    candidates: list[tuple[int, int, WindowInfo]] = []

    for win in list_windows():
        if exclude_hwnd and win.hwnd == exclude_hwnd:
            continue
        if proc and win.process.casefold().removesuffix(".exe") != proc:
            continue
        if needle and needle not in win.title.casefold():
            continue
        if not needle and not proc:
            continue
        exact = 0 if needle and win.title.casefold() == needle else 1
        area = win.width * win.height
        candidates.append((exact, -area, win))

    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]))
    return candidates[0][2]


def wait_for_window(
    *,
    title_contains: str = "",
    process: str = "",
    timeout: float = 12.0,
    poll: float = 0.25,
) -> WindowInfo | None:
    """Block until a matching window exists, or the timeout expires.

    This is the primitive that turns "I launched it" into "it is actually
    running" — no caller should report success without it.
    """
    deadline = time.monotonic() + max(0.1, timeout)
    while time.monotonic() < deadline:
        win = find_window(title_contains=title_contains, process=process)
        if win is not None:
            return win
        time.sleep(poll)
    return None


def focus_window(hwnd: int, *, timeout: float = 2.0) -> bool:
    """Bring a window to the foreground and confirm it got there.

    Windows refuses SetForegroundWindow from a process that does not own the
    current foreground window, so the input queues are briefly attached — the
    standard workaround — and the result is then verified rather than assumed.
    """
    if not hwnd or not user32.IsWindow(hwnd):
        return False

    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)

    foreground = user32.GetForegroundWindow()
    this_thread = kernel32.GetCurrentThreadId()
    target_thread = user32.GetWindowThreadProcessId(hwnd, None)
    fore_thread = user32.GetWindowThreadProcessId(foreground, None) if foreground else 0

    attached: list[int] = []
    try:
        for tid in {target_thread, fore_thread} - {this_thread, 0}:
            if user32.AttachThreadInput(this_thread, tid, True):
                attached.append(tid)
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        user32.SetActiveWindow(hwnd)
    finally:
        for tid in attached:
            user32.AttachThreadInput(this_thread, tid, False)

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if user32.GetForegroundWindow() == hwnd:
            return True
        time.sleep(0.05)
    return False


def restore_window(hwnd: int) -> bool:
    """Un-hide and un-minimise a window, then bring it to the front.

    Needed for applications minimised to the notification area: their window
    still exists but IsWindowVisible is false, so ShowWindow must run before
    any attempt to focus it.
    """
    if not hwnd or not user32.IsWindow(hwnd):
        return False
    if not user32.IsWindowVisible(hwnd):
        user32.ShowWindow(hwnd, SW_SHOW)
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    else:
        user32.ShowWindow(hwnd, SW_SHOWNORMAL)
    return focus_window(hwnd)


def find_hidden_main_window(processes: tuple[str, ...]) -> WindowInfo | None:
    """Largest non-visible top-level window belonging to any of these processes.

    Tray-minimised apps keep their real window around but hidden. Helper
    windows (IME hosts, notify-icon sinks, broadcast sinks) are filtered out by
    requiring a sensible size and a title.
    """
    targets = {p.casefold().removesuffix(".exe") for p in processes if p}
    if not targets:
        return None

    candidates: list[WindowInfo] = []
    for win in list_windows(visible_only=False, titled_only=True):
        if win.process.casefold().removesuffix(".exe") not in targets:
            continue
        if win.width < 300 or win.height < 200:
            continue
        title = win.title.casefold()
        if any(marker in title for marker in
               ("ime", "notifyicon", "broadcasteventwindow", "gdi+ window",
                "msctfime", "input trap", "hidden")):
            continue
        candidates.append(win)

    if not candidates:
        return None
    return max(candidates, key=lambda w: w.width * w.height)


def close_window(hwnd: int) -> bool:
    """Ask a window to close (WM_CLOSE). Does not force-kill."""
    if not hwnd or not user32.IsWindow(hwnd):
        return False
    return bool(user32.PostMessageW(hwnd, WM_CLOSE, 0, 0))


def window_exists(hwnd: int) -> bool:
    return bool(hwnd) and bool(user32.IsWindow(hwnd))


# ── Processes ────────────────────────────────────────────────────────────────

def find_processes(name: str) -> list[psutil.Process]:
    """Running processes whose executable matches name (with or without .exe)."""
    target = (name or "").casefold().strip().removesuffix(".exe")
    if not target:
        return []
    matches = []
    for proc in psutil.process_iter(["name"]):
        try:
            pname = (proc.info.get("name") or "").casefold().removesuffix(".exe")
            if pname == target:
                matches.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return matches


def is_process_running(name: str) -> bool:
    return bool(find_processes(name))


def wait_for_process(name: str, *, timeout: float = 12.0, poll: float = 0.25) -> bool:
    deadline = time.monotonic() + max(0.1, timeout)
    while time.monotonic() < deadline:
        if is_process_running(name):
            return True
        time.sleep(poll)
    return False
