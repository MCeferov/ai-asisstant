#!/usr/bin/env python3
"""
MIRA Windows — Gercek zamanli sesli yardimci cekirdegi
Windows ortamina uyarlanmis calisma akisi
"""

import asyncio
import datetime
import threading
import time
import traceback
import os
import re
from pathlib import Path

import pyaudio  # type: ignore[reportMissingModuleSource]

from services.audio_playback import PcmPlaybackWriter
from services.pyaudio_shared import get_pyaudio
from google import genai  # type: ignore[reportMissingImports]
from google.genai import types  # type: ignore[reportMissingImports]

from app_config import get_app_config_value
from ui import MiraUI
from memory.memory_manager import load_memory, update_memory, delete_memory, format_memory_for_prompt
from services.user_location import format_location_context
from actions.open_app import close_app, open_app
from actions.sys_info  import sys_info
from actions.calendar import get_calendar_events, add_calendar_event, delete_calendar_event
from actions.reminders import get_reminders, add_reminder
from actions.browser   import browser_control
from actions.shell     import shell_run
from actions.whatsapp import (
    save_whatsapp_contact,
    send_whatsapp_message,
    whatsapp_video_call,
    whatsapp_voice_call,
)
from actions.whatsapp_inbox import get_whatsapp_inbox
from actions.media     import play_media
from actions.weather   import get_weather_summary
from actions.screen_vision import analyze_screen
from actions.youtube_stats import get_youtube_channel_report
from wakeup_listener import WakeGestureListener
from services.notification_hub import start_notification_hub
from app_config import get_app_config_value, get_assistant_display_name, get_assistant_speech_name

# ── Paths ───────────────────────────────────────────────────────────────────
BASE_DIR        = Path(__file__).resolve().parent
PROMPT_PATH     = BASE_DIR / "core" / "prompt.txt"


CONTROL_TOKEN_RE = re.compile(r"<ctrl\d+>", re.IGNORECASE)


class ReconnectRequested(Exception):
    """Ses degisimi veya yeniden baglanti istegi."""


_PENDING_ALERTS: list[tuple[str, ...]] = []
_PENDING_LOCK = threading.Lock()

# ── Model ───────────────────────────────────────────────────────────────────
LIVE_MODEL = "models/gemini-2.5-flash-native-audio-latest"

# ── Audio ───────────────────────────────────────────────────────────────────
FORMAT           = pyaudio.paInt16
CHANNELS         = 1
SEND_SAMPLE_RATE = 16000
RECV_SAMPLE_RATE = 24000
CHUNK_SIZE       = 1024
OUTPUT_FRAMES_PER_BUFFER = 4096
pya              = get_pyaudio()

