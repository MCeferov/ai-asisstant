"""
WhatsApp mesaj / arama — Windows Desktop (URI + UI otomasyon).
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
import time
import unicodedata
import urllib.parse
import webbrowser
from ctypes import wintypes
from pathlib import Path

from memory.memory_manager import load_memory, update_memory

_TURKISH_NAME_SUFFIXES = (
    "lerine", "larina", "lerden", "lardan", "lerle", "larla",
    "imden", "imdan", "inden", "indan", "undan", "unden",
    "ime", "ima", "ine", "ina", "e", "a", "i", "u", "ü",
    "ya", "ye", "da", "de", "ta", "te", "den", "dan", "ten", "tan",
)

try:
    import pyperclip
    HAS_PYPERCLIP = True
except ImportError:
    HAS_PYPERCLIP = False

try:
    import pyautogui
    HAS_PYAUTOGUI = True
except ImportError:
    HAS_PYAUTOGUI = False

CHAT_LOAD_WAIT = 2.2
SEARCH_WAIT = 1.35
BASE_DIR = Path(__file__).resolve().parent.parent
PHONEBOOK_FILE = BASE_DIR / "memory" / "phone_book.json"

_VOICE_CALL_URIS = ("whatsapp://call?phone={phone}", "whatsapp://voice?phone={phone}")
_VIDEO_CALL_URIS = (
    "whatsapp://video?phone={phone}",
    "whatsapp://videocall?phone={phone}",
    "whatsapp://video-call?phone={phone}",
)


# ── Rehber / normalizasyon ───────────────────────────────────────────────────

def _normalize_phone(phone_number: str) -> str:
    digits = re.sub(r"\D+", "", phone_number or "")
    if len(digits) == 11 and digits.startswith("0"):
        digits = "90" + digits[1:]
    elif len(digits) == 10:
        digits = "90" + digits
    if len(digits) < 8 or len(digits) > 15:
        raise ValueError(
            "Telefon numarası uluslararası formatta olmalı. "
            "Örn: +905551112233"
        )
    return digits


def _normalize_lookup(text: str) -> str:
    text = (text or "").strip().casefold()
    text = unicodedata.normalize("NFKD", text)
    cleaned = []
    for ch in text:
        if unicodedata.combining(ch):
            continue
        cat = unicodedata.category(ch)
        # Harfler (L), rakamlar (N), bosluk (Zs) kalir; sembol/emoji (S*, So) atilir
        if cat.startswith(("L", "N")) or ch in " -_'":
            cleaned.append(ch)
    text = "".join(cleaned)
    text = text.translate(str.maketrans({"ı": "i", "ğ": "g", "ü": "u", "ş": "s", "ö": "o", "ç": "c"}))
    return re.sub(r"\s+", " ", text).strip()


def _contact_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", _normalize_lookup(name)).strip("_") or "contact"


def _load_contacts() -> dict:
    memory = load_memory()
    contacts = memory.get("whatsapp_contacts", {})
    return contacts if isinstance(contacts, dict) else {}


def _phone_from_entry(entry: dict) -> str:
    if not isinstance(entry, dict):
        return ""
    for key in ("value", "phone", "phone_number", "mobile", "tel"):
        raw = entry.get(key)
        if raw is not None and str(raw).strip():
            return str(raw).strip()
    return ""


def _normalize_phone_book_entry(key: str, value) -> dict | None:
    display = str(key or "").strip()
    if not display:
        return None
    if isinstance(value, str) and value.strip():
        return {"display_name": display, "value": value.strip(), "aliases": [], "_key": _contact_key(display)}
    if not isinstance(value, dict):
        return None
    phone = _phone_from_entry(value)
    if not phone:
        return None
    aliases = value.get("aliases", [])
    if isinstance(aliases, str):
        aliases = [p.strip() for p in aliases.split(",") if p.strip()]
    elif not isinstance(aliases, list):
        aliases = []
    return {
        "display_name": str(value.get("display_name") or display).strip(),
        "value": phone,
        "aliases": [str(a).strip() for a in aliases if str(a).strip()],
        "_key": _contact_key(display),
    }


def _normalize_phone_book(raw) -> dict:
    normalized: dict[str, dict] = {}
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                name = str(item.get("name") or item.get("display_name") or "").strip()
                entry = _normalize_phone_book_entry(name, item)
                if entry:
                    normalized[entry["_key"]] = entry
        return normalized
    if isinstance(raw, dict):
        for key, value in raw.items():
            entry = _normalize_phone_book_entry(str(key), value)
            if entry:
                normalized[entry["_key"]] = entry
    return normalized


def _load_phone_book() -> dict:
    try:
        if PHONEBOOK_FILE.exists():
            return _normalize_phone_book(json.loads(PHONEBOOK_FILE.read_text(encoding="utf-8")))
    except Exception:
        pass
    return {}


def _contact_candidates() -> list[dict]:
    candidates = []
    for source_name, source in (("whatsapp", _load_contacts()), ("phone_book", _load_phone_book())):
        if not isinstance(source, dict):
            continue
        for key, entry in source.items():
            if isinstance(entry, dict):
                item = dict(entry)
                item.setdefault("display_name", key)
                item["_source"] = source_name
                item["_key"] = key
                candidates.append(item)
    return candidates


def _name_lookup_variants(name: str) -> list[str]:
    base = _normalize_lookup(name)
    if not base:
        return []
    variants = [base]
    for suffix in _TURKISH_NAME_SUFFIXES:
        if len(base) > len(suffix) + 2 and base.endswith(suffix):
            stripped = base[: -len(suffix)].strip()
            if len(stripped) >= 2:
                variants.append(stripped)
    parts = base.split()
    if len(parts) > 1:
        variants.append(parts[0])
    unique: list[str] = []
    for item in variants:
        if item and item not in unique:
            unique.append(item)
    return unique


def _match_score(needle: str, candidate: str) -> int:
    candidate_norm = _normalize_lookup(candidate)
    if not candidate_norm:
        return 0
    if candidate_norm == needle:
        return 300
    if candidate_norm.startswith(needle) or needle.startswith(candidate_norm):
        return 220
    if needle in candidate_norm:
        return 160
    needle_parts = [p for p in needle.split() if len(p) >= 2]
    if needle_parts and all(p in candidate_norm for p in needle_parts):
        return 140
    return 0


def _find_contact(recipient_name: str) -> dict | None:
    needles = _name_lookup_variants(recipient_name)
    if not needles:
        return None
    best_match, best_score = None, 0
    for entry in _contact_candidates():
        names = [entry.get("display_name", ""), entry.get("_key", "")]
        aliases = entry.get("aliases", [])
        if isinstance(aliases, list):
            names.extend(str(a) for a in aliases)
        for needle in needles:
            for name in names:
                score = _match_score(needle, name)
                if score > best_score:
                    best_score, best_match = score, entry
    return best_match if best_score >= 90 else None


def _whatsapp_ui_only() -> bool:
    try:
        from app_config import get_app_config_value
        val = get_app_config_value("whatsapp_ui_only", True)
        if val in (False, "false", "0", 0):
            return False
        return True
    except Exception:
        return True


def resolve_whatsapp_recipient(
    recipient_name: str = "",
    phone_number: str = "",
    *,
    ui_only: bool | None = None,
) -> tuple[str, str, str, str]:
    """
    (normalized_phone, display_name, contact_source, error)

    ui_only=True (varsayilan): phone_book/rehber KULLANILMAZ.
    Sadece kullanicinin verdigi phone_number veya WhatsApp icindeki isim aramasi.
    """
    if ui_only is None:
        ui_only = _whatsapp_ui_only()

    normalized_phone = ""
    if phone_number and phone_number.strip():
        try:
            normalized_phone = _normalize_phone(phone_number)
        except ValueError as exc:
            return "", "", "", str(exc)

    resolved_name = (recipient_name or "").strip()

    if ui_only:
        if not normalized_phone and not resolved_name:
            return "", "", "", "Kişi adı veya telefon numarası gerekli."
        source = "explicit_phone" if normalized_phone else "whatsapp_ui"
        return normalized_phone, resolved_name, source, ""

    # Eski davranis: kayitli rehberden numara coz (yalnizca ui_only kapaliysa)
    contact = _find_contact(resolved_name) if resolved_name else None
    contact_source = ""
    if contact and not normalized_phone:
        try:
            normalized_phone = _normalize_phone(_phone_from_entry(contact))
        except ValueError:
            normalized_phone = ""
        resolved_name = str(contact.get("display_name", resolved_name)).strip() or resolved_name
        contact_source = str(contact.get("_source", ""))

    if not normalized_phone and not resolved_name:
        return "", "", "", "Kişi adı veya telefon numarası gerekli."

    return normalized_phone, resolved_name, contact_source, ""


def save_whatsapp_contact(display_name: str, phone_number: str, aliases: str = "") -> str:
    if not display_name or not display_name.strip():
        return "Kişi adı boş olamaz."
    try:
        normalized_phone = _normalize_phone(phone_number)
    except ValueError as exc:
        return str(exc)
    alias_list = [p.strip() for p in aliases.split(",") if p.strip()] if aliases else []
    key = _contact_key(display_name)
    update_memory(
        {
            "whatsapp_contacts": {
                key: {
                    "value": f"+{normalized_phone}",
                    "display_name": display_name.strip(),
                    "aliases": alias_list,
                }
            }
        }
    )
    if alias_list:
        return f"{display_name.strip()} kaydedildi. Takma adlar: {', '.join(alias_list)}"
    return f"{display_name.strip()} WhatsApp kişilerine kaydedildi."


# ── UI otomasyon ─────────────────────────────────────────────────────────────

def _can_ui_automate() -> bool:
    return os.name == "nt"


def _ps_sendkeys(keys: str) -> None:
    safe = (keys or "").replace("'", "''")
    subprocess.run(
        [
            "powershell", "-NoProfile", "-STA", "-Command",
            "Add-Type -AssemblyName System.Windows.Forms; "
            f"[System.Windows.Forms.SendKeys]::SendWait('{safe}')",
        ],
        check=False, timeout=8, capture_output=True,
    )


def _keyboard_hotkey(modifier: str, key: str) -> None:
    mod, ch = (modifier or "").strip().lower(), (key or "").strip().lower()
    if HAS_PYAUTOGUI:
        if mod in {"ctrl", "control"}:
            pyautogui.hotkey("ctrl", ch)
            return
        if mod == "alt":
            pyautogui.hotkey("alt", ch)
            return
        if mod == "shift":
            pyautogui.hotkey("shift", ch)
            return
    if mod in {"ctrl", "control"}:
        _ps_sendkeys(f"^{ch}")
    elif mod == "alt":
        _ps_sendkeys(f"%{ch}")
    elif mod == "shift":
        _ps_sendkeys(f"+{ch}")
    else:
        _ps_sendkeys(ch)


def _keyboard_press(key: str) -> None:
    mapping = {
        "enter": "{ENTER}", "return": "{ENTER}", "down": "{DOWN}",
        "up": "{UP}", "tab": "{TAB}", "esc": "{ESC}", "escape": "{ESC}",
        "backspace": "{BACKSPACE}", "delete": "{DELETE}",
    }
    k = (key or "").strip().lower()
    if HAS_PYAUTOGUI and k in {"enter", "down", "up", "tab", "esc", "escape", "backspace", "delete"}:
        pyautogui.press(k if k != "escape" else "esc")
        return
    _ps_sendkeys(mapping.get(k, key))


def _ui_paste_text(text: str) -> None:
    if HAS_PYPERCLIP:
        pyperclip.copy(text)
    else:
        safe = text.replace("'", "`'")
        subprocess.run(
            ["powershell", "-Command", f"Set-Clipboard -Value '{safe}'"],
            check=True, timeout=5,
        )
    time.sleep(0.1)
    _keyboard_hotkey("ctrl", "v")


def _focus_whatsapp_window() -> bool:
    script = r"""
