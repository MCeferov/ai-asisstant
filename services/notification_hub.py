"""Windows notification centre watcher — WhatsApp and other apps.

Unpackaged desktop apps cannot subscribe to NotificationChanged, so this polls.
Each poll only lists notification ids; a notification's content is read
(several WinRT calls each) once, when its id first appears. Re-parsing every
toast on every poll used to re-add the same WhatsApp messages to the inbox
each second, stamped with the poll time instead of the arrival time.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections import deque
from typing import Callable

from app_config import get_app_config_value
from services.whatsapp_inbox_store import record_inbox_message

try:
    from winsdk.windows.ui.notifications import NotificationKinds
    from winsdk.windows.ui.notifications.management import (
        UserNotificationListener,
        UserNotificationListenerAccessStatus,
    )

    HAS_WIN_NOTIFICATIONS = True
except ImportError:
    HAS_WIN_NOTIFICATIONS = False

POLL_INTERVAL_SEC = 1.15
DEDUPE_TTL_SEC = 75.0

# Gürültülü / kendi bildirimlerimiz
_IGNORE_APP_FRAGMENTS = (
    "windows shell",
    "windows security",
    "focus assist",
    "copilot",
    "mira",
    "jarvis",
    "python",
    "cursor",
)


def _notifications_enabled() -> bool:
    raw = get_app_config_value("realtime_notifications", True)
    if raw in (False, "false", "0", 0, "off"):
        return False
    wa_only = get_app_config_value("whatsapp_inbox_notify", True)
    return bool(wa_only) or bool(raw)


def _parse_toast_texts(notification) -> list[str]:
    texts: list[str] = []
    try:
        visual = notification.notification.visual
        bindings = list(visual.bindings)
    except Exception:
        bindings = []
    for binding in bindings:
        try:
            for element in binding.get_text_elements():
                value = str(getattr(element, "text", "") or "").strip()
                if value and value not in texts:
                    texts.append(value)
        except Exception:
            continue
    return texts


def _app_display_name(notification) -> str:
    try:
        return str(notification.app_info.display_info.display_name or "").strip()
    except Exception:
        return ""


def _should_ignore_app(app_name: str) -> bool:
    low = (app_name or "").casefold()
    return any(part in low for part in _IGNORE_APP_FRAGMENTS)


def _created_at(notification) -> float | None:
    try:
        return notification.creation_time.timestamp()
    except (AttributeError, OSError, ValueError):
        return None


def _parse_whatsapp(notification) -> tuple[str, str] | None:
    app_name = _app_display_name(notification)
    if "whatsapp" not in app_name.casefold():
        return None
    texts = _parse_toast_texts(notification)
    if not texts:
        return None
    sender = texts[0]
    skip = {"whatsapp", "yeni mesaj", "new message", "message", "mesaj"}
    body_parts: list[str] = []
    for part in texts[1:]:
        if part.casefold() in skip:
            continue
        if part not in body_parts:
            body_parts.append(part)
    preview = "\n".join(body_parts).strip() or (texts[1] if len(texts) > 1 else "")
    return sender, preview


def _parse_generic(notification) -> tuple[str, str, str] | None:
    app_name = _app_display_name(notification)
    if not app_name or _should_ignore_app(app_name):
        return None
    if "whatsapp" in app_name.casefold():
        return None
    texts = _parse_toast_texts(notification)
    if not texts:
        return None
    title = texts[0]
    body = "\n".join(texts[1:]).strip() if len(texts) > 1 else ""
    return app_name, title, body


class NotificationHub:
    def __init__(
        self,
        on_whatsapp: Callable[[str, str], None] | None = None,
        on_generic: Callable[[str, str, str], None] | None = None,
        on_status: Callable[[str], None] | None = None,
    ):
        self._on_whatsapp = on_whatsapp
        self._on_generic = on_generic
        self._on_status = on_status
        self._running = False
        self._thread: threading.Thread | None = None
        self._recent_keys: deque[tuple[str, float]] = deque(maxlen=200)
        self._known_ids: set[int] = set()

    def start(self):
        if self._running or not HAS_WIN_NOTIFICATIONS or not _notifications_enabled():
            return
        self._running = True
        self._thread = threading.Thread(
            target=self._thread_main,
            name="NotificationHub",
            daemon=True,
        )
        self._thread.start()

    def stop(self):
        self._running = False

    def _emit_status(self, text: str):
        if self._on_status and text:
            try:
                self._on_status(text)
            except Exception:
                pass

    def _should_emit(self, key: str) -> bool:
        key_cf = key.casefold()
        now = time.monotonic()
        while self._recent_keys and now - self._recent_keys[0][1] > DEDUPE_TTL_SEC:
            self._recent_keys.popleft()
        for existing, _ts in self._recent_keys:
            if existing == key_cf:
                return False
        self._recent_keys.append((key_cf, now))
        return True

    def _handle_whatsapp(self, sender: str, preview: str, *, announce: bool,
                         received_at: float | None = None):
        record_inbox_message(sender, preview, full_text=preview, received_at=received_at)
        if not announce or not self._on_whatsapp:
            return
        key = f"wa:{sender}\n{preview}"
        if not self._should_emit(key):
            return
        try:
            self._on_whatsapp(sender, preview)
        except Exception:
            pass

    def _handle_generic(self, app: str, title: str, body: str, *, announce: bool):
        if not announce or not self._on_generic:
            return
        key = f"gen:{app}\n{title}\n{body}"
        if not self._should_emit(key):
            return
        try:
            self._on_generic(app, title, body)
        except Exception:
            pass

    async def _scan_once(self, listener, *, announce: bool = True) -> None:
        notes = await listener.get_notifications_async(NotificationKinds.TOAST)
        active_ids: set[int] = set()
        for note in notes or []:
            note_id = int(note.id)
            active_ids.add(note_id)
            if note_id in self._known_ids:
                continue
            self._known_ids.add(note_id)

            wa = _parse_whatsapp(note)
            if wa:
                self._handle_whatsapp(wa[0], wa[1], announce=announce,
                                      received_at=_created_at(note))
                continue
            gen = _parse_generic(note)
            if gen:
                self._handle_generic(gen[0], gen[1], gen[2], announce=announce)

        # Forget dismissed notifications so the set does not grow forever.
        self._known_ids &= active_ids

    async def _async_main(self):
        listener = UserNotificationListener.current
        access = await listener.request_access_async()
        if access != UserNotificationListenerAccessStatus.ALLOWED:
            self._emit_status(
                "Bildirim erisimi kapali. Ayarlar > Gizlilik > Bildirimler > "
                "Bildirim erisimi acin."
            )
            self._running = False
            return

        self._emit_status("Canli bildirim izleme acik (WhatsApp + diger uygulamalar).")
        # Ilk tarama: mevcut bildirimleri kaydet, chat'e dokme (Soulmate/Sami spam onleme)
        try:
            await self._scan_once(listener, announce=False)
        except Exception:
            pass
        while self._running:
            try:
                await self._scan_once(listener, announce=True)
            except Exception:
                pass
            await asyncio.sleep(POLL_INTERVAL_SEC)

    def _thread_main(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._async_main())
        except Exception as exc:
            self._emit_status(f"Bildirim izleyici durdu: {exc}")
        finally:
            try:
                loop.close()
            except Exception:
                pass


_hub: NotificationHub | None = None


def start_notification_hub(
    on_whatsapp: Callable[[str, str], None] | None = None,
    on_generic: Callable[[str, str, str], None] | None = None,
    on_status: Callable[[str], None] | None = None,
) -> NotificationHub | None:
    global _hub
    if not HAS_WIN_NOTIFICATIONS:
        if on_status:
            on_status("Canli bildirimler icin winsdk paketi gerekli.")
        return None
    if not _notifications_enabled():
        return None
    _hub = NotificationHub(
        on_whatsapp=on_whatsapp,
        on_generic=on_generic,
        on_status=on_status,
    )
    _hub.start()
    return _hub


def sync_inbox_from_notifications() -> None:
    """Tek seferlik bildirim taramasi (get_whatsapp_inbox araci icin)."""
    if not HAS_WIN_NOTIFICATIONS:
        return

    async def _fetch():
        listener = UserNotificationListener.current
        access = listener.get_access_status()
        if access != UserNotificationListenerAccessStatus.ALLOWED:
            access = await listener.request_access_async()
        if access != UserNotificationListenerAccessStatus.ALLOWED:
            return []
        return await listener.get_notifications_async(NotificationKinds.TOAST)

    loop = asyncio.new_event_loop()
    try:
        notes = loop.run_until_complete(_fetch())
    except Exception:
        return
    finally:
        try:
            loop.close()
        except Exception:
            pass

    for note in notes or []:
        parsed = _parse_whatsapp(note)
        if parsed:
            record_inbox_message(parsed[0], parsed[1], full_text=parsed[1],
                                 received_at=_created_at(note))