# ── Tool tanımları ──────────────────────────────────────────────────────────
TOOL_DECLARATIONS = [
    {
        "name": "open_app",
        "description": "Windows'ta herhangi bir uygulamayı açar. Spotify, Chrome, Terminal, Dosya Gezgini, VS Code vb.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "app_name": {
                    "type": "STRING",
                    "description": "Uygulama adı (örn. 'Spotify', 'Chrome', 'Terminal')"
                }
            },
            "required": ["app_name"]
        }
    },
    {
        "name": "close_app",
        "description": (
            "Acik bir Windows uygulamasini kapatir. Once pencereyi kibarca kapatmayi dener, "
            "gerekirse process'i sonlandirir. Kullanici 'kapat', 'bagla', 'kapa' dediginde kullan."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "app_name": {
                    "type": "STRING",
                    "description": "Kapatilacak uygulama. Ornek: WhatsApp, Chrome, Spotify"
                },
                "force": {
                    "type": "BOOLEAN",
                    "description": "true ise process zorla sonlandirilir"
                }
            },
            "required": ["app_name"]
        }
    },
    {
        "name": "sys_info",
        "description": "Sistem bilgisi alır: pil durumu, CPU, RAM, disk, saat, tarih, ağ bağlantısı.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {
                    "type": "STRING",
                    "description": "battery | cpu | ram | disk | time | date | network | all"
                }
            },
            "required": ["query"]
        }
    },
    {
        "name": "get_weather",
        "description": (
            "Anlik hava durumunu ozetler. Kullanici sehir belirtmezse otomatik tespit edilen "
            "gercek konumu kullanir. Hava durumunu, sicakligi veya yagmur durumunu sordugunda kullan."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "location": {
                    "type": "STRING",
                    "description": "Sehir veya konum. Bos birakilirsa kullanicinin bulundugu yer kullanilir."
                }
            }
        }
    },
    {
        "name": "get_calendar_events",
        "description": (
            "Takvim (Google Calendar) etkinliklerini okur. "
            "Bugun, yarin, siradaki etkinlik veya yaklasan ajandayi ozetler. "
            "Kullanici toplanti, takvim, ajanda, etkinlik veya gunluk programini sordugunda kullan."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {
                    "type": "STRING",
                    "description": (
                        "today | tomorrow | next | agenda | week veya dogal dilde "
                        "'onumuzdeki 30 gun', '2 hafta', 'bu ay', 'gelecek ay'"
                    )
                },
                "limit": {
                    "type": "NUMBER",
                    "description": "Maksimum etkinlik sayisi"
                }
            },
            "required": ["query"]
        }
    },
    {
        "name": "add_calendar_event",
        "description": (
            "Takvim (Google Calendar) servisine yeni etkinlik ekler. "
            "Kullanici toplanti, randevu, takvime ekleme veya etkinlik olusturma isterse kullan. "
            "Baslangic tarihini gercek tarih/saat olarak ver; bitis verilmezse varsayilan sure kullanilir."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "title": {
                    "type": "STRING",
                    "description": "Etkinlik basligi. Ornek: 'Disci Randevusu'"
                },
                "start_iso": {
                    "type": "STRING",
                    "description": "Baslangic tarih/saat. ISO veya yyyy-MM-dd HH:mm formatinda."
                },
                "end_iso": {
                    "type": "STRING",
                    "description": "Bitis tarih/saat. Opsiyonel."
                },
                "location": {
                    "type": "STRING",
                    "description": "Etkinlik konumu. Opsiyonel."
                },
                "notes": {
                    "type": "STRING",
                    "description": "Etkinlik notlari. Opsiyonel."
                },
                "calendar_name": {
                    "type": "STRING",
                    "description": "Eklenecek takvim adi. Opsiyonel."
                },
                "all_day": {
                    "type": "BOOLEAN",
                    "description": "true ise tum gun etkinligi olusturur."
                }
            },
            "required": ["title", "start_iso"]
        }
    },
    {
        "name": "delete_calendar_event",
        "description": (
            "Takvim (Google Calendar) servisinden etkinlik siler. "
            "Kullanici bir toplantiyi, randevuyu veya takvim kaydini silmek istediginde kullan. "
            "Ayni ada birden fazla etkinlik varsa dogru kaydi bulmak icin baslangic tarihini gercek tarih/saat olarak ver."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "title": {
                    "type": "STRING",
                    "description": "Silinecek etkinlik basligi. Ornek: 'Disci Randevusu'"
                },
                "start_iso": {
                    "type": "STRING",
                    "description": "Opsiyonel tarih/saat. Ayni isimli birden fazla etkinligi ayirt etmek icin kullan."
                },
                "calendar_name": {
                    "type": "STRING",
                    "description": "Opsiyonel takvim adi"
                },
                "delete_all_matches": {
                    "type": "BOOLEAN",
                    "description": "true ise eslesen tum etkinlikleri siler"
                }
            },
            "required": ["title"]
        }
    },
    {
        "name": "get_reminders",
        "description": (
            "Hatırlatıcılar (Microsoft To-Do) listesini okur. "
            "Bugunku, yaklasan, geciken veya tum acik animsaticilari ozetler. "
            "Kullanici hatirlatma, animsatici, reminder veya yapilacaklar listesini sordugunda kullan."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {
                    "type": "STRING",
                    "description": "today | upcoming | overdue | all | next"
                },
                "limit": {
                    "type": "NUMBER",
                    "description": "Maksimum animsatici sayisi"
                },
                "list_name": {
                    "type": "STRING",
                    "description": "Istenirse belirli bir animsatici listesi adi"
                }
            },
            "required": ["query"]
        }
    },
    {
        "name": "add_reminder",
        "description": (
            "Hatırlatıcılar (Microsoft To-Do) uygulamasina yeni bir animsatici ekler. "
            "Kullanici 'hatirlat', 'animsatici ekle', 'reminder kur' dediginde kullan. "
            "Goreli zaman ifadelerini bugunku tarih baglamina gore due_iso alanina ISO formatinda cevir."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "title": {
                    "type": "STRING",
                    "description": "Animsatici basligi"
                },
                "due_iso": {
                    "type": "STRING",
                    "description": "Opsiyonel tarih/saat. Ornek: 2026-04-13T09:00 veya tum gun icin 2026-04-13"
                },
                "notes": {
                    "type": "STRING",
                    "description": "Opsiyonel not"
                },
                "list_name": {
                    "type": "STRING",
                    "description": "Opsiyonel animsatici listesi"
                },
                "priority": {
                    "type": "STRING",
                    "description": "low | medium | high"
                },
                "all_day": {
                    "type": "BOOLEAN",
                    "description": "Tum gun animsatici ise true"
                }
            },
            "required": ["title"]
        }
    },
    {
        "name": "browser_control",
        "description": "Tarayıcıda URL açar, Google'da arama yapar veya YouTube'da ilk sonucu doğrudan oynatır.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {"type": "STRING", "description": "open_url | search | play_youtube"},
                "url":    {"type": "STRING", "description": "Açılacak URL (open_url için)"},
                "query":  {"type": "STRING", "description": "Arama sorgusu (search veya play_youtube için)"}
            },
            "required": ["action"]
        }
    },
    {
        "name": "shell_run",
        "description": "Windows komut satırı komutu çalıştırır. Dosya işlemleri, sistem yönetimi.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "command": {
                    "type": "STRING",
                    "description": "Çalıştırılacak komut"
                }
            },
            "required": ["command"]
        }
    },
    {
        "name": "play_media",
        "description": (
            "YouTube, Spotify veya Spotify/YouTube'da şarkı, müzik veya video açar. "
            "Kullanıcı belirli bir platform söylerse onu kullan. "
            "Belirtmezse uygun olanı dene. "
            "Kullanıcı 'çal', 'oynat', 'aç' diyorsa autoplay=true kullan."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {
                    "type": "STRING",
                    "description": "Şarkı, sanatçı, albüm veya video arama ifadesi"
                },
                "provider": {
                    "type": "STRING",
                    "description": "auto | youtube | spotify | apple_music"
                },
                "autoplay": {
                    "type": "BOOLEAN",
                    "description": "true ise mümkünse doğrudan oynatır"
                }
            },
            "required": ["query"]
        }
    },
    {
        "name": "get_youtube_channel_report",
        "description": (
            "YouTube kanalinin public istatistiklerini ve son videolarin performansini raporlar. "
            "Kullanici kanal istatistiklerini, abone sayisini, son videolarini, buyume hizini "
            "veya YouTube analizini sordugunda kullan. Bu arac Studio yerine public YouTube Data API verisini kullanir."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {
                    "type": "STRING",
                    "description": (
                        "Dogal dilde analiz istegi. Ornek: "
                        "'YouTube istatistiklerim nasil', 'son videolarimi analiz et', "
                        "'kanal buyumemi ozetle'"
                    )
                },
                "handle": {
                    "type": "STRING",
                    "description": (
                        "Opsiyonel kanal handle'i, kanal linki veya kanal ID'si. "
                        "Bos birakilirsa ayarlardaki youtube_channel_handle kullanilir."
                    )
                },
                "video_limit": {
                    "type": "NUMBER",
                    "description": "Analize dahil edilecek son video sayisi. Varsayilan 6."
                }
            },
            "required": ["query"]
        }
    },
    {
        "name": "analyze_screen",
        "description": (
            "Aktif pencerenin ekran goruntusunu alip Gemini vision ile analiz eder. "
            "Kullanici ekranda ne oldugunu, bir hatayi, gorunen metni, butonlari veya pencere icerigini sordugunda kullan. "
            "Bu surum yalnizca aktif pencereyi destekler."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {
                    "type": "STRING",
                    "description": "Kullanicinin ekranla ilgili sorusu. Ornek: 'Bu hatayi oku', 'Ekranda ne var?'"
                },
                "target": {
                    "type": "STRING",
                    "description": "Su an sadece active_window desteklenir."
                }
            },
            "required": ["query"]
        }
    },
    {
        "name": "save_memory",
        "description": "Kullanıcı hakkında önemli bilgiyi kalıcı belleğe kaydeder. İsim, tercihler, projeler vb. duyunca sessizce çağır.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "category": {
                    "type": "STRING",
                    "description": "identity | preferences | projects | notes"
                },
                "key":   {"type": "STRING", "description": "Kısa anahtar (örn. 'name')"},
                "value": {"type": "STRING", "description": "Değer (İngilizce)"}
            },
            "required": ["category", "key", "value"]
        }
    },
    {
        "name": "delete_memory",
        "description": (
            "Kalici hafizadaki bir kaydi siler. "
            "Kullanici 'bunu hafizandan kaldir', 'unut', 'sil' gibi bir sey derse kullan. "
            "Mumkunse category ve key ile sil; emin degilsen match_text ile ilgili kaydi bulup kaldir."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "category": {
                    "type": "STRING",
                    "description": "Kaydin kategorisi. Ornek: notes | identity | preferences | projects"
                },
                "key": {
                    "type": "STRING",
                    "description": "Silinecek anahtar. Ornek: claude_limit_refresh"
                },
                "match_text": {
                    "type": "STRING",
                    "description": "Kaydi bulmak icin kullanilacak dogal dil parcasi. Ornek: 'claude ai limit yenilenmesi'"
                }
            }
        }
    },
    {
        "name": "send_whatsapp_message",
        "description": (
            "WhatsApp Desktop üzerinden mesaj taslağı açar veya mesajı gönderir. "
            "recipient_name verildiğinde WhatsApp Desktop'un KENDI arama kutusunu kullanir "
            "(statik phone_book kullanilmaz). Kisi WhatsApp'ta kayitli ve isim eslesmeli. "
            "phone_number yalnizca kullanici acikca numara verdiyse kullanilir. "
            "'WhatsApp aç ve X'e mesaj yaz' denildiğinde open_app çağırma; doğrudan bu aracı kullan. "
            "Kullanıcı 'gönder', 'yolla', 'yaz' gibi niyet söylüyorsa send_now=true kullan. "
            "Yalnızca 'hazırla', 'taslak aç', 'gönderme' diyorsa send_now=false kullan. "
            "Araç başarılı döndüyse numara bulunamadı deme."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "recipient_name": {
                    "type": "STRING",
                    "description": "Kişi adı. Örn: 'Anne', 'Ahmet', 'Ece'"
                },
                "phone_number": {
                    "type": "STRING",
                    "description": "Uluslararası telefon numarası. Örn: +905551112233"
                },
                "message": {
                    "type": "STRING",
                    "description": "Gönderilecek mesaj içeriği"
                },
                "app_target": {
                    "type": "STRING",
                    "description": "desktop | web | auto. Varsayılan auto, tercihen desktop."
                },
                "send_now": {
                    "type": "BOOLEAN",
                    "description": "true ise sohbet açıldıktan sonra mesajı otomatik gönderir"
                }
            },
            "required": ["message"]
        }
    },
    {
        "name": "get_whatsapp_inbox",
        "description": (
            "WhatsApp Desktop penceresini ve Windows bildirimlerini okuyarak gelen mesajlari listeler. "
            "Once Windows bildirimlerindeki TAM mesaj metnini okur; WhatsApp penceresini kucultmez. "
            "Kullanici 'gelen mesajlar', 'kim yazdi', 'son mesajlar', 'WhatsApp kontrol' dediginde "
            "MUTLAKA bu araci kullan. WhatsApp kapaliysa arac acmayi dener. "
            "ASLA 'gizlilik nedeniyle okuyamam' veya 'mesajlari inceleyemem' deme. "
            "Sonucu Turkce ozetle: kimler yazmis, ne yazmis."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "limit": {
                    "type": "NUMBER",
                    "description": "Maksimum mesaj sayisi. Varsayilan 10."
                },
                "within_minutes": {
                    "type": "NUMBER",
                    "description": "Kac dakika geriye bakilsin. Varsayilan 180."
                }
            }
        }
    },
    {
        "name": "save_whatsapp_contact",
        "description": (
            "Sık kullanılan bir WhatsApp kişisini adı ve telefon numarasıyla kalıcı belleğe kaydeder. "
            "Kullanıcı bir kişiyi 'annem', 'Ahmet', 'iş ortağım' gibi tekrar kullanılacak şekilde tanımladığında kullan."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "display_name": {
                    "type": "STRING",
                    "description": "Kaydedilecek kişi adı. Örn: 'Annem', 'Ahmet'"
                },
                "phone_number": {
                    "type": "STRING",
                    "description": "Uluslararası telefon numarası. Örn: +905551112233"
                },
                "aliases": {
                    "type": "STRING",
                    "description": "Virgülle ayrılmış alternatif hitaplar. Örn: 'anne, annem, mom'"
                }
            },
            "required": ["display_name", "phone_number"]
        }
    },
    {
        "name": "whatsapp_voice_call",
        "description": (
            "WhatsApp Desktop uzerinden sesli (voice) arama baslatir. "
            "recipient_name veya phone_number ile calisir. "
            "'Ara', 'sesli ara', 'telefon et', 'voice call' denildiginde kullan."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "recipient_name": {"type": "STRING", "description": "Kisi adi"},
                "phone_number": {"type": "STRING", "description": "Telefon numarasi +90..."},
            },
        },
    },
    {
        "name": "whatsapp_video_call",
        "description": (
            "WhatsApp Desktop uzerinden goruntulu (video) arama baslatir. "
            "'Video ara', 'goruntulu ara', 'video call' denildiginde kullan."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "recipient_name": {"type": "STRING", "description": "Kisi adi"},
                "phone_number": {"type": "STRING", "description": "Telefon numarasi"},
            },
        },
    },
    {
        "name": "open_camera",
        "description": (
            "MIRA uygulamasinin icinde webcam onizlemesini acar. "
            "Kullanici 'kamerayi ac', 'kendimi gor', 'kamera ac' dediginde kullan."
        ),
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    {
        "name": "close_camera",
        "description": "MIRA icindeki kamera onizlemesini kapatir.",
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    {
        "name": "open_desktop_hud",
        "description": (
            "Tam ekran seffaf masaustu modu: arka planda gercek Windows masaustu gorunur, "
            "el hareketleri ile fare kontrolu (pinch=surukle). "
            "'masaustu modu', 'eli ile kontrol', 'masaustunu gor', 'el ile surukle' denildiginde kullan."
        ),
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    {
        "name": "close_desktop_hud",
        "description": "Masaustu HUD ve el kontrolunu kapatir.",
        "parameters": {"type": "OBJECT", "properties": {}},
    },
]


def _run_on_ui_thread(ui: MiraUI, fn, timeout: float = 12.0) -> str:
    """Tkinter islemlerini ana thread'de calistir."""
    if threading.current_thread() is threading.main_thread():
        return fn()
    done = threading.Event()
    holder: list[str] = [""]

    def work():
        try:
            holder[0] = fn()
        except Exception as exc:
            holder[0] = f"Hata: {exc}"
        finally:
            done.set()

    ui.root.after(0, work)
    if not done.wait(timeout):
        return "UI islemi zaman asimina ugradi."
    return holder[0]


def get_api_key() -> str:
    return str(get_app_config_value("gemini_api_key", "") or "")


def load_system_prompt() -> str:
    try:
        return PROMPT_PATH.read_text(encoding="utf-8")
    except Exception:
        return (
            "Sen MIRA'sin — Windows'ta çalışan kişisel AI asistanı. "
            "Türkçe konuş. Kısa ve net yanıtlar ver. "
            "Araçları kullanarak görevleri tamamla, asla taklit etme."
        )


class MiraLive:
    def __init__(self, ui: MiraUI):
        self.ui             = ui
        self.session        = None
        self.audio_in_queue = None
        self.out_queue      = None
        self._loop          = None
        self._is_speaking   = False
        self._speaking_lock = threading.Lock()
        self._connected_voice = ""
        self._reconnect_requested = False
        self._last_proactive_at = 0.0
        self._proactive_gap_sec = 2.5
        self._audio_writer: PcmPlaybackWriter | None = None

        self.ui.on_text_command  = self._on_text_command
        self.ui.on_pause_toggle  = self._on_pause_toggle
        self.ui.on_effects_state_change = self._on_effects_state_change
        self.ui.on_voice_change = self._on_voice_change
        self.ui.on_assistant_rename = self._on_assistant_rename
        self._paused             = False

    def _on_pause_toggle(self, paused: bool):
        self._paused = paused

    def _on_effects_state_change(self, enabled: bool):
        pass

    def _on_voice_change(self, _voice: str):
        self._reconnect_requested = True

    def _on_assistant_rename(self):
        self._reconnect_requested = True

    def _send_identity_bootstrap(self):
        """Modelin Jarvis diye konusmasini engellemek icin sessiz kimlik hatirlatmasi."""
        if not self._loop or not self.session:
            return
        try:
            fut = asyncio.run_coroutine_threadsafe(
                self.session.send_client_content(
                    turns={
                        "parts": [{
                            "text": (
                                f"[SISTEM: Baglanti kuruldu. Adin {get_assistant_speech_name()}. "
                                f"Kullaniciya Turkce 'Merhaba, ben {get_assistant_speech_name()}, dinliyorum' de. "
                                f"Sadece bu adi kullan.]"
                            )
                        }]
                    },
                    turn_complete=True,
                ),
                self._loop,
            )
            fut.add_done_callback(lambda f: f.exception() if f.done() else None)
        except Exception:
            pass

    def _proactive_speak_enabled(self, *, whatsapp: bool = False) -> bool:
        if whatsapp:
            raw = get_app_config_value("whatsapp_inbox_speak", True)
        else:
            raw = get_app_config_value("realtime_notification_speak", True)
        return raw not in (False, "false", "0", 0, "off")

    def _speak_proactive(self, prompt: str, *, whatsapp: bool = False):
        with self._speaking_lock:
            if self._is_speaking:
                return
        if self._paused or not self._proactive_speak_enabled(whatsapp=whatsapp):
            return
        now = time.monotonic()
        if now - self._last_proactive_at < self._proactive_gap_sec:
            return
        self._last_proactive_at = now
        if not self._loop or not self.session:
            return
        try:
            fut = asyncio.run_coroutine_threadsafe(
                self.session.send_client_content(
                    turns={"parts": [{"text": prompt}]},
                    turn_complete=True,
                ),
                self._loop,
            )
            fut.add_done_callback(lambda f: f.exception() if f.done() else None)
        except Exception:
            pass

    def notify_whatsapp_incoming(self, sender: str, preview: str = ""):
        """Gelen WhatsApp mesajini UI ve sesli cekirdege bildirir."""
        self.ui.announce_whatsapp_incoming(sender, preview)
        sender_clean = " ".join(str(sender or "").split()).strip() or "Bir kisi"
        preview_clean = " ".join(str(preview or "").split()).strip()
        if not self._proactive_speak_enabled(whatsapp=True):
            return
        if preview_clean:
            prompt = (
                f"Kullanici sormadan tek cumlelik Turkce sesli bildirim yap. "
                f"Adin {get_assistant_speech_name()}. {sender_clean} WhatsApp'tan yazdi: {preview_clean}"
            )
        else:
            prompt = (
                f"Kullanici sormadan tek cumlelik Turkce sesli bildirim yap. "
                f"Adin {get_assistant_speech_name()}. {sender_clean} WhatsApp'tan mesaj gonderdi."
            )
        self._speak_proactive(prompt, whatsapp=True)

    def notify_system_notification(self, app: str, title: str, body: str = ""):
        self.ui.announce_notification(app, title, body)
        if not self._proactive_speak_enabled(whatsapp=False):
            return
        app_clean = " ".join(str(app or "").split()).strip() or "Bir uygulama"
        title_clean = " ".join(str(title or "").split()).strip()
        body_clean = " ".join(str(body or "").split()).strip()
        detail = body_clean or title_clean
        if detail and title_clean and body_clean:
            detail = f"{title_clean}. {body_clean}"
        elif title_clean:
            detail = title_clean
        prompt = (
            f"Kullanici sormadan tek cumlelik Turkce sesli bildirim yap. "
            f"Adin {get_assistant_speech_name()}. {app_clean} bildirimi: {detail}"
        )
        self._speak_proactive(prompt, whatsapp=False)

    def flush_pending_alerts(self):
        with _PENDING_LOCK:
            pending = list(_PENDING_ALERTS)
            _PENDING_ALERTS.clear()
        for item in pending:
            kind = item[0]
            if kind == "whatsapp":
                self.notify_whatsapp_incoming(item[1], item[2] if len(item) > 2 else "")
            elif kind == "generic":
                self.notify_system_notification(
                    item[1], item[2], item[3] if len(item) > 3 else ""
                )

    def _focus_ui_section_for_tool(self, tool_name: str, args: dict):
        if tool_name == "sys_info":
            query = str(args.get("query", "")).strip().lower()
            if query in {"time", "saat", "zaman", "date", "tarih"}:
                self.ui.focus_panel("time", duration_ms=5200)
            else:
                self.ui.focus_panel("system", duration_ms=5200)
        elif tool_name == "get_weather":
            self.ui.focus_panel("weather", duration_ms=5600)

    def _on_text_command(self, text: str):
        if self._paused:
            return
        self.ui.write_log(f"Siz: {text}")
        if not self._loop or not self.session:
            self.ui.write_log("ERR: MIRA bağlantısı henüz hazır değil.")
            return
        asyncio.run_coroutine_threadsafe(
            self.session.send_client_content(
                turns={"parts": [{"text": text}]},
                turn_complete=True
            ),
            self._loop
        )

    async def _interrupt_audio(self):
        try:
            if self.audio_in_queue:
                while not self.audio_in_queue.empty():
                    try:
                        self.audio_in_queue.get_nowait()
                    except Exception:
                        break
            writer = self._audio_writer
            if writer:
                await asyncio.to_thread(writer.clear)
            if self.session:
                await self.session.send_realtime_input(audio_stream_end=True)
            self.set_speaking(False)
        except Exception:
            pass


    def set_speaking(self, value: bool):
        with self._speaking_lock:
            self._is_speaking = value
        try:
            self.ui.sound.set_voice_active(value)
        except Exception:
            pass
        if value:
            self.ui.set_state("SPEAKING")
        else:
            self.ui.set_state("LISTENING")

    def speak_error(self, tool_name: str, error: str):
        short = str(error)[:120]
        self.ui.write_log(f"ERR: {tool_name} — {short}")
        self.ui.write_debug(f"{tool_name}: {short}", level="ERROR")
        self.ui.set_state("ERROR")

    @staticmethod
    def _result_looks_like_error(result) -> bool:
        text = str(result or "").strip().lower()
        if not text:
            return False
        error_markers = (
            "hata",
            "error",
            "alinamadi",
            "alınamadı",
            "bulunamadi",
            "bulunamadı",
            "acilamadi",
            "açılamadı",
            "tamamlanamadi",
            "tamamlanamadı",
            "gecersiz",
            "geçersiz",
            "izin gerekiyor",
            "izin gerekli",
            "baglanti",
            "bağlantı",
            "gerekli.",
        )
        return any(marker in text for marker in error_markers)

    @staticmethod
    def _should_play_success_sfx(tool_name: str, args: dict, result) -> bool:
        action_tools = {
            "open_app",
            "add_calendar_event",
            "add_reminder",
            "delete_calendar_event",
            "remove_calendar_event",
        }
        if tool_name in action_tools:
            return True

        if tool_name in {
            "send_whatsapp_message",
            "whatsapp_voice_call",
            "whatsapp_video_call",
        }:
            text = str(result or "").lower()
            if tool_name == "send_whatsapp_message":
                if bool(args.get("send_now", False)):
                    return "gönderildi" in text or "gonderildi" in text
                return False
            return "baslatildi" in text or "baslatıldı" in text or "arama" in text

        return False

    @staticmethod
    def _clean_transcript_text(text: str) -> tuple[str, bool]:
        raw = str(text or "")
        had_noise = False
        if CONTROL_TOKEN_RE.search(raw):
            had_noise = True
            raw = CONTROL_TOKEN_RE.sub(" ", raw)
        cleaned = []
        for ch in raw:
            if ch in "\n\r\t" or ord(ch) >= 32:
                cleaned.append(ch)
            else:
                had_noise = True
        normalized = " ".join("".join(cleaned).split())
        return normalized.strip(), had_noise

    def _build_config(self) -> types.LiveConnectConfig:
        memory  = load_memory()
        mem_str = format_memory_for_prompt(memory)
        sys_p   = load_system_prompt()
        now     = datetime.datetime.now()
        time_ctx = f"[ŞU ANKİ ZAMAN]\n{now.strftime('%A, %d %B %Y — %H:%M')}\n\n"

        loc_ctx = format_location_context()
        speech_name = get_assistant_speech_name()
        identity = (
            "[KIMLIK — ZORUNLU]\n"
            f"Senin adin {speech_name}. Kullanici sana baska isimle seslenirse nazikce "
            f"'Ben {speech_name}' diyerek duzelt.\n"
            "Kullanici 'Merhaba', 'Hey' veya dogrudan komut verdiginde yanit ver.\n"
            f"Ilk karsilamada: 'Merhaba, ben {speech_name}' tarzinda kisa Turkce karsilama yap.\n"
            "Chat veya sesli yanitta kullanici adi veya baska kisilerin adini uydurma; "
            "bildirim gelmedikce kisi ismi soyleme.\n\n"
        )

        parts = [identity, time_ctx]
        if loc_ctx:
            parts.append(loc_ctx)
        if mem_str:
            parts.append(mem_str + "\n\n")
        parts.append(sys_p)

        return types.LiveConnectConfig(
            response_modalities=["AUDIO"],
            output_audio_transcription={},
            input_audio_transcription={},
            system_instruction="\n".join(parts),
            tools=[{"function_declarations": TOOL_DECLARATIONS}],
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(
                        voice_name=str(get_app_config_value("voice", "Aoede") or "Aoede")
                    )
                )
            ),
        )

    async def _execute_tool(self, fc) -> types.FunctionResponse:
        name = fc.name
        args = dict(fc.args or {})
        print(f"[MIRA] 🔧 {name} {args}")
        self.ui.set_state("THINKING")

        loop   = asyncio.get_event_loop()
        result = "Tamam."
        had_exception = False

        try:
            if name == "save_memory":
                cat = args.get("category", "notes")
                key = args.get("key", "")
                val = args.get("value", "")
                if key and val:
                    update_memory({cat: {key: {"value": val}}})
                    print(f"[Memory] 💾 {cat}/{key} = {val}")
                result = "ok"

            elif name == "delete_memory":
                result = delete_memory(
                    args.get("category", ""),
                    args.get("key", ""),
                    args.get("match_text", ""),
                )

            elif name == "open_app":
                r = await loop.run_in_executor(
                    None, lambda: open_app(args.get("app_name", "")))
                result = r or f"{args.get('app_name')} açıldı."

            elif name == "close_app":
                r = await loop.run_in_executor(
                    None,
                    lambda: close_app(
                        args.get("app_name", ""),
                        bool(args.get("force", False)),
                    ),
                )
                result = r or f"{args.get('app_name')} kapatıldı."

            elif name == "sys_info":
                self._focus_ui_section_for_tool(name, args)
                r = await loop.run_in_executor(
                    None, lambda: sys_info(args.get("query", "all")))
                result = r or "Bilgi alındı."

            elif name == "get_weather":
                self._focus_ui_section_for_tool(name, args)
                r = await loop.run_in_executor(
                    None, lambda: get_weather_summary(args.get("location") or None))
                result = r or "Hava durumu bilgisi alindi."

            elif name == "get_calendar_events":
                r = await loop.run_in_executor(
                    None,
                    lambda: get_calendar_events(
                        args.get("query", "today"),
                        int(args.get("limit", 6) or 6),
                    ),
                )
                result = r or "Takvim bilgisi alindi."

            elif name == "add_calendar_event":
                r = await loop.run_in_executor(
                    None,
                    lambda: add_calendar_event(
                        args.get("title", ""),
                        args.get("start_iso", ""),
                        args.get("end_iso", ""),
                        args.get("notes", ""),
                        args.get("location", ""),
                        args.get("calendar_name", ""),
                        bool(args.get("all_day", False)),
                    ),
                )
                result = r or "Takvim etkinligi eklendi."

            elif name == "delete_calendar_event":
                r = await loop.run_in_executor(
                    None,
                    lambda: delete_calendar_event(
                        args.get("title", ""),
                        args.get("start_iso", ""),
                        args.get("calendar_name", ""),
                        bool(args.get("delete_all_matches", False)),
                    ),
                )
                result = r or "Takvim etkinligi silindi."

            elif name == "get_reminders":
                r = await loop.run_in_executor(
                    None,
                    lambda: get_reminders(
                        args.get("query", "upcoming"),
                        int(args.get("limit", 8) or 8),
                        args.get("list_name", ""),
                    ),
                )
                result = r or "Animsatici bilgisi alindi."

            elif name == "add_reminder":
                r = await loop.run_in_executor(
                    None,
                    lambda: add_reminder(
                        args.get("title", ""),
                        args.get("due_iso", ""),
                        args.get("notes", ""),
                        args.get("list_name", ""),
                        args.get("priority", ""),
                        bool(args.get("all_day", False)),
                    ),
                )
                result = r or "Animsatici eklendi."

            elif name == "browser_control":
                r = await loop.run_in_executor(
                    None, lambda: browser_control(
                        args.get("action"),
                        args.get("url"),
                        args.get("query")
                    ))
                result = r or "Tamam."

            elif name == "shell_run":
                r = await loop.run_in_executor(
                    None, lambda: shell_run(args.get("command", "")))
                result = r or "Komut çalıştırıldı."

            elif name == "play_media":
                r = await loop.run_in_executor(
                    None,
                    lambda: play_media(
                        args.get("query", ""),
                        args.get("provider", "auto"),
                        bool(args.get("autoplay", True)),
                    ),
                )
                result = r or "Medya oynatma başlatıldı."

            elif name == "get_youtube_channel_report":
                r = await loop.run_in_executor(
                    None,
                    lambda: get_youtube_channel_report(
                        args.get("query", "overview"),
                        args.get("handle", ""),
                        int(args.get("video_limit", 6) or 6),
                    ),
                )
                result = r or "YouTube kanal raporu alindi."

            elif name == "analyze_screen":
                r = await loop.run_in_executor(
                    None,
                    lambda: analyze_screen(
                        args.get("query", "Ekranda ne var?"),
                        args.get("target", "active_window"),
                    ),
                )
                result = r or "Ekran analizi tamamlandi."

            elif name == "send_whatsapp_message":
                r = await loop.run_in_executor(
                    None,
                    lambda: send_whatsapp_message(
                        args.get("message", ""),
                        args.get("phone_number", ""),
                        args.get("recipient_name", ""),
                        bool(args.get("send_now", False)),
                        args.get("app_target", "auto"),
                    ),
                )
                result = r or "WhatsApp işlemi tamamlandı."

            elif name == "get_whatsapp_inbox":
                r = await loop.run_in_executor(
                    None,
                    lambda: get_whatsapp_inbox(
                        int(args.get("limit", 10) or 10),
                        int(args.get("within_minutes", 180) or 180),
                    ),
                )
                result = r or "WhatsApp gelen mesaj bilgisi alinamadi."

            elif name == "save_whatsapp_contact":
                r = await loop.run_in_executor(
                    None,
                    lambda: save_whatsapp_contact(
                        args.get("display_name", ""),
                        args.get("phone_number", ""),
                        args.get("aliases", ""),
                    ),
                )
                result = r or "WhatsApp kişisi kaydedildi."

            elif name == "whatsapp_voice_call":
                r = await loop.run_in_executor(
                    None,
                    lambda: whatsapp_voice_call(
                        args.get("recipient_name", ""),
                        args.get("phone_number", ""),
                    ),
                )
                result = r or "Sesli arama tamamlandi."

            elif name == "whatsapp_video_call":
                r = await loop.run_in_executor(
                    None,
                    lambda: whatsapp_video_call(
                        args.get("recipient_name", ""),
                        args.get("phone_number", ""),
                    ),
                )
                result = r or "Goruntulu arama tamamlandi."

            elif name == "open_camera":
                result = await loop.run_in_executor(
                    None,
                    lambda: _run_on_ui_thread(self.ui, self.ui.open_camera),
                )

            elif name == "close_camera":
                result = await loop.run_in_executor(
                    None,
                    lambda: _run_on_ui_thread(self.ui, self.ui.close_camera),
                )

            elif name == "open_desktop_hud":
                result = await loop.run_in_executor(
                    None,
                    lambda: _run_on_ui_thread(self.ui, self.ui.open_desktop_hud),
                )

            elif name == "close_desktop_hud":
                result = await loop.run_in_executor(
                    None,
                    lambda: _run_on_ui_thread(self.ui, self.ui.close_desktop_hud),
                )

            else:
                result = f"Bilinmeyen araç: {name}"

        except Exception as e:
            result = f"Hata: {e}"
            had_exception = True
            traceback.print_exc()
            self.speak_error(name, e)

        tool_failed = self._result_looks_like_error(result)
        if tool_failed:
            if not had_exception:
                self.ui.set_state("ERROR")
        elif self._should_play_success_sfx(name, args, result):
            with self._speaking_lock:
                if not self._is_speaking:
                    self.ui.play_success_sfx()

        if not tool_failed and not self.ui.muted:
            self.ui.set_state("LISTENING")

        print(f"[MIRA] 📤 {name} → {str(result)[:80]}")
        return types.FunctionResponse(
            id=fc.id, name=name,
            response={"result": result}
        )

    async def _send_realtime(self):
        while True:
            msg = await self.out_queue.get()
            await self.session.send_realtime_input(media=msg)

    async def _listen_audio(self):
        print("[MIRA] 🎤 Mikrofon başladı")
        stream = await asyncio.to_thread(
            pya.open,
            format=FORMAT, channels=CHANNELS,
            rate=SEND_SAMPLE_RATE, input=True,
            frames_per_buffer=CHUNK_SIZE,
        )
        try:
            while True:
                data = await asyncio.to_thread(
                    stream.read, CHUNK_SIZE, exception_on_overflow=False)
                with self._speaking_lock:
                    mira_speaking = self._is_speaking
                if not mira_speaking and not self.ui.muted and not self._paused:
                    await self.out_queue.put({"data": data, "mime_type": "audio/pcm"})
        except Exception as e:
            print(f"[MIRA] ❌ Mikrofon: {e}")
            raise
        finally:
            stream.close()

    async def _receive_audio(self):
        print("[MIRA] 👂 Alım başladı")
        out_buf, in_buf = [], []
        output_noise = False
        output_noise_samples = []
        try:
            while True:
                async for response in self.session.receive():
                    if response.data:
                        self.audio_in_queue.put_nowait(response.data)

                    if response.server_content:
                        sc = response.server_content

                        if sc.output_transcription and sc.output_transcription.text:
                            self.set_speaking(True)
                            raw_txt = sc.output_transcription.text.strip()
                            if raw_txt:
                                txt, had_noise = self._clean_transcript_text(raw_txt)
                                if had_noise:
                                    output_noise = True
                                    if len(output_noise_samples) < 4:
                                        output_noise_samples.append(raw_txt)
                                if txt:
                                    out_buf.append(txt)

                        if sc.input_transcription and sc.input_transcription.text:
                            txt = sc.input_transcription.text.strip()
                            if txt:
                                in_buf.append(txt)
                                self.ui.mark_user_activity(True)

                        if sc.turn_complete:
                            # Sentinel: ses kuyruğundaki tüm chunk'lar çalındıktan
                            # sonra SPEAKING → LISTENING geçişi yapılsın.
                            self.audio_in_queue.put_nowait(None)

                            full_in = " ".join(in_buf).strip()
                            if full_in:
                                self.ui.write_log(f"Siz: {full_in}")
                            in_buf = []

                            full_out = " ".join(out_buf).strip()
                            if full_out:
                                self.ui.write_log(f"{get_assistant_display_name()}: {full_out}")
                                if output_noise_samples:
                                    self.ui.write_debug(
                                        "Kısmen filtrelenen ses transcripti: " + " | ".join(output_noise_samples),
                                        level="WARN",
                                    )
                            elif output_noise:
                                self.ui.write_log("ERR: MIRA sesli yanıtını çözümlerken bir hata oluştu.")
                                if output_noise_samples:
                                    self.ui.write_debug(
                                        "Filtrelenen ham transcript: " + " | ".join(output_noise_samples),
                                        level="WARN",
                                    )
                                self.ui.set_state("ERROR")
                            out_buf = []
                            output_noise = False
                            output_noise_samples = []

                    if response.tool_call:
                        fn_responses = []
                        for fc in response.tool_call.function_calls:
                            print(f"[MIRA] 📞 {fc.name}")
                            fr = await self._execute_tool(fc)
                            fn_responses.append(fr)
                        await self.session.send_tool_response(
                            function_responses=fn_responses)

        except Exception as e:
            print(f"[MIRA] ❌ Alım: {e}")
            traceback.print_exc()
            raise

    async def _watch_reconnect_signal(self):
        while True:
            await asyncio.sleep(0.45)
            current = str(get_app_config_value("voice", "Aoede") or "Aoede")
            if self._reconnect_requested or (
                self._connected_voice and current != self._connected_voice
            ):
                self._reconnect_requested = False
                raise ReconnectRequested()

    async def _play_audio(self):
        print("[MIRA] 🔊 Ses çalma başladı")
        stream = await asyncio.to_thread(
            pya.open,
            format=FORMAT,
            channels=CHANNELS,
            rate=RECV_SAMPLE_RATE,
            output=True,
            frames_per_buffer=OUTPUT_FRAMES_PER_BUFFER,
        )
        writer = PcmPlaybackWriter(stream)
        self._audio_writer = writer
        try:
            while True:
                chunk = await self.audio_in_queue.get()
                if chunk is None:
                    await asyncio.to_thread(writer.end_turn)
                    self.set_speaking(False)
                    continue
                if not self._is_speaking:
                    self.set_speaking(True)
                await asyncio.to_thread(writer.feed, chunk)
        except Exception as e:
            print(f"[MIRA] ❌ Ses: {e}")
            raise
        finally:
            self._audio_writer = None
            self.set_speaking(False)
            try:
                writer.clear()
            except Exception:
                pass
            stream.close()

    async def run(self):
        client = genai.Client(
            api_key=get_api_key(),
            http_options={"api_version": "v1alpha"}
        )

        while True:
            # Duraklatılmışsa bağlanma, bekle
            if self._paused:
                await asyncio.sleep(1)
                continue

            try:
                print("[MIRA] 🔌 Bağlanıyor...")
                self.ui.set_state("THINKING")
                config = self._build_config()
                self._connected_voice = str(
                    get_app_config_value("voice", "Aoede") or "Aoede"
                )

                async with (
                    client.aio.live.connect(model=LIVE_MODEL, config=config) as session,
                    asyncio.TaskGroup() as tg,
                ):
                    self.session        = session
                    self._loop          = asyncio.get_event_loop()
                    self.audio_in_queue = asyncio.Queue()
                    self.out_queue      = asyncio.Queue(maxsize=10)
                    self._reconnect_requested = False

                    print("[MIRA] ✅ Bağlandı.")
                    self.ui.set_state("LISTENING")
                    self.ui.write_log(
                        f"SYS: {get_assistant_display_name()} hazir. "
                        f"'{get_assistant_speech_name()}' veya 'Merhaba' de."
                    )
                    self.flush_pending_alerts()
                    self._send_identity_bootstrap()

                    tg.create_task(self._send_realtime())
                    tg.create_task(self._listen_audio())
                    tg.create_task(self._receive_audio())
                    tg.create_task(self._play_audio())
                    tg.create_task(self._watch_reconnect_signal())

            except ReconnectRequested:
                print("[MIRA] 🔄 Ses/konfig — yeniden bağlanıyor...")
                self.set_speaking(False)
                await asyncio.sleep(0.4)
                continue
            except Exception as e:
                print(f"[MIRA] ⚠️ {e}")
                traceback.print_exc()
                self.set_speaking(False)
                self.ui.write_log(f"ERR: MIRA baglantisi kesildi veya internete ulasilamiyor — {e}")
                self.ui.set_state("ERROR")
                print("[MIRA] 🔄 3 saniyede yeniden bağlanıyor...")
                await asyncio.sleep(3)