$proc = Get-Process | Where-Object {
    $_.MainWindowTitle -match 'WhatsApp' -and $_.MainWindowHandle -ne 0
} | Select-Object -First 1
if (-not $proc) { exit 1 }
Add-Type @"
using System;
using System.Runtime.InteropServices;
public class MiraWin32 {
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
}
"@
[MiraWin32]::ShowWindow($proc.MainWindowHandle, 9) | Out-Null
[void][MiraWin32]::SetForegroundWindow($proc.MainWindowHandle)
exit 0
"""
    try:
        return subprocess.run(
            ["powershell", "-NoProfile", "-STA", "-Command", script],
            capture_output=True, timeout=10,
        ).returncode == 0
    except Exception:
        return False


def _whatsapp_window_rect() -> tuple[int, int, int, int] | None:
    try:
        from actions.screen_vision import _find_window_hwnd
    except ImportError:
        return None
    hwnd, _ = _find_window_hwnd("WhatsApp")
    if not hwnd:
        return None
    rect = wintypes.RECT()
    if not ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    return rect.left, rect.top, rect.right, rect.bottom


def _open_whatsapp_app() -> bool:
    for target in ("whatsapp:", "whatsapp://"):
        try:
            os.startfile(target)
            return True
        except OSError:
            continue
    return False


def _dismiss_whatsapp_overlays() -> None:
    """Arama kutusu, emoji, yan paneller — tekrar gonderimde kritik."""
    for _ in range(4):
        _keyboard_press("esc")
        time.sleep(0.1)


def _prepare_whatsapp_session() -> bool:
    if not _can_ui_automate():
        return False
    if not _open_whatsapp_app():
        return False
    time.sleep(1.6)
    _focus_whatsapp_window()
    time.sleep(0.35)
    _dismiss_whatsapp_overlays()
    return True


def _launch_whatsapp_uri(url: str) -> bool:
    for fn in (
        lambda: os.startfile(url),
        lambda: subprocess.Popen(["cmd", "/c", "start", "", url], shell=False),
    ):
        try:
            fn()
            return True
        except Exception:
            continue
    return False


def _open_chat_by_phone(phone: str, prefill_message: str = "") -> bool:
    """Sohbet ac. Mesaj verilirse URI ile prefill et — ilk gonderim icin guvenilir."""
    digits = re.sub(r"\D+", "", phone or "")
    if not digits:
        return False
    if prefill_message:
        encoded = urllib.parse.quote(prefill_message.strip())
        url = f"whatsapp://send?phone={digits}&text={encoded}"
    else:
        url = f"whatsapp://send?phone={digits}"
    return _launch_whatsapp_uri(url)


def _click_search_bar_area() -> bool:
    """Sol paneldeki 'Ara' / 'Search' kutusuna tikla."""
    coord = _vision_find_button(target="search")
    if coord:
        if _click_xy(coord[0], coord[1]):
            time.sleep(0.35)
            return True
    rect = _whatsapp_window_rect()
    if not rect:
        return False
    left, top, right, bottom = rect
    w, h = max(1, right - left), max(1, bottom - top)
    # Sol sutun ust — WhatsApp Desktop arama cubugu
    x = left + int(w * 0.14)
    y = top + int(h * 0.085)
    ok = _click_xy(x, y)
    if ok:
        time.sleep(0.3)
    return ok


def _search_contact_in_whatsapp_ui(search_name: str) -> bool:
    """
    WhatsApp Desktop'un KENDI arama kutusunu kullanir (statik rehber yok).
    Sol panel arama -> isim yapistir -> ilk sonuc -> sohbet ac.
    """
    label = (search_name or "").strip()
    if not label:
        return False

    _focus_whatsapp_window()
    time.sleep(0.25)
    _dismiss_whatsapp_overlays()
    time.sleep(0.3)

    # Ana sohbet listesine don (acik sohbet varsa)
    for _ in range(2):
        _keyboard_press("esc")
        time.sleep(0.12)

    if not _click_search_bar_area():
        # Yedek: yeni sohbet paneli
        _keyboard_hotkey("ctrl", "n")
        time.sleep(0.75)

    _keyboard_hotkey("ctrl", "a")
    time.sleep(0.08)
    _keyboard_press("backspace")
    time.sleep(0.12)
    _ui_paste_text(label)
    time.sleep(SEARCH_WAIT + 0.4)

    # Ilk eslesen kisi/sohbet
    _keyboard_press("down")
    time.sleep(0.25)
    _keyboard_press("enter")
    time.sleep(1.3)
    return True


def _open_chat_by_name(recipient_name: str) -> bool:
    variants = [recipient_name.strip()]
    parts = [p for p in recipient_name.split() if p.strip()]
    if len(parts) >= 2:
        variants.append(parts[0])
    for variant in variants:
        if variant and _search_contact_in_whatsapp_ui(variant):
            return True
    return False


def _click_message_composer() -> bool:
    """Composer'i Gemini Vision ile bul ve tikla; yedek olarak alt-orta."""
    coord = _vision_find_button(target="composer")
    if coord:
        x, y = coord
        if _click_xy(x, y):
            time.sleep(0.25)
            return True

    rect = _whatsapp_window_rect()
    if not rect:
        return False
    left, top, right, bottom = rect
    w, h = max(1, right - left), max(1, bottom - top)
    x = left + int(w * 0.55)
    y = top + int(h * 0.94)
    ok = _click_xy(x, y)
    if ok:
        time.sleep(0.22)
    return ok


