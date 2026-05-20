"""Geriye uyumluluk — notification_hub kullanin."""

from services.notification_hub import (
    start_notification_hub,
    sync_inbox_from_notifications,
)


def start_whatsapp_inbox_watcher(
    on_message,
    on_status=None,
):
    return start_notification_hub(
        on_whatsapp=on_message,
        on_status=on_status,
    )
