"""
WhatsApp gelen mesaj — once Windows bildirimleri (tam metin), sonra arka plan ekran.
"""

from __future__ import annotations

from app_config import get_app_config_value
from services.whatsapp_inbox_store import format_inbox_report, get_recent_inbox_messages
from services.notification_hub import sync_inbox_from_notifications


def get_whatsapp_inbox(limit: int = 10, within_minutes: int = 180) -> str:
    # 1) Bildirimler — en guvenilir, pencereyi oynatmaz
    sync_inbox_from_notifications()

    messages = get_recent_inbox_messages(limit=limit, within_minutes=within_minutes)
    ui_enabled = get_app_config_value("whatsapp_ui_read", True)
    ui_note = ""

    # 2) UI yalniz bildirim yoksa veya acik sohbet detayi gerekiyorsa (fokus yok)
    if ui_enabled and len(messages) < max(1, limit // 2):
        try:
            from actions.whatsapp_ui_reader import sync_whatsapp_from_ui

            ui_note = sync_whatsapp_from_ui(limit=max(limit, 12), force=False)
        except Exception as exc:
            ui_note = f"WhatsApp UI: {exc}"

    report = format_inbox_report(limit=limit, within_minutes=within_minutes)
    has_store = bool(get_recent_inbox_messages(limit=1, within_minutes=within_minutes))

    if has_store:
        if ui_note and "okunamadi" not in ui_note.lower():
            return f"{report}\n\n{ui_note}"
        return report

    if ui_note:
        return ui_note

    return (
        f"{report}\n\n"
        "Ipucu: Windows bildirim erisimi ve WhatsApp bildirimleri acik olsun. "
        "WhatsApp penceresi aciksa arka planda da okunur."
    )