def _compose_message(message: str, send_now: bool) -> bool:
    """
    Composer'a tikla, eski metni temizle, mesaji yapistir, gerekirse gonder.
    Donus: composer'a tiklama+paste akisi tamamlandiysa True.
    """
    text = (message or "").strip()
    if not text:
        return False

    _click_message_composer()
    time.sleep(0.3)

    # Composer'daki eski metni temizle (tekrar gonderim bugi)
    _keyboard_hotkey("ctrl", "a")
    time.sleep(0.1)
    _keyboard_press("backspace")
    time.sleep(0.15)

    _ui_paste_text(text)
    time.sleep(0.55)

    if send_now:
        _keyboard_press("enter")
        time.sleep(0.4)

    return True


def _open_chat(
    recipient_name: str,
    phone: str,
    prefill_message: str = "",
    *,
    ui_only: bool | None = None,
) -> tuple[bool, str, bool]:
    """
    Returns: (ok, error_msg, prefilled)
    ui_only: isimle acilirken yalnizca WhatsApp aramasi; telefon URI yedegi yok.
    """
    if ui_only is None:
        ui_only = _whatsapp_ui_only()

    # Yalnizca kullanici acikca numara verdiyse URI kullan
    if phone and not ui_only:
        if _open_chat_by_phone(phone, prefill_message):
            return True, "", bool(prefill_message)
        return False, "Telefon ile sohbet acilamadi.", False

    if phone and ui_only and prefill_message:
        # Numara + mesaj: URI hala en hizli yol (kullanici numarayi verdi)
        if _open_chat_by_phone(phone, prefill_message):
            return True, "", True
        return False, "Telefon ile sohbet acilamadi.", False

    if recipient_name:
        if _open_chat_by_name(recipient_name):
            return True, "", False
        return (
            False,
            f"'{recipient_name}' WhatsApp aramasinda bulunamadi. "
            "Ismin WhatsApp'taki kayitla ayni oldugundan emin ol.",
            False,
        )
    if phone:
        if _open_chat_by_phone(phone, ""):
            return True, "", False
        return False, "Telefon ile sohbet acilamadi.", False
    return False, "Kisi bilgisi yok.", False


