"""
Uygulama açma — Windows için os.startfile / start komutu ile çalışır.
"""

from __future__ import annotations

import os
import shutil
import subprocess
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


