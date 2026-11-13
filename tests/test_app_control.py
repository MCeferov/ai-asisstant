"""Application surfacing rules.

Regression guard for the reported bug: an app minimised to the notification
area reported "already running" and did nothing, because the code checked for
a *process* and then gave up when there was no visible window.
"""

import inspect
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import computer as C  # noqa: E402

C.ensure_ready()


def test_tray_apps_declare_a_way_to_be_shown():
    # Steam destroys its window when minimised to the tray — verified live:
    # zero top-level windows remain, visible or hidden. Without a protocol URL
    # there is nothing to restore.
    assert C.APPS["steam"].show_url, "Steam needs a show_url to escape the tray"


def test_steam_watches_its_real_window_process():
    # Steam's visible windows belong to steamwebhelper.exe.
    processes = {p.casefold() for p in C.APPS["steam"].processes}
    assert "steam.exe" in processes
    assert "steamwebhelper.exe" in processes


def test_running_without_window_does_not_short_circuit():
    """The 'already running' early return must not exist for the windowless case."""
    source = inspect.getsource(C.open_application)
    running_block = source.split("if is_app_running(spec):", 1)[1]
    # The windowless branch must delegate to surfacing, not report success.
    assert "surface_application(spec)" in running_block, (
        "a running app with no window must be surfaced, not reported as running"
    )


def test_surface_strategies_are_ordered_and_complete():
    source = inspect.getsource(C.surface_application)
    for marker in ("show_url", "find_hidden_main_window", "open_app"):
        assert marker in source, f"surfacing strategy missing: {marker}"
    # Order matters: protocol, then hidden window, then relaunch.
    assert (source.index("show_url")
            < source.index("find_hidden_main_window")
            < source.index("open_app("))


def test_surfacing_failure_is_reported_honestly():
    source = inspect.getsource(C.surface_application)
    assert "ActionResult(\n        False," in source or "False," in source
    assert "aça bilmədim" in source, "failure path must admit it failed"


def test_hidden_window_filter_rejects_helper_windows():
    source = inspect.getsource(C.desktop.find_hidden_main_window)
    # These all appeared as hidden windows of WhatsApp/Discord in the live scan
    # and must never be mistaken for the main window.
    for junk in ("notifyicon", "broadcasteventwindow", "gdi+ window", "msctfime"):
        assert junk in source, f"helper-window filter missing: {junk}"


def test_restore_window_unhides_before_focusing():
    source = inspect.getsource(C.desktop.restore_window)
    # focus_window alone cannot raise a hidden window; ShowWindow must run first.
    assert source.index("ShowWindow") < source.index("focus_window")


def test_focus_application_also_handles_tray():
    source = inspect.getsource(C.focus_application)
    assert "surface_application" in source, (
        "focus_application must handle the tray case too"
    )


def test_close_does_not_claim_to_close_what_was_not_open():
    source = inspect.getsource(C.close_application)
    assert "onsuz da açıq deyildi" in source


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  PASS  {name}")
            except AssertionError as exc:
                failures += 1
                print(f"  FAIL  {name}: {exc}")
    print(f"\n{'ALL PASSED' if not failures else f'{failures} FAILED'}")
    sys.exit(1 if failures else 0)
