"""New features: media/volume control, reminders, conversation history.

No real keys are pressed (press_key is replaced) and all files live in a
temporary directory.
"""

import datetime as dt
import json
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import agent.tools as T  # noqa: E402
import computer as C  # noqa: E402
from agent.registry import ToolContext  # noqa: E402
from services.history import MAX_LINES, TRIM_SLACK, History  # noqa: E402
from services.reminders import ReminderService, due_time  # noqa: E402


# ── media ────────────────────────────────────────────────────────────────────

def _pressed(fn):
    keys = []
    real = C.press_key
    C.press_key = lambda key, presses=1: keys.append((key, presses)) or True
    try:
        result = fn()
    finally:
        C.press_key = real
    return result, keys


def media(**args):
    return T.registry.execute("media_control", args, ToolContext())


def test_media_keys():
    for action, key in (("play_pause", "media_play_pause"), ("next", "media_next"),
                        ("previous", "media_prev"), ("mute", "volume_mute")):
        result, keys = _pressed(lambda a=action: media(action=a))
        assert result.ok and keys == [(key, 1)], (action, keys)


def test_volume_steps_are_two_percent():
    result, keys = _pressed(lambda: media(action="volume_up", amount=10))
    assert result.ok and keys == [("volume_up", 5)], keys


def test_set_volume_goes_to_zero_then_up_to_the_level():
    result, keys = _pressed(lambda: media(action="set_volume", level=30))
    assert result.ok and keys == [("volume_down", 50), ("volume_up", 15)], keys
    result, keys = _pressed(lambda: media(action="set_volume", level=0))
    assert keys == [("volume_down", 50)], keys
    result, _ = _pressed(lambda: media(action="set_volume", level=140))
    assert not result.ok


def test_media_keys_exist():
    for key in ("media_play_pause", "media_next", "media_prev", "volume_up", "volume_down",
                "volume_mute"):
        assert key in C.input.VK_CODES, key


# ── reminders ────────────────────────────────────────────────────────────────

NOON = dt.datetime(2026, 11, 13, 12, 0).timestamp()


def test_due_time_relative_and_clock():
    assert due_time(in_minutes=10, now=NOON) == NOON + 600
    at = dt.datetime.fromtimestamp(due_time(at="18:30", now=NOON))
    assert (at.day, at.hour, at.minute) == (13, 18, 30)
    tomorrow = dt.datetime.fromtimestamp(due_time(at="08:00", now=NOON))
    assert (tomorrow.day, tomorrow.hour) == (14, 8), "a past time today means tomorrow"
    assert dt.datetime.fromtimestamp(due_time(at="19.15", now=NOON)).minute == 15


def test_due_time_rejects_nonsense():
    for bad in ({"at": "25:00"}, {"at": "sabah"}, {"in_minutes": -5}):
        try:
            due_time(now=NOON, **bad)
        except ValueError:
            continue
        raise AssertionError(f"accepted {bad}")


def test_reminders_persist_and_cancel():
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "r.json"
        svc = ReminderService(lambda r, late: None, path)
        svc.add("dərmanı iç", time.time() + 3600)
        svc.add("Elvinə zəng et", time.time() + 7200)
        again = ReminderService(lambda r, late: None, path)       # after a restart
        assert [r.text for r in again.pending()] == ["dərmanı iç", "Elvinə zəng et"]
        assert [r.text for r in again.cancel("zəng")] == ["Elvinə zəng et"]
        assert len(again.cancel("all")) == 1 and again.pending() == []


def test_scheduler_fires_due_reminders_and_marks_missed_ones_late():
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "r.json"
        path.write_text(json.dumps([{"id": "old", "text": "keçmiş", "due": time.time() - 600}]),
                        encoding="utf-8")
        fired = []
        done = threading.Event()

        def on_due(reminder, late):
            fired.append((reminder.text, late))
            if len(fired) == 2:
                done.set()

        svc = ReminderService(on_due, path)
        svc.start()
        svc.add("indi", time.time() + 0.3)
        assert done.wait(5), fired
        svc.stop()
        assert fired == [("keçmiş", True), ("indi", False)], fired
        assert ReminderService(lambda *a: None, path).pending() == [], "fired ones are removed"


def test_set_reminder_tool():
    with tempfile.TemporaryDirectory() as d:
        svc = ReminderService(lambda r, late: None, Path(d) / "r.json")
        ctx = ToolContext(reminders=svc)
        ok = T.registry.execute("set_reminder", {"text": "çay", "in_minutes": 5}, ctx)
        assert ok.ok and "çay" in ok.message, ok
        missing = T.registry.execute("set_reminder", {"text": "çay"}, ctx)
        assert not missing.ok
        listed = T.registry.execute("list_reminders", {}, ctx)
        assert "çay" in listed.message


# ── history ──────────────────────────────────────────────────────────────────

def test_history_round_trip_and_prompt_context():
    with tempfile.TemporaryDirectory() as d:
        h = History(Path(d) / "h.jsonl")
        h.append("user", "Sabah hava necədir?")
        h.append("assistant", "Buludlu, 14 dərəcə.")
        h.append("system", "ignored")
        entries = h.recent(10)
        assert [(e.role, e.text) for e in entries] == [
            ("user", "Sabah hava necədir?"), ("assistant", "Buludlu, 14 dərəcə.")]
        ctx = h.prompt_context()
        assert "İstifadəçi: Sabah hava necədir?" in ctx and "Sən: Buludlu" in ctx


def test_history_survives_a_torn_line_and_is_trimmed():
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "h.jsonl"
        h = History(path)
        h.append("user", "bir")
        with open(path, "a", encoding="utf-8") as f:
            f.write('{"role": "user", "te')                 # crash mid-write
        h.append("user", "iki")
        assert [e.text for e in h.recent(10)] == ["bir", "iki"]
        for i in range(MAX_LINES + TRIM_SLACK + 5):
            h.append("user", f"m{i}")
        assert len(path.read_text(encoding="utf-8").splitlines()) <= MAX_LINES + TRIM_SLACK


def test_history_can_be_disabled():
    with tempfile.TemporaryDirectory() as d:
        h = History(Path(d) / "h.jsonl", enabled=False)
        h.append("user", "gizli")
        assert h.recent() == []


# ── UI tool results ──────────────────────────────────────────────────────────

def test_camera_tool_reports_ui_failures():
    class UI:
        def __init__(self, outcome):
            self.outcome = outcome

        def call_on_ui_thread(self, fn):
            return fn()

        def open_camera(self):
            return self.outcome

    assert T._ui_call(ToolContext(ui=UI((True, "açılır"))), "open_camera").ok
    assert not T._ui_call(ToolContext(ui=UI((False, "opencv yoxdur"))), "open_camera").ok
    assert not T._ui_call(ToolContext(ui=UI("UI əməliyyatı vaxt aşımına uğradı.")), "open_camera").ok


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
