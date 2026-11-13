"""UI Automation access to application controls.

This is the preferred way to drive an application: it reads the real control
tree, so a button is found by its name rather than by pixel matching, and it
keeps working when the window moves, resizes, or is themed differently.

WhatsApp, Discord and Steam are all Chromium/Electron shells, which expose a
usable UIA tree. OCR (computer.screen) is the fallback for the cases where the
tree is opaque — Steam's game view being the usual one.

Every entry point degrades to None/False rather than raising, because the
caller's job is to fall back to another strategy, not to crash the agent.
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager

_import_lock = threading.Lock()
_auto = None
_import_failed = False


def _uia():
    """Import uiautomation lazily — it costs ~0.5s and starts COM."""
    global _auto, _import_failed
    if _auto is not None or _import_failed:
        return _auto
    with _import_lock:
        if _auto is None and not _import_failed:
            try:
                import uiautomation

                uiautomation.SetGlobalSearchTimeout(2.0)
                _auto = uiautomation
            except Exception as exc:
                print(f"[uia] unavailable: {exc}")
                _import_failed = True
    return _auto


def available() -> bool:
    return _uia() is not None


@contextmanager
def com_thread():
    """COM must be initialised on each thread that touches UIA."""
    auto = _uia()
    if auto is None:
        yield False
        return
    try:
        with auto.UIAutomationInitializerInThread(debug=False):
            yield True
    except Exception as exc:
        print(f"[uia] COM init failed: {exc}")
        yield False


def window_from_hwnd(hwnd: int):
    auto = _uia()
    if auto is None or not hwnd:
        return None
    try:
        return auto.ControlFromHandle(hwnd)
    except Exception:
        return None


def _matches(control, name: str, contains: bool) -> bool:
    if not name:
        return True
    try:
        control_name = (control.Name or "")
    except Exception:
        return False
    if contains:
        return name.casefold() in control_name.casefold()
    return control_name.casefold() == name.casefold()


def find_descendant(
    root,
    *,
    name: str = "",
    control_type: str = "",
    contains: bool = True,
    max_depth: int = 24,
    limit: int = 4000,
):
    """Breadth-first search of the control tree.

    Breadth-first rather than the library's depth-first walk: the controls that
    matter (a message box, a send button) sit near the top of the tree, and a
    depth-first walk through a chat transcript with thousands of nodes can take
    tens of seconds before reaching them.
    """
    if root is None:
        return None
    wanted_type = (control_type or "").casefold()
    queue = [(root, 0)]
    visited = 0

    while queue and visited < limit:
        control, depth = queue.pop(0)
        visited += 1
        if depth > max_depth:
            continue
        try:
            if control is not root:
                type_name = (control.ControlTypeName or "").casefold()
                type_ok = not wanted_type or wanted_type in type_name
                if type_ok and _matches(control, name, contains):
                    return control
            children = control.GetChildren()
        except Exception:
            continue
        for child in children:
            queue.append((child, depth + 1))
    return None


def wait_for_descendant(root, *, timeout: float = 6.0, poll: float = 0.3, **kwargs):
    deadline = time.monotonic() + max(0.1, timeout)
    while time.monotonic() < deadline:
        found = find_descendant(root, **kwargs)
        if found is not None:
            return found
        time.sleep(poll)
    return None


def click(control) -> bool:
    """Click a control, preferring the Invoke pattern over a synthetic click.

    Invoke works even when the control is scrolled out of view or partially
    covered; a coordinate click on an obscured control hits whatever is on top.
    """
    if control is None:
        return False
    try:
        pattern = control.GetInvokePattern()
        if pattern is not None:
            pattern.Invoke()
            return True
    except Exception:
        pass
    try:
        control.Click(simulateMove=False, waitTime=0.05)
        return True
    except Exception as exc:
        print(f"[uia] click failed: {exc}")
        return False


def focus(control) -> bool:
    if control is None:
        return False
    try:
        control.SetFocus()
        return True
    except Exception:
        return False


def set_text(control, text: str) -> bool:
    """Replace a control's text using the Value pattern.

    Preferred over typing because it is atomic and layout-independent, but many
    chat inputs are rich-text and refuse it — callers should verify and fall
    back to computer.input.type_text.
    """
    if control is None:
        return False
    try:
        pattern = control.GetValuePattern()
        if pattern is not None and not pattern.IsReadOnly:
            pattern.SetValue(text)
            return True
    except Exception:
        pass
    return False


def get_text(control) -> str:
    if control is None:
        return ""
    for getter in ("GetValuePattern", "GetTextPattern"):
        try:
            pattern = getattr(control, getter)()
            if pattern is None:
                continue
            if getter == "GetValuePattern":
                return str(pattern.Value or "")
            return str(pattern.DocumentRange.GetText(-1) or "")
        except Exception:
            continue
    try:
        return str(control.Name or "")
    except Exception:
        return ""


def collect_texts(root, *, max_depth: int = 24, limit: int = 3000,
                  min_length: int = 1) -> list[str]:
    """Every non-empty control name in the tree, in visual order.

    Used to read message lists: chat rows expose their content as the Name of
    a Text or ListItem control.
    """
    if root is None:
        return []
    out: list[str] = []
    queue = [(root, 0)]
    visited = 0
    while queue and visited < limit:
        control, depth = queue.pop(0)
        visited += 1
        if depth > max_depth:
            continue
        try:
            name = (control.Name or "").strip()
            if len(name) >= min_length:
                out.append(name)
            children = control.GetChildren()
        except Exception:
            continue
        for child in children:
            queue.append((child, depth + 1))
    return out


def control_center(control) -> tuple[int, int] | None:
    """Screen-space centre of a control, for when a real mouse click is needed."""
    if control is None:
        return None
    try:
        rect = control.BoundingRectangle
        if rect.width() <= 0 or rect.height() <= 0:
            return None
        return (int(rect.xcenter()), int(rect.ycenter()))
    except Exception:
        return None
