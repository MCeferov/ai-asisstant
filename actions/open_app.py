"""
Uygulama açma — Windows için os.startfile / start komutu ile çalışır.
"""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import time
import webbrowser
from pathlib import Path

from actions.app_resolver import resolve_launch_target


APP_ALIASES = {
    "edge":              "msedge",
    "microsoft edge":    "msedge",
    "chrome":            "chrome",
    "google chrome":     "chrome",
    "firefox":           "firefox",
    "terminal":          "cmd",
    "cmd":               "cmd",
    "powershell":        "powershell",
    "explorer":          "explorer",
    "dosya gezgini":     "explorer",
    "file explorer":     "explorer",
    "spotify":           "Spotify",
    "vscode":            "code",
    "vs code":           "code",
    "code":              "code",
    "discord":           "Discord",
    "slack":             "Slack",
    "whatsapp":          "__whatsapp__",
    "whatsapp desktop":  "__whatsapp__",
    "whats app":         "__whatsapp__",
    "vatsap":            "__whatsapp__",
    "vatsp":             "__whatsapp__",
    "telegram":          "Telegram",
    "zoom":              "Zoom",
    "notepad":           "notepad",
    "notlar":            "notepad",
    "not defteri":       "notepad",
    "word":              "winword",
    "excel":             "excel",
    "powerpoint":        "powerpnt",
    "calculator":        "calc",
    "hesap makinesi":    "calc",
    "task manager":      "taskmgr",
    "görev yöneticisi":  "taskmgr",
    "settings":          "ms-settings:",
    "ayarlar":           "ms-settings:",
    "paint":             "mspaint",
    "wordpad":           "wordpad",
    "snipping tool":     "SnippingTool",
    "ekran alıntısı":    "SnippingTool",
    "photos":            "ms-photos:",
    "fotoğraflar":       "ms-photos:",
    "maps":              "bingmaps:",
    "haritalar":         "bingmaps:",
    "mail":              "outlookmail:",
    "calendar":          "outlookcal:",
    "takvim":            "outlookcal:",
    "store":             "ms-windows-store:",
    "mağaza":            "ms-windows-store:",
    "music":             "mswindowsmusic:",
    "müzik":             "mswindowsmusic:",
    "notion":            "Notion",
    "steam":             "steam",
}

URI_SCHEMES = {
    "ms-settings:", "ms-photos:", "bingmaps:", "outlookmail:",
    "outlookcal:", "ms-windows-store:", "mswindowsmusic:",
}

# Kapatma — exe adlari (taskkill icin)
APP_PROCESS_NAMES: dict[str, list[str]] = {
    "whatsapp": ["WhatsApp.exe"],
    "chrome": ["chrome.exe"],
    "msedge": ["msedge.exe"],
    "firefox": ["firefox.exe"],
    "spotify": ["Spotify.exe"],
    "discord": ["Discord.exe"],
    "slack": ["slack.exe"],
    "telegram": ["Telegram.exe"],
    "zoom": ["Zoom.exe"],
    "code": ["Code.exe"],
    "notepad": ["notepad.exe"],
    "calc": ["CalculatorApp.exe", "calc.exe"],
    "terminal": ["WindowsTerminal.exe", "cmd.exe", "powershell.exe"],
    "cmd": ["cmd.exe"],
    "powershell": ["powershell.exe", "WindowsTerminal.exe"],
}

_WHATSAPP_MARKERS = frozenset(
    {
        "__whatsapp__",
        "whatsapp",
        "whatsapp desktop",
        "whats app",
        "vatsap",
        "vatsp",
    }
)


def _is_whatsapp_request(normalized: str, resolved: str) -> bool:
    return normalized in _WHATSAPP_MARKERS or resolved in _WHATSAPP_MARKERS


def _find_whatsapp_exe() -> str | None:
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    candidates = [
        local / "WhatsApp" / "WhatsApp.exe",
        local / "Programs" / "WhatsApp" / "WhatsApp.exe",
    ]
    windows_apps = local / "Microsoft" / "WindowsApps"
    if windows_apps.is_dir():
        try:
            for match in windows_apps.glob("*WhatsApp*WhatsApp.exe"):
                candidates.append(match)
        except OSError:
            pass
    for path in candidates:
        if path.is_file():
            return str(path)
    return None


def _find_whatsapp_store_app_id() -> str | None:
    try:
        result = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "(Get-StartApps | Where-Object { $_.Name -eq 'WhatsApp' } | "
                "Select-Object -First 1 -ExpandProperty AppID)",
            ],
            capture_output=True,
            text=True,
            timeout=8,
            encoding="utf-8",
            errors="replace",
        )
        app_id = (result.stdout or "").strip()
        if result.returncode == 0 and app_id:
            return app_id
    except Exception:
        pass
    return None


def _open_whatsapp() -> str:
    # 1) Kayitli whatsapp:// protokolu (Microsoft Store / klasik kurulum)
    for target in ("whatsapp:", "whatsapp://"):
        try:
            os.startfile(target)
            return "WhatsApp açıldı."
        except OSError:
            continue

    # 2) Store uygulamasi AppID ile
    app_id = _find_whatsapp_store_app_id()
    if app_id:
        try:
            subprocess.Popen(
                ["explorer.exe", f"shell:AppsFolder\\{app_id}"],
                shell=False,
            )
            return "WhatsApp açıldı."
        except OSError:
            pass

    # 3) Bilinen exe konumlari
    exe_path = _find_whatsapp_exe()
    if exe_path:
        try:
            subprocess.Popen([exe_path], shell=False)
            return "WhatsApp açıldı."
        except OSError as exc:
            return f"WhatsApp açılamadı: {exc}"

    # 4) Son care: web
    try:
        webbrowser.open("https://web.whatsapp.com")
        return "WhatsApp Desktop bulunamadı; WhatsApp Web tarayıcıda açıldı."
    except Exception as exc:
        return f"WhatsApp açılamadı: {exc}"