def _try_call_uri(phone: str, *, video: bool) -> bool:
    digits = re.sub(r"\D+", "", phone or "")
    if not digits:
        return False
    patterns = _VIDEO_CALL_URIS if video else _VOICE_CALL_URIS
    for tmpl in patterns:
        if _launch_whatsapp_uri(tmpl.format(phone=digits)):
            time.sleep(2.0)
            return True
    return False


def _click_xy(x: int, y: int) -> bool:
    try:
        if HAS_PYAUTOGUI:
            pyautogui.moveTo(x, y, duration=0.12)
            time.sleep(0.05)
            pyautogui.click()
            return True
    except Exception:
        pass
    try:
        script = f"""
Add-Type -AssemblyName System.Windows.Forms
[System.Windows.Forms.Cursor]::Position = New-Object System.Drawing.Point({x}, {y})
Add-Type @"
using System;
using System.Runtime.InteropServices;
public class MiraClickXY {{
  [DllImport("user32.dll")] public static extern void mouse_event(int f, int x, int y, int d, int e);
}}
"@
[MiraClickXY]::mouse_event(0x0002, 0, 0, 0, 0)
Start-Sleep -Milliseconds 60
[MiraClickXY]::mouse_event(0x0004, 0, 0, 0, 0)
"""
        subprocess.run(
            ["powershell", "-NoProfile", "-STA", "-Command", script],
            timeout=8, capture_output=True,
        )
        return True
    except Exception:
        return False


