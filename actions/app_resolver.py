"""
Windows uygulama yolu cozumleyici — Start menu, registry, bilinen kurulumlar.
"""

from __future__ import annotations

import os
import subprocess
import winreg
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def _get_start_apps() -> list[tuple[str, str]]:
    """(display_name, app_id) listesi."""
    try:
        result = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "Get-StartApps | ForEach-Object { $_.Name + '|' + $_.AppID }",
            ],
            capture_output=True,
            text=True,
            timeout=20,
            encoding="utf-8",
            errors="replace",
        )
        if result.returncode != 0:
            return []
        apps: list[tuple[str, str]] = []
        for line in (result.stdout or "").splitlines():
            if "|" not in line:
                continue
            name, app_id = line.split("|", 1)
            name = name.strip()
            app_id = app_id.strip()
            if name and app_id:
                apps.append((name, app_id))
        return apps
    except Exception:
        return []


def _registry_app_path(exe_name: str) -> str | None:
    if not exe_name.lower().endswith(".exe"):
        exe_name = f"{exe_name}.exe"
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(
                root,
                rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}",
            ) as key:
                path, _ = winreg.QueryValueEx(key, "")
                if path and Path(path).is_file():
                    return str(path)
        except OSError:
            continue
    return None


def _steam_exe_path() -> str | None:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            base, _ = winreg.QueryValueEx(key, "SteamPath")
            if base:
                candidate = Path(str(base)) / "steam.exe"
                if candidate.is_file():
                    return str(candidate)
    except OSError:
        pass
    for candidate in (
        Path(os.environ.get("ProgramFiles(x86)", "")) / "Steam" / "steam.exe",
        Path(os.environ.get("ProgramFiles", "")) / "Steam" / "steam.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Steam" / "steam.exe",
    ):
        if candidate.is_file():
            return str(candidate)
    return _registry_app_path("steam.exe")


KNOWN_EXE_PATHS: dict[str, list[str]] = {
    "steam": [],  # filled dynamically
    "discord": [
        r"%LOCALAPPDATA%\Discord\Update.exe",
        r"%LOCALAPPDATA%\Discord\app-*\Discord.exe",
    ],
    "spotify": [
        r"%APPDATA%\Spotify\Spotify.exe",
    ],
    "epic games": [
        r"%ProgramFiles(x86)%\Epic Games\Launcher\Portal\Binaries\Win64\EpicGamesLauncher.exe",
    ],
    "epic": [
        r"%ProgramFiles(x86)%\Epic Games\Launcher\Portal\Binaries\Win64\EpicGamesLauncher.exe",
    ],
}


PROTOCOLS: dict[str, str] = {
    "steam": "steam://open/main",
    "spotify": "spotify:",
    "discord": "discord:",
    "telegram": "tg:",
    "zoom": "zoommtg:",
}


def _expand_path(pattern: str) -> list[str]:
    if "*" in pattern:
        parent = Path(os.path.expandvars(pattern)).parent
        name = Path(os.path.expandvars(pattern)).name
        if not parent.exists():
            return []
        try:
            return [str(p) for p in parent.glob(name) if p.is_file()]
        except OSError:
            return []
    path = os.path.expandvars(pattern)
    return [path] if Path(path).is_file() else []


def _known_paths_for(key: str) -> list[str]:
    key_cf = key.casefold()
    if key_cf == "steam":
        steam = _steam_exe_path()
        return [steam] if steam else []
    paths: list[str] = []
    for pattern in KNOWN_EXE_PATHS.get(key_cf, []):
        paths.extend(_expand_path(pattern))
    return paths


def _match_start_app(query: str) -> tuple[str, str] | None:
    needle = (query or "").strip().casefold()
    if not needle:
        return None
    best: tuple[str, str, int] | None = None
    for name, app_id in _get_start_apps():
        name_cf = name.casefold()
        score = 0
        if name_cf == needle:
            score = 100
        elif name_cf.startswith(needle):
            score = 80
        elif needle in name_cf:
            score = 60
        else:
            continue
        if best is None or score > best[2]:
            best = (name, app_id, score)
    if best:
        return best[0], best[1]
    return None


def resolve_launch_target(app_name: str) -> dict:
    """
    Donus: kind in (exe, protocol, shell_app, none), path/target, label
    """
    normalized = (app_name or "").strip()
    key = normalized.casefold()

    for path in _known_paths_for(key):
        return {"kind": "exe", "target": path, "label": normalized}

    reg_exe = f"{normalized}.exe" if not normalized.lower().endswith(".exe") else normalized
    reg_path = _registry_app_path(reg_exe)
    if reg_path:
        return {"kind": "exe", "target": reg_path, "label": normalized}

    if key == "steam":
        steam = _steam_exe_path()
        if steam:
            return {"kind": "exe", "target": steam, "label": "Steam"}

    start_match = _match_start_app(normalized)
    if start_match:
        name, app_id = start_match
        return {
            "kind": "shell_app",
            "target": app_id,
            "label": name,
        }

    protocol = PROTOCOLS.get(key)
    if protocol:
        return {"kind": "protocol", "target": protocol, "label": normalized}

    return {"kind": "none", "target": "", "label": normalized}
