"""Computer control — the single surface the agent uses to drive Windows.

Composed from four mechanism modules (desktop/input/screen/uia). The value
added here is *verification*: launching an application is not the same as the
application being ready, and this layer does not report success until it has
observed the window.

Application launching reuses actions.open_app, which already resolves aliases,
Store AppIDs and Steam targets; it is not reimplemented.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from computer import desktop, input, screen, uia  # noqa: A004  (input shadows a builtin by design)
from computer.desktop import WindowInfo

__all__ = [
    "ActionResult", "AppSpec", "APPS",
    "ensure_ready", "resolve_app",
    "open_application", "close_application", "focus_application",
    "get_active_window", "list_running_applications", "is_app_running",
    "click", "double_click", "right_click", "type_text", "press_key",
    "hotkey", "scroll", "drag", "clear_field",
    "screenshot", "locate_text", "wait_for_text", "read_screen_text",
    "wait_for_window", "app_window",
    "desktop", "input", "screen", "uia", "WindowInfo",
]


@dataclass
class ActionResult:
    ok: bool
    message: str
    detail: str = ""
    data: dict = field(default_factory=dict)

    def __bool__(self) -> bool:
        return self.ok


@dataclass(frozen=True)
class AppSpec:
    """What an application is called, and how to tell that it is really up."""
    key: str
    display: str
    launch: str                            # passed to actions.open_app.open_app
    processes: tuple[str, ...] = ()        # candidate executables; any match counts
    title_hint: str = ""                   # substring of the main window title
    startup_timeout: float = 25.0          # Electron apps are slow on a cold start
    # Protocol URL that tells an already-running instance to show its window.
    # Required for apps that destroy their window when minimised to the tray
    # (Steam does this — it leaves zero top-level windows behind).
    show_url: str = ""

    @property
    def process(self) -> str:
        return self.processes[0] if self.processes else ""


# Process names verified against a live system — WhatsApp in particular runs as
# WhatsApp.Root.exe when installed from the Store, not WhatsApp.exe.
APPS: dict[str, AppSpec] = {
    "whatsapp": AppSpec("whatsapp", "WhatsApp", "whatsapp",
                        ("WhatsApp.exe", "WhatsApp.Root.exe"), "WhatsApp", 30.0),
    "discord": AppSpec("discord", "Discord", "discord",
                       ("Discord.exe",), "Discord", 35.0),
    # Steam's visible windows belong to steamwebhelper.exe, not steam.exe, so
    # both are listed — otherwise the window is only ever found by title.
    "steam": AppSpec("steam", "Steam", "steam",
                     ("steam.exe", "steamwebhelper.exe"), "Steam", 40.0,
                     show_url="steam://open/main"),
    "chrome": AppSpec("chrome", "Chrome", "chrome",
                      ("chrome.exe",), "Chrome", 20.0),
    "edge": AppSpec("edge", "Microsoft Edge", "edge",
                    ("msedge.exe",), "Edge", 20.0),
    "firefox": AppSpec("firefox", "Firefox", "firefox",
                       ("firefox.exe",), "Firefox", 20.0),
    "opera": AppSpec("opera", "Opera", "opera",
                     ("opera.exe",), "Opera", 20.0),
    "spotify": AppSpec("spotify", "Spotify", "spotify",
                       ("Spotify.exe",), "Spotify", 25.0),
    "telegram": AppSpec("telegram", "Telegram", "telegram",
                        ("Telegram.exe",), "Telegram", 20.0),
    "explorer": AppSpec("explorer", "Dosya Gezgini", "explorer",
                        ("explorer.exe",), "", 10.0),
    "notepad": AppSpec("notepad", "Notepad", "notepad",
                       ("notepad.exe",), "Notepad", 10.0),
    "code": AppSpec("code", "VS Code", "code",
                    ("Code.exe",), "Visual Studio Code", 30.0),
    "calc": AppSpec("calc", "Hesap Makinesi", "calc",
                    ("CalculatorApp.exe", "calc.exe"), "Calculator", 12.0),
    "terminal": AppSpec("terminal", "Terminal", "terminal",
                        ("WindowsTerminal.exe", "cmd.exe"), "", 12.0),
}

# Spoken/written aliases, including Azerbaijani spellings and common misspellings.
_ALIASES = {
    "whatsapp": "whatsapp", "whats app": "whatsapp", "vatsap": "whatsapp",
    "vatsapp": "whatsapp", "watsap": "whatsapp", "vatsp": "whatsapp",
    "discord": "discord", "diskord": "discord", "diskort": "discord",
    "steam": "steam", "stim": "steam", "steym": "steam",
    "chrome": "chrome", "google chrome": "chrome", "krom": "chrome",
    "edge": "edge", "microsoft edge": "edge",
    "firefox": "firefox",
    "spotify": "spotify", "spotifay": "spotify",
    "telegram": "telegram",
    "explorer": "explorer", "dosya gezgini": "explorer", "file explorer": "explorer",
    "fayl menecer": "explorer", "kompüter": "explorer",
    "notepad": "notepad", "not defteri": "notepad", "qeyd defteri": "notepad",
    "vscode": "code", "vs code": "code", "code": "code",
    "calculator": "calc", "hesap makinesi": "calc", "kalkulyator": "calc",
    "terminal": "terminal", "cmd": "terminal", "powershell": "terminal",
}


def ensure_ready() -> str:
    """Prepare the process for automation. Call once at startup."""
    return desktop.ensure_dpi_awareness()


def resolve_app(name: str) -> AppSpec | None:
    """Map a spoken application name to a known spec."""
    key = " ".join((name or "").split()).casefold()
    if not key:
        return None
    if key in APPS:
        return APPS[key]
    if key in _ALIASES:
        return APPS[_ALIASES[key]]
    # Tolerate suffixed forms like "whatsapp-i", "discord-da", "steam-den".
    stripped = key.replace("-", " ").split()[0] if "-" in key else key
    if stripped in _ALIASES:
        return APPS[_ALIASES[stripped]]
    for alias, target in _ALIASES.items():
        if key.startswith(alias):
            return APPS[target]
    return None


# ── Applications ─────────────────────────────────────────────────────────────

def app_window(spec: AppSpec) -> WindowInfo | None:
    """The application's main window, if it has one right now.

    Preference order matters: a process match is authoritative, but some apps
    host their window in a helper process (Store apps under
    ApplicationFrameHost), so the title is the fallback.
    """
    for process in spec.processes:
        win = desktop.find_window(process=process)
        if win is not None:
            return win
    if spec.title_hint:
        return desktop.find_window(title_contains=spec.title_hint)
    return None


def is_app_running(spec: AppSpec) -> bool:
    if any(desktop.is_process_running(p) for p in spec.processes):
        return True
    return app_window(spec) is not None


def read_window(hwnd: int | None = None) -> str:
    """All readable text in a window (or the active one)."""
    if hwnd is None:
        win = desktop.get_active_window()
        if win is None:
            return ""
        hwnd = win.hwnd
    return screen.read_text(hwnd=hwnd)


def describe_screen(hwnd: int | None = None, limit: int = 60) -> list[str]:
    """Labels currently on screen, roughly in reading order.

    This is the 'observe' half of the loop: it lets the model discover what it
    can interact with instead of only knowing what was hard-coded.
    """
    if hwnd is None:
        win = desktop.get_active_window()
        if win is None:
            return []
        hwnd = win.hwnd

    labels: list[str] = []
    if uia.available():
        with uia.com_thread() as ready:
            if ready:
                root = uia.window_from_hwnd(hwnd)
                labels = [t for t in uia.collect_texts(root, limit=800) if len(t) > 1]

    if len(labels) < 4:
        image, origin = screen.capture_window(hwnd, focus_if_needed=True)
        words = screen.read_text_boxes(image=image, origin=origin) if image else []
        # Group words into lines so multi-word labels survive.
        rows: dict[int, list] = {}
        for word in words:
            rows.setdefault(word.top // 12, []).append(word)
        labels = []
        for key in sorted(rows):
            row = sorted(rows[key], key=lambda w: w.left)
            text = " ".join(w.text for w in row).strip()
            if len(text) > 1:
                labels.append(text)

    seen, unique = set(), []
    for label in labels:
        key = label.casefold()
        if key in seen:
            continue
        seen.add(key)
        unique.append(label)
        if len(unique) >= limit:
            break
    return unique


def click_element(text: str, *, hwnd: int | None = None,
                  double: bool = False) -> ActionResult:
    """Click the on-screen thing labelled `text`.

    Two strategies: the accessibility tree first (exact, works when the control
    is partly covered), then OCR position. Both are verified to the extent
    possible — a click that lands nowhere is reported as a failure rather than
    assumed to have worked.
    """
    target = " ".join((text or "").split())
    if not target:
        return ActionResult(False, "Nəyə klikləniləcəyi bildirilmədi.")

    if hwnd is None:
        win = desktop.get_active_window()
        if win is None:
            return ActionResult(False, "Aktiv pəncərə tapılmadı.")
        hwnd = win.hwnd

    desktop.restore_window(hwnd)
    time.sleep(0.2)

    # 1. Accessibility tree.
    if uia.available():
        with uia.com_thread() as ready:
            if ready:
                root = uia.window_from_hwnd(hwnd)
                control = uia.find_descendant(root, name=target, contains=True)
                if control is not None:
                    point = uia.control_center(control)
                    if uia.click(control):
                        return ActionResult(True, f"'{target}' üzərinə kliklədim.",
                                            "accessibility", {"point": point})

    # 2. On-screen text.
    image, origin = screen.capture_window(hwnd, focus_if_needed=True)
    match = None
    if image is not None:
        words = screen.read_text_boxes(image=image, origin=origin)
        match = _match_words(words, target)
    if match is None:
        visible = describe_screen(hwnd, limit=25)
        return ActionResult(
            False, f"Ekranda '{target}' tapılmadı.",
            "Görünənlər: " + ", ".join(visible[:12]) if visible else "",
        )

    x, y = match
    input.move_to(x, y)
    time.sleep(0.12)
    if double:
        input.double_click(x, y)
    else:
        input.click(x, y)
    return ActionResult(True, f"'{target}' üzərinə kliklədim.", "ocr",
                        {"point": (x, y)})


def _match_words(words, target: str) -> tuple[int, int] | None:
    """Locate a possibly multi-word label among OCR words."""
    from agent.language import ascii_fold

    needle = ascii_fold(target)
    parts = needle.split()
    if not parts or not words:
        return None

    n = len(parts)
    for i in range(len(words) - n + 1):
        window = words[i:i + n]
        joined = " ".join(ascii_fold(w.text.strip(".,:;!?()[]\"'")) for w in window)
        if joined == needle:
            left = min(w.left for w in window)
            top = min(w.top for w in window)
            right = max(w.left + w.width for w in window)
            bottom = max(w.top + w.height for w in window)
            return ((left + right) // 2, (top + bottom) // 2)

    for word in words:
        if needle in ascii_fold(word.text):
            return word.center
    return None


def _wait_for_visible_window(spec: AppSpec, timeout: float) -> WindowInfo | None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        win = app_window(spec)
        if win is not None:
            return win
        time.sleep(0.3)
    return None


def surface_application(spec: AppSpec) -> ActionResult:
    """Bring a tray-minimised application back onto the screen.

    Three strategies, in order of reliability:
      1. The app's own "show window" protocol URL, where one exists.
      2. Restoring a hidden top-level window it left behind.
      3. Re-running the launcher — single-instance apps respond by surfacing
         the existing window rather than starting a second copy.
    """
    import os

    # 1. Protocol.
    if spec.show_url:
        try:
            os.startfile(spec.show_url)
        except OSError as exc:
            print(f"[computer] {spec.show_url} failed: {exc}")
        else:
            # When the protocol works it responds in a few seconds; a longer
            # wait only delays the fallback for the cases where it does not
            # (e.g. Steam sitting on its login screen).
            win = _wait_for_visible_window(spec, 6.0)
            if win is not None:
                desktop.restore_window(win.hwnd)
                return ActionResult(True, f"{spec.display} önə gətirildi.",
                                    win.title, {"hwnd": win.hwnd})

    # 2. Hidden window left behind by the tray minimise.
    hidden = desktop.find_hidden_main_window(spec.processes)
    if hidden is not None and desktop.restore_window(hidden.hwnd):
        win = _wait_for_visible_window(spec, 4.0) or hidden
        return ActionResult(True, f"{spec.display} önə gətirildi.",
                            win.title, {"hwnd": win.hwnd})

    # 3. Re-launch; a single-instance app shows its window instead of duplicating.
    from actions.open_app import open_app

    launch_message = open_app(spec.launch)
    win = _wait_for_visible_window(spec, min(20.0, spec.startup_timeout))
    if win is not None:
        desktop.restore_window(win.hwnd)
        return ActionResult(True, f"{spec.display} önə gətirildi.",
                            win.title, {"hwnd": win.hwnd})

    return ActionResult(
        False,
        f"{spec.display} arxa fonda işləyir, amma pəncərəsini aça bilmədim.",
        launch_message or "Tepsi ikonundan əl ilə açmaq lazım ola bilər.",
    )


def open_application(name: str, *, focus: bool = True) -> ActionResult:
    """Launch (or focus) an application and confirm it is actually up."""
    spec = resolve_app(name)
    if spec is None:
        # Unknown app — fall back to the existing resolver, but still verify by
        # watching for a new window rather than trusting the launcher's message.
        from actions.open_app import open_app

        before = {w.hwnd for w in desktop.list_windows()}
        message = open_app(name)
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            new = [w for w in desktop.list_windows() if w.hwnd not in before]
            if new:
                target = max(new, key=lambda w: w.width * w.height)
                if focus:
                    desktop.focus_window(target.hwnd)
                return ActionResult(True, f"{name} açıldı.", target.title,
                                    {"hwnd": target.hwnd})
            time.sleep(0.3)
        return ActionResult(False, f"{name} açıla bilmədi.", message)

    if is_app_running(spec):
        win = app_window(spec)
        if win is not None:
            if not focus:
                return ActionResult(True, f"{spec.display} artıq işləyir.", "",
                                    {"hwnd": win.hwnd})
            if desktop.restore_window(win.hwnd):
                return ActionResult(True, f"{spec.display} önə gətirildi.",
                                    win.title, {"hwnd": win.hwnd})
            return ActionResult(False, f"{spec.display} açıqdır, amma önə gətirə bilmədim.",
                                win.title, {"hwnd": win.hwnd})

        # Running with no visible window — minimised to the notification area.
        # Saying "already running" here is useless: the user asked to see it.
        return surface_application(spec)

    from actions.open_app import open_app

    launch_message = open_app(spec.launch)

    # Poll for the window rather than trusting the launcher's return string:
    # os.startfile succeeds the moment the shell accepts the request, long
    # before (and regardless of whether) the application actually starts.
    deadline = time.monotonic() + spec.startup_timeout
    win = None
    while time.monotonic() < deadline:
        win = app_window(spec)
        if win is not None:
            break
        time.sleep(0.3)

    if win is None:
        if is_app_running(spec):
            return ActionResult(True, f"{spec.display} başladı (pəncərə hələ görünmür).",
                                launch_message)
        return ActionResult(False, f"{spec.display} açıla bilmədi.", launch_message)

    if focus:
        desktop.focus_window(win.hwnd)
    return ActionResult(True, f"{spec.display} açıldı.", win.title, {"hwnd": win.hwnd})


def focus_application(name: str) -> ActionResult:
    spec = resolve_app(name)
    label = spec.display if spec else name
    win = app_window(spec) if spec else desktop.find_window(title_contains=name)

    if win is None:
        # Same tray case as open_application: the process may be alive with its
        # window hidden, which is still recoverable.
        if spec is not None and is_app_running(spec):
            return surface_application(spec)
        return ActionResult(False, f"{label} açıq deyil.")

    if desktop.restore_window(win.hwnd):
        return ActionResult(True, f"{label} önə gətirildi.", win.title, {"hwnd": win.hwnd})
    return ActionResult(False, f"{label} önə gətirilə bilmədi.", win.title)


def close_application(name: str, *, force: bool = False) -> ActionResult:
    """Close an application and verify it is gone.

    "Closed" means the window is gone — that is what the user asked for. A
    process that is still winding down for a moment afterwards is normal
    (Notepad's window disappears ~0.4s before its process exits), so the
    process gets a grace period before anything is reported as a failure.
    """
    spec = resolve_app(name)
    label = spec.display if spec else name
    processes = spec.processes if spec else (f"{name}.exe",)

    win = app_window(spec) if spec else desktop.find_window(title_contains=name)
    if win is None and not any(desktop.is_process_running(p) for p in processes):
        # Saying "closed" for something that was never open is a false report,
        # even though the end state is what the user wanted.
        return ActionResult(True, f"{label} onsuz da açıq deyildi.")

    window_closed = win is None
    if win is not None:
        desktop.close_window(win.hwnd)
        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline:
            if not desktop.window_exists(win.hwnd):
                window_closed = True
                break
            time.sleep(0.2)

    if window_closed:
        # Give the process a moment to follow its window out.
        grace = time.monotonic() + 3.0
        while time.monotonic() < grace:
            if not any(desktop.is_process_running(p) for p in processes):
                break
            time.sleep(0.25)
        # Multi-window apps may still have another window open; only report
        # success when none of the app's windows remain.
        remaining = app_window(spec) if spec else desktop.find_window(title_contains=name)
        if remaining is None:
            return ActionResult(True, f"{label} bağlandı.")

    still_running = [p for p in processes if desktop.is_process_running(p)]
    if not still_running:
        return ActionResult(True, f"{label} bağlandı.")

    if not force:
        return ActionResult(False, f"{label} bağlanmadı — hələ işləyir.",
                            "force=True ilə məcburi bağlana bilər.")

    killed = 0
    for process in still_running:
        for proc in desktop.find_processes(process):
            try:
                proc.kill()
                killed += 1
            except Exception:
                continue
    time.sleep(0.6)
    if not any(desktop.is_process_running(p) for p in processes):
        return ActionResult(True, f"{label} məcburi bağlandı ({killed} proses).")
    return ActionResult(False, f"{label} bağlana bilmədi.")


def list_running_applications(limit: int = 25) -> list[WindowInfo]:
    """Visible top-level windows — what the user can actually see and switch to."""
    seen: set[str] = set()
    out: list[WindowInfo] = []
    for win in desktop.list_windows():
        if not win.title or win.width < 200 or win.height < 120:
            continue
        key = win.process.casefold() or win.title.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(win)
        if len(out) >= limit:
            break
    return out


def get_active_window() -> WindowInfo | None:
    return desktop.get_active_window()


def wait_for_window(*, title_contains: str = "", process: str = "",
                    timeout: float = 12.0) -> WindowInfo | None:
    return desktop.wait_for_window(title_contains=title_contains,
                                   process=process, timeout=timeout)


# ── Input passthroughs ───────────────────────────────────────────────────────

click = input.click
double_click = input.double_click
right_click = input.right_click
type_text = input.type_text
press_key = input.press_key
hotkey = input.hotkey
scroll = input.scroll
drag = input.drag
clear_field = input.clear_field


# ── Screen passthroughs ──────────────────────────────────────────────────────

screenshot = screen.capture
locate_text = screen.find_text
wait_for_text = screen.wait_for_text
read_screen_text = screen.read_text
