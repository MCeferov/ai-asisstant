"""Conversation history across restarts (memory/history.jsonl).

Two uses: the window shows the last conversation when MIRA starts, and a
fresh Live session gets the last few exchanges as context, so "what did I just
ask you?" survives a restart. One JSON object per line; append-only writes are
cheap, and the file is trimmed to the newest MAX_LINES now and then.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("mira.history")

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "memory" / "history.jsonl"
MAX_LINES = 400
TRIM_SLACK = 200          # rewrite the file only once it is this far over the limit


@dataclass(frozen=True)
class Entry:
    role: str             # "user" | "assistant"
    text: str
    at: float


class History:
    def __init__(self, path: Path = DEFAULT_PATH, enabled: bool = True):
        self.path = path
        self.enabled = enabled
        self._lock = threading.Lock()

    def append(self, role: str, text: str) -> None:
        text = " ".join((text or "").split())
        if not self.enabled or not text or role not in ("user", "assistant"):
            return
        line = json.dumps({"role": role, "text": text, "at": round(time.time(), 1)},
                          ensure_ascii=False)
        with self._lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with open(self.path, "a+b") as f:
                    # After a torn write the file ends mid-line; start a fresh
                    # line so this entry is not glued onto the broken one.
                    f.seek(0, 2)
                    if f.tell():
                        f.seek(-1, 2)
                        if f.read(1) != b"\n":
                            f.write(b"\n")
                    f.write((line + "\n").encode("utf-8"))
                self._trim_if_needed()
            except OSError as exc:
                log.warning("history not saved: %s", exc)

    def recent(self, limit: int = 20) -> list[Entry]:
        with self._lock:
            lines = self._lines()
        entries = []
        for line in lines[-limit:]:
            try:
                item = json.loads(line)
                entries.append(Entry(item["role"], item["text"], float(item["at"])))
            except (ValueError, KeyError, TypeError):
                continue                       # a torn last line is skipped, not fatal
        return entries

    def prompt_context(self, limit: int = 12, max_chars: int = 1500) -> str:
        """The last exchanges as a block for the system instruction."""
        entries = self.recent(limit)
        if not entries:
            return ""
        lines = [f"{'İstifadəçi' if e.role == 'user' else 'Sən'}: {e.text}" for e in entries]
        body = "\n".join(lines)
        if len(body) > max_chars:
            body = "…" + body[-max_chars:]
        when = time.strftime("%d.%m %H:%M", time.localtime(entries[-1].at))
        return (f"[SON SÖHBƏT — əvvəlki sessiyadan ({when}); yalnız kontekst üçün, "
                f"istifadəçi soruşmadıqca təkrarlama]\n{body}\n")

    def clear(self) -> None:
        with self._lock:
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass

    def _lines(self) -> list[str]:
        try:
            return self.path.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return []
        except OSError as exc:
            log.warning("history unreadable: %s", exc)
            return []

    def _trim_if_needed(self) -> None:
        lines = self._lines()
        if len(lines) <= MAX_LINES + TRIM_SLACK:
            return
        tmp = self.path.with_suffix(".jsonl.tmp")
        tmp.write_text("\n".join(lines[-MAX_LINES:]) + "\n", encoding="utf-8")
        os.replace(tmp, self.path)
