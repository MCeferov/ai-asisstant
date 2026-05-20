"""
Basit hava durumu ozeti — uzaktaki bir servis uzerinden calisir.

Konum onceligi:
1. location parametresi
2. JARVIS_WEATHER_LOCATION env
3. config user_location_city
4. IP ile otomatik tespit
"""

from __future__ import annotations

import os

import requests

from services.user_location import resolve_weather_location


def get_weather_summary(location: str | None = None) -> str:
    target = (
        resolve_weather_location(location)
        or os.environ.get("JARVIS_WEATHER_LOCATION", "").strip()
    )
    if not target:
        return "Konum tespit edilemedi. config/api_keys.json icine user_location_city ekleyin."
    try:
        response = requests.get(
            f"https://wttr.in/{target}",
            params={"format": "j1"},
            timeout=10,
            headers={"User-Agent": "JARVIS macOS"},
        )
        response.raise_for_status()
        payload = response.json()
        current = (payload.get("current_condition") or [{}])[0]
        temp_c = current.get("temp_C")
        feels_like = current.get("FeelsLikeC")
        weather_desc = ((current.get("weatherDesc") or [{}])[0]).get("value", "")
        humidity = current.get("humidity")

        parts = []
        if temp_c:
            parts.append(f"{temp_c} derece")
        if weather_desc:
            parts.append(weather_desc.lower())
        if feels_like and feels_like != temp_c:
            parts.append(f"hissedilen {feels_like} derece")
        if humidity:
            parts.append(f"humidity {humidity}%")

        if not parts:
            return "Hava durumu bilgisi şu anda alınamadı."

        return f"{target} için hava durumu: " + ", ".join(parts) + "."
    except Exception:
        return "Hava durumu bilgisi şu anda alınamadı."