def _enqueue_alert(item: tuple[str, ...]):
    with _PENDING_LOCK:
        if len(_PENDING_ALERTS) > 24:
            _PENDING_ALERTS.pop(0)
        _PENDING_ALERTS.append(item)


def main():
    if os.environ.get("TERM_PROGRAM") == "vscode":
        print("[MIRA] VS Code icinden baslatildi.")

    if os.environ.get("MIRA_DEBUG", "").strip() in ("1", "true", "yes"):
        try:
            from services.hand_control import log_startup_diagnostics
            from services.mira_camera import log_camera_startup

            log_startup_diagnostics()
            log_camera_startup()
        except Exception as exc:
            print(f"[MIRA] Diagnostik hatasi: {exc}")
            traceback.print_exc()

    ui = MiraUI()
    mira_ref: dict[str, MiraLive | None] = {"live": None}

    def on_whatsapp_incoming(sender: str, preview: str):
        live = mira_ref.get("live")
        if live and live.session:
            live.notify_whatsapp_incoming(sender, preview)
        else:
            ui.announce_whatsapp_incoming(sender, preview)
            _enqueue_alert(("whatsapp", sender, preview))

    def on_generic_notification(app: str, title: str, body: str):
        live = mira_ref.get("live")
        if live and live.session:
            live.notify_system_notification(app, title, body)
        else:
            ui.announce_notification(app, title, body)
            _enqueue_alert(("generic", app, title, body))

    def on_notification_status(message: str):
        if message:
            ui.root.after(0, lambda m=message: ui.write_log(f"SYS: {m}"))

    start_notification_hub(
        on_whatsapp=on_whatsapp_incoming,
        on_generic=on_generic_notification,
        on_status=on_notification_status,
    )

    def runner():
        ui.wait_for_api_key()
        mira = MiraLive(ui)
        mira_ref["live"] = mira
        try:
            asyncio.run(mira.run())
        except KeyboardInterrupt:
            print("\n🔴 Kapatılıyor...")

    threading.Thread(target=runner, daemon=True).start()

    wake_listener = WakeGestureListener(on_wake=ui.wake_up)
    wake_listener.start()

    ui.root.mainloop()


if __name__ == "__main__":
    main()
