"""
WhatsApp Desktop — bildirimler oncelikli; UI okuma fokus calmaz (PrintWindow).
"""

from __future__ import annotations

import re
import time
from pathlib import Path

from actions.screen_vision import (
    HAS_MSS,
    _find_window_hwnd,
    analyze_image_with_prompt,
    capture_window_by_title,
)
from services.whatsapp_inbox_store import record_inbox_message


_VISION_INBOX_PROMPT = """\
Bu goruntu WhatsApp Desktop penceresidir.

Soldaki sohbet listesi — her satir:
CONTACT: <isim> | MESSAGE: <son mesaj, ekranda ne varsa TAM> | UNREAD: yes/no

Sagdaki acik sohbet — her mesaj balonu (eskiden yeniye), metni KISALTMA:
MSG: <gonderen> | TEXT: <balondaki tum cumleler, satir satir>

OZET: <kim yazdi, mesajlarin tam metniyle 2-3 cumle>

Uydurma yok. "..." ile kisaltma yok."""


def _parse_vision_lines(text: str) -> tuple[list[tuple[str, str, bool]], list[tuple[str, str]]]:
    contacts: list[tuple[str, str, bool]] = []
    messages: list[tuple[str, str]] = []
    for line in (text or "").splitlines():
        upper = line.upper()
        if "MSG:" in upper and "|" in line:
            who_m = re.search(r"MSG:\s*(.+?)(?:\||$)", line, re.I)
            text_m = re.search(r"TEXT:\s*(.+)$", line, re.I)
            who = who_m.group(1).strip() if who_m else "?"
            body = text_m.group(1).strip() if text_m else ""
            if body:
                messages.append((who, body))
            continue
        if "CONTACT:" not in upper:
            continue
        name_m = re.search(r"CONTACT:\s*(.+?)(?:\||$)", line, re.I)
        msg_m = re.search(r"MESSAGE:\s*(.+?)(?:\||$)", line, re.I)
        unread_m = re.search(r"UNREAD:\s*(yes|true|evet|1)", line, re.I)
        name = name_m.group(1).strip() if name_m else ""
        preview = msg_m.group(1).strip() if msg_m else ""
        unread = bool(unread_m)
        if name and name.lower() not in {"whatsapp", "chats", "sohbetler"}:
            contacts.append((name, preview, unread))
    return contacts, messages


def _whatsapp_window_open() -> bool:
    hwnd, _ = _find_window_hwnd("WhatsApp")
    return bool(hwnd)


def sync_whatsapp_from_ui(limit: int = 12, *, force: bool = False) -> str:
    """
    WhatsApp penceresi aciksa arka planda ekran goruntusu alir.
    Pencereyi one getirmez / kucultmez.
    """
    if not HAS_MSS:
        return ""

    if not _whatsapp_window_open():
        if force:
            return "WhatsApp penceresi acik degil. Lutfen WhatsApp'i acik birakin."
        return ""

    ok, image_path, window_title = capture_window_by_title("WhatsApp", focus=False)
    if not ok:
        return f"WhatsApp penceresi okunamadi: {image_path}"

    path = Path(image_path)
    try:
        raw = analyze_image_with_prompt(path, _VISION_INBOX_PROMPT)
    except Exception as exc:
        return f"WhatsApp ekran analizi basarisiz: {exc}"
    finally:
        try:
            if path.exists():
                path.unlink()
        except Exception:
            pass

    contacts, full_messages = _parse_vision_lines(raw)
    cap = max(1, int(limit or 12))

    for sender, preview, _unread in contacts[:cap]:
        if preview:
            record_inbox_message(sender, preview, full_text=preview)

    for sender, full_text in full_messages[-cap:]:
        record_inbox_message(sender, full_text[:80], full_text=full_text)

    summary_m = re.search(r"OZET:\s*(.+)$", raw, re.I | re.M)
    if summary_m:
        summary = summary_m.group(1).strip()
    elif full_messages:
        parts = [f"{who}: {txt}" for who, txt in full_messages[-6:]]
        summary = "Acik sohbet — " + "; ".join(parts)
    elif contacts:
        parts = []
        for sender, preview, unread in contacts[:8]:
            tag = " (yeni)" if unread else ""
            parts.append(f"{sender}{tag}: {preview}" if preview else f"{sender}{tag}")
        summary = "; ".join(parts)
    else:
        summary = ""

    if not summary:
        return ""
    if window_title:
        return f"[WhatsApp ekrani, arka plan]\n{summary}"
    return summary
