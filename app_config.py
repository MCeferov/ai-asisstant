from __future__ import annotations

import json
import os
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
CONFIG_DIR = BASE_DIR / "config"
CONFIG_PATH = CONFIG_DIR / "api_keys.json"


DEFAULT_CONFIG = {
    "assistant_name": "",
    "onboarding_complete": False,
    "ui_startup_fullscreen": True,
    "gemini_api_key": "",
    "voice": "Aoede",
    "youtube_api_key": "",
    "youtube_channel_handle": "",
    "owner_display_name": "",
    "owner_subtitle": "Personal Assistant",
    "owner_instagram_url": "",
    "owner_youtube_url": "",
    "show_social_bar": True,
    "whatsapp_inbox_notify": True,
    "whatsapp_inbox_speak": True,
    "realtime_notifications": True,
    "realtime_notification_speak": True,
    "whatsapp_ui_read": True,
    "user_location_city": "",
    "user_location_country": "",
    "whatsapp_ui_only": True,
    "camera_on_startup": False,
    "camera_device_index": 0,
    "camera_capture_width": 1280,
    "camera_capture_height": 720,
    "camera_prewarm": True,
    "desktop_hud_click_through": True,
    "hand_control_smoothing": 0.38,
    "hand_cursor_sensitivity": 1.0,
    "hand_edge_margin": 0.03,
    "hand_lost_hold_ms": 500,
    "hand_pinch_on": 0.06,
    "hand_pinch_off": 0.085,
    "hand_mirror_cursor": False,
    "camera_pip_zoom": 1.0,
    "camera_pip_width": 440,
    "camera_pip_height": 330,
}


def load_app_config() -> dict:
    config = dict(DEFAULT_CONFIG)
    try:
        raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            config.update(raw)
    except Exception:
        pass
    return config


def try_set_assistant_name(name: str) -> tuple[bool, str]:
    """Adi dogrula ve kaydet. (ok, hata_mesaji)"""
    from services.assistant_name_guard import sanitize_assistant_name, validate_assistant_name

    clean = sanitize_assistant_name(name)
    ok, err = validate_assistant_name(clean)
    if not ok:
        return False, err
    save_app_config({
        "assistant_name": clean,
        "onboarding_complete": True,
    })
    return True, ""


def save_app_config(updates: dict) -> dict:
    config = load_app_config()
    for key, value in (updates or {}).items():
        if value is None:
            continue
        if key == "assistant_name" and value:
            from services.assistant_name_guard import sanitize_assistant_name, validate_assistant_name

            clean = sanitize_assistant_name(str(value))
            ok, err = validate_assistant_name(clean)
            if not ok:
                raise ValueError(err)
            config[key] = clean
            continue
        config[key] = value
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(
        json.dumps(config, indent=4, ensure_ascii=False),
        encoding="utf-8",
    )
    return config


def get_app_config_value(key: str, default=None):
    return load_app_config().get(key, default)


def has_gemini_api_key() -> bool:
    value = str(get_app_config_value("gemini_api_key", "") or "").strip()
    return bool(value)


def get_assistant_name() -> str:
    """Kullanicinin sectigi asistan adi (ham)."""
    return str(get_app_config_value("assistant_name", "") or "").strip()


def get_assistant_display_name() -> str:
    """UI baslik / etiket."""
    raw = get_assistant_name()
    if not raw:
        return "Asistan"
    key = raw.casefold().replace(".", "").replace(" ", "")
    if key in ("mira", "mıra"):
        return "M.I.R.A"
    if key == "jarvis":
        return "J.A.R.V.I.S"
    return raw.strip()


def get_assistant_speech_name() -> str:
    """Sesli karsilama: 'Merhaba, ben X'."""
    raw = get_assistant_name()
    if not raw:
        return "Asistan"
    key = raw.casefold().replace(".", "").replace(" ", "")
    if key in ("mira", "mıra"):
        return "Mira"
    if key == "jarvis":
        return "Jarvis"
    return raw.strip().title()


def needs_assistant_onboarding() -> bool:
    if not get_assistant_name():
        return True
    done = get_app_config_value("onboarding_complete", False)
    return done in (False, "false", "0", 0, "")


def get_owner_profile() -> dict:
    """UI branding — yalnizca config; statik varsayilan yok."""
    cfg = load_app_config()
    name = str(cfg.get("owner_display_name", "") or "").strip()
    subtitle = str(cfg.get("owner_subtitle", "") or "").strip()
    instagram = str(cfg.get("owner_instagram_url", "") or "").strip()
    youtube = str(cfg.get("owner_youtube_url", "") or "").strip()
    show_bar = cfg.get("show_social_bar", True)
    if show_bar in (False, "false", "0", 0):
        show_social = False
    else:
        show_social = bool(show_bar)
    return {
        "display_name": name,
        "subtitle": subtitle or "",
        "instagram_url": instagram,
        "youtube_url": youtube,
        "show_social_bar": show_social,
    }