def _vision_query_window(prompt: str) -> dict | None:
    """WhatsApp ekranina vision sorgusu — JSON dict doner."""
    try:
        from actions.screen_vision import (
            capture_window_by_title,
            analyze_image_with_prompt,
        )
    except ImportError:
        return None

    ok, image_path, _ = capture_window_by_title("WhatsApp", focus=False)
    if not ok:
        return None
    try:
        raw = analyze_image_with_prompt(Path(image_path), prompt)
    except Exception:
        raw = ""
    finally:
        try:
            Path(image_path).unlink(missing_ok=True)
        except Exception:
            pass

    if not raw:
        return None
    match = re.search(r"\{[\s\S]*?\}", raw)
    if not match:
        return None
    try:
        return json.loads(match.group(0))
    except Exception:
        return None


def _verify_chat_open(expected_name: str = "") -> tuple[bool, str, str]:
    """
    Vision ile WhatsApp'ta bir sohbetin acik olup olmadigini dogrula.
    Returns: (is_open, header_name, error_msg)
    """
    prompt = (
        "Bu bir WhatsApp Desktop ekran goruntusudur. Sadece su JSON ile cevap ver: "
        "{\"chat_open\": true/false, \"contact_name\": \"...\"}. "
        "chat_open=true SADECE ust kisimda bir kisi/grup adi VE altinda mesaj balonlari VE "
        "altta mesaj yazma kutusu varsa. Sadece kisi listesi/yeni sohbet paneli gozukuyorsa false dondur. "
        "contact_name acik sohbetin ust kisminda yazan adi tam olarak yaz (emoji dahil)."
    )
    data = _vision_query_window(prompt)
    if data is None:
        return False, "", "Ekran dogrulamasi yapilamadi."
    is_open = bool(data.get("chat_open", False))
    header_name = str(data.get("contact_name", "")).strip()
    if not is_open:
        return False, header_name, "WhatsApp'ta sohbet acilmadi (vision dogrulamasi)."
    return True, header_name, ""


