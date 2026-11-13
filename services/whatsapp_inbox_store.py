"""
Son gelen WhatsApp bildirimlerini bellekte tutar (get_whatsapp_inbox araci icin).
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass
from threading import Lock

_MAX_ENTRIES = 80
_store: deque = deque(maxlen=_MAX_ENTRIES)
_lock = Lock()


@dataclass
class InboxMessage:
    sender: str
    preview: str
    received_at: float
    full_text: str = ""


def record_inbox_message(
    sender: str,
    preview: str = "",
    *,
    full_text: str = "",
    received_at: float | None = None,
) -> None:
    sender_clean = " ".join(str(sender or "").split()).strip()
    if not sender_clean:
        return
    preview_clean = " ".join(str(preview or "").split()).strip()
    full_clean = " ".join(str(full_text or "").split()).strip()
    if full_clean and (not preview_clean or len(full_clean) > len(preview_clean)):
        preview_clean = full_clean
    entry = InboxMessage(
        sender=sender_clean,
        preview=preview_clean,
        received_at=received_at or time.time(),
        full_text=full_clean,
    )
    with _lock:
        # The same toast is read again on every inbox query and by the live
        # watcher; it is one message, identified by sender, text and its own
        # arrival time — not by when it happened to be read.
        if received_at is not None and any(
            m.sender.casefold() == entry.sender.casefold()
            and m.preview.casefold() == entry.preview.casefold()
            and abs(m.received_at - entry.received_at) < 2.0
            for m in _store
        ):
            return
        if _store:
            last = _store[-1]
            if (
                last.sender.casefold() == entry.sender.casefold()
                and last.preview.casefold() == entry.preview.casefold()
                and time.time() - last.received_at < 8.0
            ):
                if full_clean and not last.full_text:
                    last.full_text = full_clean
                    last.preview = full_clean
                return
        _store.append(entry)


def get_recent_inbox_messages(limit: int = 10, within_minutes: int = 180) -> list[InboxMessage]:
    limit = max(1, min(int(limit or 10), 30))
    within_minutes = max(1, min(int(within_minutes or 180), 24 * 60))
    cutoff = time.time() - within_minutes * 60
    with _lock:
        items = [m for m in list(_store) if m.received_at >= cutoff]
    return items[-limit:]


def format_inbox_report(limit: int = 10, within_minutes: int = 180) -> str:
    messages = get_recent_inbox_messages(limit=limit, within_minutes=within_minutes)
    if not messages:
        return (
            "Son WhatsApp bildirimlerinden mesaj bulunamadi. "
            "WhatsApp Desktop bildirimleri acik olmali ve Windows'ta "
            "bildirim erisimi verilmis olmali."
        )

    lines = [
        f"Son {len(messages)} WhatsApp mesaji (oncelik: Windows bildirimleri, tam metin):"
    ]
    for idx, msg in enumerate(reversed(messages), start=1):
        stamp = time.strftime("%H:%M", time.localtime(msg.received_at))
        body = (msg.full_text or msg.preview or "").strip()
        if body:
            lines.append(f"{idx}. [{stamp}] {msg.sender}: {body}")
        else:
            lines.append(f"{idx}. [{stamp}] {msg.sender} mesaj gonderdi.")
    return "\n".join(lines)
