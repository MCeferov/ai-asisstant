"""Application configuration.

Config lives in config/api_keys.json, but secrets may also come from the
environment (or a .env file), which is the preferred way to supply them —
environment values are never written back to disk.

Reads are cached and invalidated by file mtime/size, because the runtime asks
for config values on hot paths (the reconnect watcher polls twice a second and
every notification checks its own toggle); re-parsing JSON there was pure waste.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
CONFIG_DIR = BASE_DIR / "config"
CONFIG_PATH = CONFIG_DIR / "api_keys.json"
ENV_PATH = BASE_DIR / ".env"

# Config keys that may be supplied by the environment instead of the JSON file.
# The first environment variable that is set wins.
ENV_OVERRIDES: dict[str, tuple[str, ...]] = {
    "gemini_api_key": ("MIRA_GEMINI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "youtube_api_key": ("MIRA_YOUTUBE_API_KEY", "YOUTUBE_API_KEY"),
}

# Keys whose values must never reach a log, the UI, or the model.
SECRET_KEYS = frozenset({"gemini_api_key", "youtube_api_key"})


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
    "camera_device_index": 0,
    # 640x480 streams at 30 FPS on typical webcams; 720p often drops to 1–10.
    "camera_capture_width": 640,
    "camera_capture_height": 480,
    # Hand control (services/hand_control.py). Pinch values are fractions of
    # palm size, so they do not depend on the distance to the camera.
    "hand_frame_margin": 0.18,
    "hand_pinch_on_ratio": 0.30,
    "hand_pinch_off_ratio": 0.45,
    "hand_filter_min_cutoff": 1.0,
    "hand_filter_beta": 0.007,
    "hand_mirror_cursor": False,
    # Live model; see main.DEFAULT_LIVE_MODEL for why this one.
    "live_model": "models/gemini-3.8-live",
    # Requires a paid Gemini plan (free-tier quota for it is zero).
    "live_google_search": False,
    "save_history": True,
    # Agent behaviour
    "confirm_sensitive_actions": True,
    "wake_phrases_enabled": True,
    "wake_clap_enabled": False,
}


_lock = threading.RLock()
_cache: dict | None = None
_cache_stamp: tuple[float, int] | None = None
_env_loaded = False


def _load_env_file() -> None:
    """Read .env into os.environ without adding a dependency.

    Existing environment variables win, so a real shell export always beats the
    file. Lines are KEY=VALUE; blanks and # comments are skipped.
    """
    global _env_loaded
    if _env_loaded:
        return
    _env_loaded = True
    try:
        raw = ENV_PATH.read_text(encoding="utf-8")
    except FileNotFoundError:
        return
    except OSError as exc:
        print(f"[config] .env okunamadi: {exc}")
        return
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _env_value(config_key: str) -> str:
    for env_name in ENV_OVERRIDES.get(config_key, ()):
        value = os.environ.get(env_name, "").strip()
        if value:
            return value
    return ""


def _file_stamp() -> tuple[float, int] | None:
    try:
        st = CONFIG_PATH.stat()
        return (st.st_mtime, st.st_size)
    except OSError:
        return None


def _read_config_file() -> dict:
    config = dict(DEFAULT_CONFIG)
    try:
        raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return config
    except (OSError, json.JSONDecodeError) as exc:
        # A corrupt config silently reverting to defaults used to look like data
        # loss to the user; say so instead of swallowing it.
        print(f"[config] {CONFIG_PATH.name} okunamadi ({exc}) — varsayilanlar kullaniliyor.")
        return config
    if isinstance(raw, dict):
        config.update(raw)
    return config


def _cached_config() -> dict:
    """Return the live config dict. Callers must not mutate it."""
    global _cache, _cache_stamp
    _load_env_file()
    with _lock:
        stamp = _file_stamp()
        if _cache is None or stamp != _cache_stamp:
            config = _read_config_file()
            for key in ENV_OVERRIDES:
                env_val = _env_value(key)
                if env_val:
                    config[key] = env_val
            _cache = config
            _cache_stamp = stamp
        return _cache


def invalidate_config_cache() -> None:
    global _cache, _cache_stamp
    with _lock:
        _cache = None
        _cache_stamp = None


def load_app_config() -> dict:
    """A mutable copy of the current config."""
    return dict(_cached_config())


def get_app_config_value(key: str, default=None):
    return _cached_config().get(key, default)


def save_app_config(updates: dict) -> dict:
    """Persist updates. None values are skipped so callers can pass sparse dicts.

    Secrets that came from the environment are not written to disk.
    """
    with _lock:
        config = dict(_read_config_file())
        for key, value in (updates or {}).items():
            if value is None:
                continue
            if key == "assistant_name" and value:
                from services.assistant_name_guard import (
                    sanitize_assistant_name,
                    validate_assistant_name,
                )

                clean = sanitize_assistant_name(str(value))
                ok, err = validate_assistant_name(clean)
                if not ok:
                    raise ValueError(err)
                config[key] = clean
                continue
            if key in ENV_OVERRIDES and _env_value(key) and value == _env_value(key):
                # Value is only mirroring the environment — keep it out of the file.
                continue
            config[key] = value

        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(config, indent=4, ensure_ascii=False), encoding="utf-8")
        tmp.replace(CONFIG_PATH)  # atomic — a crash mid-write cannot truncate the config
        invalidate_config_cache()
    return load_app_config()


def redact(value: str) -> str:
    """Render a secret safe for logs."""
    text = str(value or "")
    if len(text) <= 8:
        return "***" if text else ""
    return f"{text[:4]}…{text[-4:]}"


def get_gemini_api_key() -> str:
    return str(get_app_config_value("gemini_api_key", "") or "").strip()


def has_gemini_api_key() -> bool:
    return bool(get_gemini_api_key())


def try_set_assistant_name(name: str) -> tuple[bool, str]:
    """Validate and store the assistant name. Returns (ok, error_message)."""
    from services.assistant_name_guard import sanitize_assistant_name, validate_assistant_name

    clean = sanitize_assistant_name(name)
    ok, err = validate_assistant_name(clean)
    if not ok:
        return False, err
    save_app_config({"assistant_name": clean, "onboarding_complete": True})
    return True, ""


def get_assistant_name() -> str:
    return str(get_app_config_value("assistant_name", "") or "").strip()


def get_assistant_display_name() -> str:
    """Name shown in the UI."""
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
    """Name the assistant speaks aloud."""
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
    return get_app_config_value("onboarding_complete", False) in (False, "false", "0", 0, "")


def get_owner_profile() -> dict:
    """UI branding — config only, no static defaults."""
    cfg = _cached_config()
    show_bar = cfg.get("show_social_bar", True)
    return {
        "display_name": str(cfg.get("owner_display_name", "") or "").strip(),
        "subtitle": str(cfg.get("owner_subtitle", "") or "").strip(),
        "instagram_url": str(cfg.get("owner_instagram_url", "") or "").strip(),
        "youtube_url": str(cfg.get("owner_youtube_url", "") or "").strip(),
        "show_social_bar": show_bar not in (False, "false", "0", 0),
    }
