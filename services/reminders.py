"""Reminders and timers: "10 dəqiqədən sonra xatırlat", "saat 18:30-da de ki…".

One scheduler thread sleeps until the next due reminder (a Condition, not a
poll), so a hundred reminders cost one thread. Reminders are kept in
memory/reminders.json with atomic writes; ones that fell due while MIRA was
closed fire on the next start, marked as late.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import threading
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

log = logging.getLogger("mira.reminders")

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "memory" / "reminders.json"


@dataclass
class Reminder:
    id: str
    text: str
    due: float                     # unix time


def due_time(*, in_minutes: float | None = None, at: str = "", now: float | None = None) -> float:
    """Resolve "in N minutes" or a clock time "HH:MM" to a unix timestamp.

    A clock time already past today means tomorrow — "saat 8-də" said at
    22:00 is the next morning, not a reminder that fires instantly.
    """
    now = time.time() if now is None else now
    if in_minutes is not None:
        if in_minutes <= 0:
            raise ValueError("Müddət müsbət olmalıdır.")
        return now + in_minutes * 60
    text = (at or "").strip().replace(".", ":")
    try:
        hour, minute = (int(x) for x in text.split(":", 1)) if ":" in text else (int(text), 0)
    except ValueError:
        raise ValueError(f"Vaxt başa düşülmədi: '{at}' (məs. 18:30)") from None
    if not (0 <= hour < 24 and 0 <= minute < 60):
        raise ValueError(f"Vaxt düzgün deyil: '{at}'")
    base = dt.datetime.fromtimestamp(now)
    target = base.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target.timestamp() <= now:
        target += dt.timedelta(days=1)
    return target.timestamp()


def describe(due: float, now: float | None = None) -> str:
    now = time.time() if now is None else now
    when = dt.datetime.fromtimestamp(due)
    day = "bu gün" if when.date() == dt.datetime.fromtimestamp(now).date() else "sabah"
    minutes = max(0, round((due - now) / 60))
    left = f"{minutes} dəqiqə sonra" if minutes < 120 else f"{minutes // 60} saat sonra"
    return f"{day} {when:%H:%M} ({left})"


class ReminderService:
    def __init__(self, on_due: Callable[[Reminder, bool], None], path: Path = DEFAULT_PATH):
        self._on_due = on_due
        self._path = path
        self._cv = threading.Condition()
        self._items: list[Reminder] = self._load()
        self._stopped = False
        self._thread: threading.Thread | None = None

    # ── persistence ──────────────────────────────────────────────────────────
    def _load(self) -> list[Reminder]:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            return [Reminder(**item) for item in raw]
        except FileNotFoundError:
            return []
        except (OSError, ValueError, TypeError) as exc:
            log.warning("reminders file unreadable (%s) — starting empty", exc)
            return []

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps([asdict(r) for r in self._items], ensure_ascii=False, indent=1),
                       encoding="utf-8")
        os.replace(tmp, self._path)

    # ── API ──────────────────────────────────────────────────────────────────
    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, daemon=True, name="mira-reminders")
            self._thread.start()

    def stop(self) -> None:
        with self._cv:
            self._stopped = True
            self._cv.notify_all()

    def add(self, text: str, due: float) -> Reminder:
        text = " ".join((text or "").split())
        if not text:
            raise ValueError("Nəyi xatırladacağım bildirilmədi.")
        reminder = Reminder(uuid.uuid4().hex[:8], text, due)
        with self._cv:
            self._items.append(reminder)
            self._items.sort(key=lambda r: r.due)
            self._save()
            self._cv.notify_all()            # the next due time may have moved earlier
        return reminder

    def pending(self) -> list[Reminder]:
        with self._cv:
            return list(self._items)

    def cancel(self, query: str) -> list[Reminder]:
        """Cancel by id, by text fragment, or everything with query "all"."""
        q = (query or "").strip().casefold()
        with self._cv:
            if q in ("all", "hamısı", "hamisi"):
                gone, self._items = self._items, []
            else:
                gone = [r for r in self._items if r.id == q or (q and q in r.text.casefold())]
                self._items = [r for r in self._items if r not in gone]
            if gone:
                self._save()
                self._cv.notify_all()
        return gone

    # ── scheduler ────────────────────────────────────────────────────────────
    def _run(self) -> None:
        first = True
        while True:
            with self._cv:
                if self._stopped:
                    return
                now = time.time()
                due = [r for r in self._items if r.due <= now]
                if not due:
                    wait = (self._items[0].due - now) if self._items else None
                    self._cv.wait(timeout=None if wait is None else min(wait, 3600))
                    first = False
                    continue
                self._items = [r for r in self._items if r.due > now]
                self._save()
            for r in due:
                # On the first pass, anything already due fell due while MIRA was closed.
                late = first and now - r.due > 60
                try:
                    self._on_due(r, late)
                except Exception:
                    log.exception("reminder callback failed")
            first = False