def _launch_resolved_target(resolved: str, *, label: str) -> str:
    """Windows uyarisi gostermeden guvenli acilis."""
    launch = resolve_launch_target(resolved)
    kind = launch.get("kind")
    target = str(launch.get("target") or "")
    display = str(launch.get("label") or label or resolved)

    if kind == "protocol" and target:
        try:
            os.startfile(target)
            return f"{display} açıldı."
        except OSError as exc:
            return f"'{display}' açılamadı: {exc}"

    if kind == "exe" and target:
        try:
            subprocess.Popen([target], shell=False)
            return f"{display} açıldı."
        except OSError as exc:
            return f"'{display}' açılamadı: {exc}"

    if kind == "shell_app" and target:
        try:
            subprocess.Popen(
                ["explorer.exe", f"shell:AppsFolder\\{target}"],
                shell=False,
            )
            return f"{display} açıldı."
        except OSError as exc:
            return f"'{display}' açılamadı: {exc}"

    exe_path = shutil.which(resolved)
    if exe_path:
        try:
            subprocess.Popen([exe_path], shell=False)
            return f"{display} açıldı."
        except OSError as exc:
            return f"'{display}' açılamadı: {exc}"

    # Bilinen .exe dosyasi varsa dogrudan calistir (start komutu kullanma)
    if resolved.lower().endswith(".exe"):
        path = Path(resolved)
        if path.is_file():
            try:
                subprocess.Popen([str(path)], shell=False)
                return f"{display} açıldı."
            except OSError as exc:
                return f"'{display}' açılamadı: {exc}"

    return (
        f"'{display}' bulunamadı. Uygulama yüklü mü kontrol edin veya "
        f"config/api_keys.json içine tam yol ekleyin."
    )


def open_app(app_name: str) -> str:
    if not app_name:
        return "Uygulama adı belirtilmedi."

    normalized = app_name.lower().strip()
    resolved = APP_ALIASES.get(normalized, app_name)

    if _is_whatsapp_request(normalized, resolved):
        return _open_whatsapp()

    # URI scheme (ms-settings: vb.)
    if any(resolved.startswith(scheme) for scheme in URI_SCHEMES):
        try:
            os.startfile(resolved)
            return f"{app_name} açıldı."
        except Exception as e:
            return f"'{app_name}' açılamadı: {e}"

    return _launch_resolved_target(resolved, label=app_name)


def _find_window_hwnd_for_close(title_part: str) -> int:
    matches: list[tuple[int, str, int]] = []
    needle = (title_part or "").casefold()

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def enum_proc(hwnd, _):
        user32 = ctypes.windll.user32
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if title and needle in title.casefold():
            exact = 0 if title.casefold() == needle else 1
            matches.append((int(hwnd), title, exact))
        return True

    ctypes.windll.user32.EnumWindows(enum_proc, 0)
    if not matches:
        return 0
    matches.sort(key=lambda item: (item[2], len(item[1])))
    return matches[0][0]


def _close_window_gracefully(title_part: str) -> bool:
    hwnd = _find_window_hwnd_for_close(title_part)
    if not hwnd:
        return False
    ctypes.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
    return True


def _resolve_process_names(app_name: str) -> list[str]:
    normalized = (app_name or "").strip().lower()
    resolved = APP_ALIASES.get(normalized, app_name).strip()
    if _is_whatsapp_request(normalized, resolved):
        return list(APP_PROCESS_NAMES["whatsapp"])
    key = resolved.lower()
    if key in APP_PROCESS_NAMES:
        return list(APP_PROCESS_NAMES[key])
    if resolved.lower().endswith(".exe"):
        return [resolved]
    return [f"{resolved}.exe", resolved]


def close_app(app_name: str, force: bool = False) -> str:
    if not app_name or not app_name.strip():
        return "Kapatilacak uygulama adi belirtilmedi."

    normalized = app_name.lower().strip()
    resolved = APP_ALIASES.get(normalized, app_name)
    title_hint = "WhatsApp" if _is_whatsapp_request(normalized, resolved) else app_name

    closed_window = _close_window_gracefully(title_hint)
    if closed_window and not force:
        time.sleep(0.8)
        if not _find_window_hwnd_for_close(title_hint):
            return f"{app_name} kapatildi."

    killed: list[str] = []
    for exe in _resolve_process_names(app_name):
        try:
            result = subprocess.run(
                ["taskkill", "/IM", exe, "/F"],
                capture_output=True,
                text=True,
                timeout=12,
                encoding="utf-8",
                errors="replace",
            )
            if result.returncode == 0:
                killed.append(exe)
        except Exception:
            continue

    if killed:
        return f"{app_name} kapatildi ({', '.join(killed)})."

    if closed_window:
        return f"{app_name} icin kapatma istegi gonderildi."

    return f"{app_name} calisiyor gorunmuyor veya kapatilamadi."
