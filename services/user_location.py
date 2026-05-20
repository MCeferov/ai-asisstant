"""
Kullanicinin gercek konumunu tespit eder (config > onbellek > IP geo).
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import requests

from app_config import get_app_config_value

BASE_DIR = Path(__file__).resolve().parent.parent
CACHE_PATH = BASE_DIR / "memory" / "location_cache.json"
CACHE_TTL_SEC = 6 * 3600


def _load_cache() -> dict | None:
    try:
        raw = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
        if time.time() - float(raw.get("cached_at", 0)) > CACHE_TTL_SEC:
            return None
        return raw
    except Exception:
        return None


def _save_cache(payload: dict) -> None:
    payload = dict(payload)
    payload["cached_at"] = time.time()
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    CACHE_PATH.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def _fetch_ip_location() -> dict | None:
    endpoints = (
        "http://ip-api.com/json/?fields=status,country,countryCode,regionName,city,lat,lon,timezone,query",
        "https://ipapi.co/json/",
    )
    for url in endpoints:
        try:
            response = requests.get(
                url,
                timeout=8,
                headers={"User-Agent": "JARVIS-Windows/1.0"},
            )
            response.raise_for_status()
            data = response.json()
        except Exception:
            continue

        if "ip-api.com" in url:
            if data.get("status") != "success":
                continue
            city = str(data.get("city") or "").strip()
            if not city:
                continue
            return {
                "city": city,
                "region": str(data.get("regionName") or "").strip(),
                "country": str(data.get("country") or "").strip(),
                "country_code": str(data.get("countryCode") or "").strip(),
                "timezone": str(data.get("timezone") or "").strip(),
                "lat": data.get("lat"),
                "lon": data.get("lon"),
                "source": "ip-api",
            }

        city = str(data.get("city") or "").strip()
        if not city:
            continue
        return {
            "city": city,
            "region": str(data.get("region") or "").strip(),
            "country": str(data.get("country_name") or "").strip(),
            "country_code": str(data.get("country_code") or "").strip(),
            "timezone": str(data.get("timezone") or "").strip(),
            "lat": data.get("latitude"),
            "lon": data.get("longitude"),
            "source": "ipapi.co",
        }
    return None


def get_user_location(*, refresh: bool = False) -> dict:
    """Sehir/ulke bilgisi. Bos sehir donmezse en azindan timezone kullanilir."""
    manual_city = str(get_app_config_value("user_location_city", "") or "").strip()
    manual_country = str(get_app_config_value("user_location_country", "") or "").strip()
    if manual_city:
        return {
            "city": manual_city,
            "region": "",
            "country": manual_country,
            "country_code": "",
            "timezone": "",
            "source": "config",
        }

    if not refresh:
        cached = _load_cache()
        if cached and cached.get("city"):
            return cached

    detected = _fetch_ip_location()
    if detected and detected.get("city"):
        _save_cache(detected)
        return detected

    cached = None
    try:
        cached = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    except Exception:
        pass
    if isinstance(cached, dict) and cached.get("city"):
        cached["source"] = str(cached.get("source", "cache-stale"))
        return cached

    return {
        "city": "",
        "region": "",
        "country": "",
        "country_code": "",
        "timezone": "",
        "source": "unknown",
    }


def get_user_city(default: str = "") -> str:
    loc = get_user_location()
    city = str(loc.get("city") or "").strip()
    return city or (default or "").strip()


def resolve_weather_location(explicit: str | None = None) -> str:
    """Hava durumu icin sehir: once kullanici argumani, sonra tespit, sonra bos."""
    if explicit and str(explicit).strip():
        return str(explicit).strip()
    city = get_user_city()
    return city


def format_location_context() -> str:
    loc = get_user_location()
    city = str(loc.get("city") or "").strip()
    if not city:
        return ""
    region = str(loc.get("region") or "").strip()
    country = str(loc.get("country") or "").strip()
    parts = [city]
    if region and region.casefold() != city.casefold():
        parts.append(region)
    if country:
        parts.append(country)
    label = ", ".join(parts)
    source = str(loc.get("source") or "")
    hint = f" (kaynak: {source})" if source and source != "config" else ""
    return f"[KULLANICI KONUMU]\nKullanici su anda yaklasik olarak: {label}.{hint}\nHava durumu veya 'burada/burada hava' sorularinda bu konumu kullan; Istanbul varsayma.\n\n"