def _verify_message_sent(expected_message: str) -> tuple[bool, str]:
    """
    Mesaj gonderildikten sonra son balonun beklenen metin oldugunu dogrula.
    Returns: (sent_ok, error_msg)
    """
    safe = expected_message.replace('"', "'")[:240]
    prompt = (
        "Bu bir WhatsApp Desktop ekran goruntusudur. Sadece JSON cevapla: "
        "{\"last_outgoing_text\": \"...\", \"matches\": true/false}. "
        "last_outgoing_text = sohbetin EN ALTINDA, SAGDA yer alan giden (yesil/koyu) son mesajin tam metni. "
        f"matches = (last_outgoing_text icinde su metin gecip gecmedigi): \"{safe}\"."
    )
    data = _vision_query_window(prompt)
    if data is None:
        return False, "Mesaj gonderim dogrulamasi yapilamadi."
    if bool(data.get("matches", False)):
        return True, ""
    last = str(data.get("last_outgoing_text", "")).strip()
    if last and expected_message.strip()[:40].casefold() in last.casefold():
        return True, ""
    return False, "Son giden mesaj beklenen metni icermiyor."


def _vision_find_button(
    *,
    target: str,
) -> tuple[int, int] | None:
    """WhatsApp dugme koordinatlarini Vision ile bul (yuzdeyle)."""
    rect = _whatsapp_window_rect()
    if not rect:
        return None
    left, top, right, bottom = rect
    w, h = max(1, right - left), max(1, bottom - top)

    descriptions = {
        "voice": (
            "Bu WhatsApp Desktop ekran goruntusudur. Acik bir sohbet varsa, "
            "sag ustteki SESLI ARAMA dugmesini (telefon ikonu) bul."
        ),
        "video": (
            "Bu WhatsApp Desktop ekran goruntusudur. Acik bir sohbet varsa, "
            "sag ustteki GORUNTULU/VIDEO ARAMA dugmesini (kamera ikonu) bul."
        ),
        "composer": (
            "Bu WhatsApp Desktop ekran goruntusudur. Acik sohbetteki MESAJ YAZMA KUTUSUNUN "
            "(altta, 'Mesaj yaz' veya 'Type a message') merkez koordinatlarini bul."
        ),
        "search": (
            "Bu WhatsApp Desktop ekran goruntusudur. Sol paneldeki ARAMA / SEARCH kutusunu bul "
            "('Ara', 'Search', 'Search or start new chat'). Ust kisimda, sohbet listesinin uzerinde."
        ),
    }

    prompt = (
        descriptions[target]
        + " Yalniz koordinati JSON formatinda dondur: "
        + "{\"x\": 0-100, \"y\": 0-100, \"found\": true/false}. "
        + "x ve y goruntu genisligine/yuksekligine gore yuzdedir."
    )
    data = _vision_query_window(prompt)
    if data is None or not data.get("found", True):
        return None
    try:
        xp = float(data.get("x", -1))
        yp = float(data.get("y", -1))
    except Exception:
        return None
    if not (0 <= xp <= 100 and 0 <= yp <= 100):
        return None
    abs_x = left + int(w * xp / 100.0)
    abs_y = top + int(h * yp / 100.0)
    return abs_x, abs_y


def _click_header_call_button(*, video: bool) -> bool:
    """Sohbet acikken ust bardaki arama dugmesine tikla — Gemini Vision ile."""
    coord = _vision_find_button(target="video" if video else "voice")
    if coord:
        x, y = coord
        _focus_whatsapp_window()
        time.sleep(0.3)
        return _click_xy(x, y)

    # Yedek: oransal koordinat
    rect = _whatsapp_window_rect()
    if not rect:
        return False
    left, top, right, bottom = rect
    w, h = max(1, right - left), max(1, bottom - top)
    x_ratio = 0.83 if video else 0.88
    x = left + int(w * x_ratio)
    y = top + int(h * 0.065)
    _focus_whatsapp_window()
    time.sleep(0.25)
    return _click_xy(x, y)


# ── Genel API ────────────────────────────────────────────────────────────────

def send_whatsapp_message(
    message: str,
    phone_number: str = "",
    recipient_name: str = "",
    send_now: bool = False,
    app_target: str = "auto",
) -> str:
    if not message or not message.strip():
        return "Mesaj boş olamaz."

    app_target = (app_target or "auto").strip().lower()
    ui_only = _whatsapp_ui_only()
    phone, name, source, err = resolve_whatsapp_recipient(
        recipient_name, phone_number, ui_only=ui_only
    )
    if err:
        return err

    label = name or (f"+{phone}" if phone else "kisi")
    source_note = ""
    if source == "explicit_phone":
        source_note = " (numara ile)"
    elif source == "whatsapp_ui":
        source_note = " (WhatsApp aramasi)"

    # Desktop otomasyon — her zaman WhatsApp icindeki arama
    if app_target in {"auto", "desktop"} and _can_ui_automate():
        if not _prepare_whatsapp_session():
            if app_target == "desktop":
                return "WhatsApp Desktop acilamadi."
        else:
            # Isim verildiyse: yalnizca WhatsApp aramasi; URI prefill yok
            prefill = message if (phone and not name) else ""
            open_phone = phone if (phone and not name) else ""
            open_name = name if name else ""

            ok_chat, chat_err, prefilled = _open_chat(
                open_name,
                open_phone,
                prefill_message=prefill,
                ui_only=ui_only,
            )
            if ok_chat:
                time.sleep(CHAT_LOAD_WAIT)
                _focus_whatsapp_window()
                time.sleep(0.4)

                if prefilled:
                    if send_now:
                        _keyboard_press("enter")
                        time.sleep(1.2)
                        ok_sent, sent_err = _verify_message_sent(message)
                        if ok_sent:
                            return f"WhatsApp Desktop — {label}{source_note} kisine mesaj gonderildi."
                        return (
                            f"{label}{source_note} sohbetini actim ama gonderim dogrulanamadi: {sent_err}. "
                            "WhatsApp penceresinin onde oldugundan ve mesaj kutusunun aktif oldugundan emin ol."
                        )
                    return f"WhatsApp Desktop — {label}{source_note} icin mesaj taslagı hazir."

                # Isim ile arama — once sohbet acilmis mi dogrula
                is_open, header_name, verify_err = _verify_chat_open(name)
                if not is_open:
                    return (
                        f"Sohbet acilamadi: {verify_err} "
                        f"WhatsApp'ta '{name}' adini aradim; isim tam eslesmiyor olabilir."
                    ).strip()

                # Header farkliysa kullaniciya bildir
                header_warn = ""
                if header_name and name and _normalize_lookup(header_name) and _normalize_lookup(name):
                    if _normalize_lookup(name) not in _normalize_lookup(header_name) and \
                       _normalize_lookup(header_name) not in _normalize_lookup(name):
                        header_warn = f" (acilan sohbet basligi: {header_name})"

                paste_ok = _compose_message(message, send_now)
                if not paste_ok:
                    return (
                        f"WhatsApp'ta {header_name or label}{header_warn} sohbeti acildi ama mesaj kutusuna yazi "
                        "yapistirilamadi. WhatsApp penceresi acik ve gorunur olmali."
                    )

                if not send_now:
                    return f"WhatsApp Desktop — {header_name or label}{source_note}{header_warn} icin mesaj taslagı hazir."

                time.sleep(1.0)
                ok_sent, sent_err = _verify_message_sent(message)
                if ok_sent:
                    return f"WhatsApp Desktop — {header_name or label}{source_note}{header_warn} kisine mesaj gonderildi."
                return (
                    f"{header_name or label}{header_warn} sohbeti acildi ama gonderim dogrulanamadi: {sent_err}. "
                    "Mesaj kutusuna yazildi mi kontrol et."
                )

            if phone or name:
                if app_target == "desktop":
                    return f"Sohbet acilamadi: {chat_err}".strip()

    # Web yedek — yalnizca acikca verilen numara
    if phone and not ui_only:
        url = (
            f"https://web.whatsapp.com/send?phone={phone}"
            f"&text={urllib.parse.quote(message.strip())}"
        )
        try:
            webbrowser.open(url)
            if send_now:
                time.sleep(2.5)
                _keyboard_press("enter")
                return f"WhatsApp Web — {label}{source_note} mesaj gonderildi."
            return f"WhatsApp Web — {label}{source_note} taslak acildi."
        except Exception as exc:
            return f"WhatsApp Web acilamadi: {exc}"

    if name:
        return (
            f"'{name}' icin WhatsApp Desktop acik olmali ve kisi WhatsApp aramasinda "
            "gorunmeli. Ismi WhatsApp'taki kayitla ayni soyle."
        )
    return "Kisi adi veya telefon numarasi gerekli."


def whatsapp_voice_call(
    recipient_name: str = "",
    phone_number: str = "",
) -> str:
    ui_only = _whatsapp_ui_only()
    phone, name, source, err = resolve_whatsapp_recipient(
        recipient_name, phone_number, ui_only=ui_only
    )
    if err:
        return err
    label = name or f"+{phone}"

    if phone and not ui_only and _try_call_uri(phone, video=False):
        return f"{label} ile sesli arama baslatildi."

    if not _prepare_whatsapp_session():
        return "WhatsApp acilamadi."

    ok_chat, chat_err, _ = _open_chat(name, phone, ui_only=ui_only)
    if not ok_chat:
        return f"Sesli arama icin sohbet acilamadi: {chat_err}"

    time.sleep(CHAT_LOAD_WAIT)
    _focus_whatsapp_window()
    time.sleep(0.4)

    if _click_header_call_button(video=False):
        return f"{label} ile sesli arama baslatildi."

    return (
        f"{label} sohbeti acildi ama sesli arama dugmesi bulunamadi. "
        "WhatsApp penceresinde sag ustteki telefon ikonuna tiklayin."
    )


def whatsapp_video_call(
    recipient_name: str = "",
    phone_number: str = "",
) -> str:
    ui_only = _whatsapp_ui_only()
    phone, name, source, err = resolve_whatsapp_recipient(
        recipient_name, phone_number, ui_only=ui_only
    )
    if err:
        return err
    label = name or f"+{phone}"

    if phone and not ui_only and _try_call_uri(phone, video=True):
        return f"{label} ile goruntulu arama baslatildi."

    if not _prepare_whatsapp_session():
        return "WhatsApp acilamadi."

    ok_chat, chat_err, _ = _open_chat(name, phone, ui_only=ui_only)
    if not ok_chat:
        return f"Goruntulu arama icin sohbet acilamadi: {chat_err}"

    time.sleep(CHAT_LOAD_WAIT)
    _focus_whatsapp_window()
    time.sleep(0.4)

    if _click_header_call_button(video=True):
        return f"{label} ile goruntulu arama baslatildi."

    return (
        f"{label} sohbeti acildi ama goruntulu arama dugmesi bulunamadi. "
        "WhatsApp penceresinde sag ustteki kamera ikonuna tiklayin."
    )
