"""MIRA Windows — personal voice assistant UI."""

import os, time, math, random, threading
import subprocess
import tkinter as tk
from collections import deque
from pathlib import Path
import psutil
from PIL import Image, ImageDraw, ImageTk

from app_config import (
    get_app_config_value,
    get_assistant_display_name,
    get_assistant_speech_name,
    get_owner_profile,
    has_gemini_api_key,
    load_app_config,
    needs_assistant_onboarding,
    save_app_config,
    try_set_assistant_name,
)
from actions.weather import get_weather_summary
from services.user_location import get_user_city

BASE_DIR = Path(__file__).resolve().parent

HUD_SUBTITLE = "Personal Voice Assistant"

# ── MIRA HUD paleti ─────────────────────────────────────────────────────────
C_BG        = "#05070d"
TRANSPARENT_KEY = "#010102"  # Windows seffaf pencere rengi
C_BG_PANEL  = "#0b1019"
C_BG_CHAT   = "#090d14"
C_PRI       = "#00d4ff"
C_ARC       = "#5ce9ff"
C_IRON_RED  = "#e62429"
C_IRON_DIM  = "#6e2834"
C_ORG       = "#ff7a2f"
C_ORG2      = "#ffc766"
C_MID       = "#3a4d6a"
C_DIM       = "#1a2438"
C_DIMMER    = "#070a10"
C_TEXT      = "#d4ecff"
C_TEXT_DIM  = "#8aa8c4"
C_PANEL     = "#0d121c"
C_GREEN     = "#42f0a8"
C_RED       = "#ff4d5a"
C_MUTED     = "#5a3540"
C_BLUE      = "#6ec0ff"
C_GOLD      = "#f7d060"
C_GOLD_DIM  = "#b89a3a"
C_CHAT_USER = "#101c2c"
C_CHAT_AI   = "#0c1828"
C_CHAT_SYS  = "#12100a"
C_CHAT_ERR  = "#241018"

# Orb durum renkleri — arc reactor / suit HUD
ORB_COLORS = {
    "LISTENING":    (0, 212, 255),
    "SPEAKING":     (245, 197, 66),
    "THINKING":     (255, 120, 40),
    "MUTED":        (140, 50, 60),
    "PAUSED":       (45, 55, 75),
    "ERROR":        (255, 45, 55),
    "INITIALISING": (230, 55, 45),
}

# ── Boyutlar ─────────────────────────────────────────────────────────────────
W_TARGET = 2200
H_TARGET = 1320
LEFT_W_T = 340
RIGHT_W_T = 460
HDR_H    = 78
FOOTER_H = 28
INPUT_H  = 40
CONTROL_H = 150

# Gemini Live on-kayitli sesler — qadin tonlar onde
VOICES = ["Aoede", "Kore", "Leda", "Zephyr", "Puck", "Charon", "Fenrir", "Orus"]
VOICE_HINTS = {
    "Aoede": "Qadin · yumşaq, havali (default)",
    "Kore": "Qadin · daha möhkəm və ciddi",
    "Leda": "Qadin · daha gənc və canlı",
    "Zephyr": "Qadin · parlaq, enerjili",
    "Puck": "Neytral / gənc",
    "Charon": "Kişi · dərin",
    "Fenrir": "Kişi · güclü",
    "Orus": "Kişi · sakit",
}

# ── Font sistemi ─────────────────────────────────────────────────────────────
# Grift fontu kullanıcının sisteminde yüklü. Basliklarda daha sert bir vurgu
# icin ayri extra bold aile adini kullaniyoruz.
FONT_BODY_FAMILY = "Grift"
FONT_DISPLAY_FAMILY = "Grift Extra Bold"
_FONT_FALLBACK_BODY = ("Segoe UI", "Tahoma", "Arial")
_FONT_FALLBACK_DISPLAY = ("Segoe UI Semibold", "Segoe UI", "Tahoma")


def _pick_font(primary: str, fallbacks: tuple[str, ...], size: int, weight: str = ""):
    families = (primary,) + fallbacks
    if weight:
        return (f"{{{','.join(families)}}}", size, weight)
    return (f"{{{','.join(families)}}}", size)


def font_body(size: int):
    return _pick_font(FONT_BODY_FAMILY, _FONT_FALLBACK_BODY, size)


def font_body_bold(size: int):
    return _pick_font(FONT_BODY_FAMILY, _FONT_FALLBACK_BODY, size, "bold")


def font_display(size: int):
    return _pick_font(FONT_DISPLAY_FAMILY, _FONT_FALLBACK_DISPLAY, size)


STATE_HEX_COLORS = {
    "LISTENING": C_ARC,
    "SPEAKING": C_GOLD,
    "THINKING": C_ORG,
    "INITIALISING": C_IRON_RED,
    "ERROR": C_RED,
}


# ── SoundManager ─────────────────────────────────────────────────────────────
import subprocess as _sp

def _resolve_sfx_dir() -> Path:
    return BASE_DIR / "SFX"


_SFX_DIR = _resolve_sfx_dir()
_HUD_FILE = _SFX_DIR / "HUD.mp3"
_START_FILE = _SFX_DIR / "Start.mp3"
_THINK_FILE = _SFX_DIR / "Think.mp3"
_DONE_FILE = _SFX_DIR / "Done.mp3"
_ERROR_FILE = _SFX_DIR / "Error.mp3"


class SoundManager:
    def __init__(self):
        self._enabled = True
        self._voice_active = False
        self._ambient_proc = None
        self._volume = 0.20
        self._ambient_stop = None
        self._ambient_thread = None
        self._foreground_proc = None
        self._foreground_stop = None
        self._foreground_thread = None
        self._foreground_tag = ""
        self._all_sound_procs = set()
        self._lock = threading.RLock()

    @staticmethod
    def _terminate_process(proc):
        if not proc:
            return
        if proc.poll() is not None:
            return
        try:
            proc.terminate()
        except Exception:
            pass
        try:
            proc.wait(timeout=0.6)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=0.3)
            except Exception:
                pass

    def _start_sound_proc(self, path: Path, volume: float):
        # Windows: use PowerShell to play MP3 asynchronously
        vol_pct = max(0, min(100, int(volume * 100)))
        script = (
            f"Add-Type -AssemblyName presentationCore; "
            f"$p = New-Object System.Windows.Media.MediaPlayer; "
            f"$p.Open([System.Uri]'{str(path).replace(chr(92), '/')}'); "
            f"$p.Volume = {vol_pct/100:.2f}; "
            f"$p.Play(); "
            f"Start-Sleep -Seconds 12"
        )
        proc = _sp.Popen(
            ["powershell", "-WindowStyle", "Hidden", "-Command", script],
            stdout=_sp.DEVNULL,
            stderr=_sp.DEVNULL,
        )
        with self._lock:
            self._all_sound_procs.add(proc)
        return proc

    def _forget_process(self, proc):
        if not proc:
            return
        with self._lock:
            self._all_sound_procs.discard(proc)

    def start_ambient(self):
        if not _HUD_FILE.exists():
            return
        with self._lock:
            if not self._enabled:
                return
            if self._foreground_proc and self._foreground_proc.poll() is None:
                return
            if self._ambient_thread and self._ambient_thread.is_alive():
                return
            stop_event = threading.Event()
            worker = threading.Thread(
                target=self._loop_ambient,
                args=(stop_event,),
                daemon=True,
            )
            self._ambient_stop = stop_event
            self._ambient_thread = worker
        worker.start()

    def _loop_ambient(self, stop_event: threading.Event):
        while not stop_event.is_set():
            with self._lock:
                if not self._enabled or self._ambient_stop is not stop_event:
                    break
                volume = self._volume
            try:
                proc = self._start_sound_proc(_HUD_FILE, volume)
            except Exception:
                break

            with self._lock:
                if self._ambient_stop is not stop_event or not self._enabled:
                    self._terminate_process(proc)
                    self._forget_process(proc)
                    break
                self._ambient_proc = proc

            while proc.poll() is None and not stop_event.wait(0.2):
                pass

            if stop_event.is_set():
                self._terminate_process(proc)

            with self._lock:
                if self._ambient_proc is proc:
                    self._ambient_proc = None
            if proc.poll() is not None:
                self._forget_process(proc)

            if stop_event.is_set():
                break
            time.sleep(0.2)

        with self._lock:
            if self._ambient_stop is stop_event:
                self._ambient_stop = None
            if self._ambient_thread and self._ambient_thread.ident == threading.get_ident():
                self._ambient_thread = None

    def _stop_ambient(self):
        with self._lock:
            stop_event = self._ambient_stop
            proc = self._ambient_proc
            self._ambient_stop = None
            self._ambient_thread = None
            self._ambient_proc = None
        if stop_event:
            stop_event.set()
        self._terminate_process(proc)
        self._forget_process(proc)

    def _stop_foreground(self):
        with self._lock:
            stop_event = self._foreground_stop
            proc = self._foreground_proc
            self._foreground_stop = None
            self._foreground_thread = None
            self._foreground_proc = None
            self._foreground_tag = ""
        if stop_event:
            stop_event.set()
        self._terminate_process(proc)
        self._forget_process(proc)

    def _play_foreground(
        self,
        path: Path,
        tag: str,
        loop: bool = False,
        volume_factor: float = 1.0,
        pause_ambient: bool = True,
    ):
        if not path.exists():
            return
        with self._lock:
            if not self._enabled:
                return
            if loop and self._foreground_tag == tag and self._foreground_thread and self._foreground_thread.is_alive():
                return
            base_volume = self._volume
        if pause_ambient:
            self._stop_ambient()
        self._stop_foreground()

        stop_event = threading.Event()
        worker = threading.Thread(
            target=self._foreground_worker,
            args=(
                path,
                tag,
                stop_event,
                loop,
                max(0.0, min(1.0, base_volume * volume_factor)),
                pause_ambient,
            ),
            daemon=True,
        )
        with self._lock:
            self._foreground_stop = stop_event
            self._foreground_thread = worker
            self._foreground_tag = tag
        worker.start()

    def _foreground_worker(
        self,
        path: Path,
        tag: str,
        stop_event: threading.Event,
        loop: bool,
        volume: float,
        resume_ambient: bool,
    ):
        while not stop_event.is_set():
            try:
                proc = self._start_sound_proc(path, volume)
            except Exception:
                break

            with self._lock:
                if self._foreground_stop is not stop_event or not self._enabled:
                    self._terminate_process(proc)
                    self._forget_process(proc)
                    break
                self._foreground_proc = proc

            while proc.poll() is None and not stop_event.wait(0.12):
                pass

            if stop_event.is_set():
                self._terminate_process(proc)

            with self._lock:
                if self._foreground_proc is proc:
                    self._foreground_proc = None
            if proc.poll() is not None:
                self._forget_process(proc)

            if not loop or stop_event.is_set():
                break
            time.sleep(0.08)

        with self._lock:
            if self._foreground_stop is stop_event:
                self._foreground_stop = None
                self._foreground_thread = None
                self._foreground_tag = ""
            should_restart = resume_ambient and self._enabled and self._foreground_stop is None
        if should_restart:
            self.start_ambient()

    def set_voice_active(self, active: bool):
        """MIRA konusurken SFX catismasini onle."""
        self._voice_active = bool(active)
        if active:
            self.stop_thinking()

    def play_startup(self):
        self._play_foreground(_START_FILE, tag="start", loop=False, volume_factor=0.95)

    def play_success(self):
        if self._voice_active:
            return
        self._play_foreground(
            _DONE_FILE,
            tag="done",
            loop=False,
            volume_factor=0.68,
            pause_ambient=False,
        )

    def play_error(self):
        if self._voice_active:
            return
        self._play_foreground(_ERROR_FILE, tag="error", loop=False, volume_factor=0.95)

    def start_thinking(self):
        if self._voice_active:
            return
        self._play_foreground(
            _THINK_FILE,
            tag="think",
            loop=True,
            volume_factor=0.82,
            pause_ambient=False,
        )

    def stop_thinking(self):
        with self._lock:
            is_thinking = self._foreground_tag == "think"
        if is_thinking:
            self._stop_foreground()

    def toggle(self) -> bool:
        self.set_enabled(not self._enabled)
        return self._enabled

    def set_enabled(self, enabled: bool):
        enabled = bool(enabled)
        with self._lock:
            self._enabled = enabled
        if enabled:
            self.start_ambient()
        else:
            self._stop_ambient()
            self._stop_foreground()

    def set_volume(self, volume: float):
        with self._lock:
            self._volume = max(0.0, min(1.0, float(volume)))
            fg_tag = self._foreground_tag
            can_restart_ambient = self._enabled and not fg_tag
        if fg_tag == "think":
            self._stop_foreground()
            self.start_thinking()
        elif can_restart_ambient:
            self._stop_ambient()
            self.start_ambient()

    def stop_all(self):
        with self._lock:
            self._enabled = False
            ambient_stop = self._ambient_stop
            foreground_stop = self._foreground_stop
            procs = {
                proc
                for proc in (
                    self._ambient_proc,
                    self._foreground_proc,
                    *self._all_sound_procs,
                )
                if proc
            }
            self._ambient_stop = None
            self._ambient_thread = None
            self._ambient_proc = None
            self._foreground_stop = None
            self._foreground_thread = None
            self._foreground_proc = None
            self._foreground_tag = ""
            self._all_sound_procs.clear()
        if ambient_stop:
            ambient_stop.set()
        if foreground_stop:
            foreground_stop.set()
        for proc in procs:
            self._terminate_process(proc)

    def get_volume(self) -> float:
        return self._volume


# ─────────────────────────────────────────────────────────────────────────────

class MiraUI:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title(get_assistant_display_name())
        self.root.update_idletasks()

        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        self.W = max(640, int(sw))
        self.H = max(520, int(sh))
        _geo = f"{self.W}x{self.H}+0+0"
        self.root.geometry(_geo)
        self.root.minsize(640, 520)
        self.root.resizable(True, True)
        self.root.configure(bg=C_BG)
        self.root.attributes('-topmost', True)
        self.root.lift()
        self.root.focus_force()

        self._fullscreen = bool(get_app_config_value("ui_startup_fullscreen", True))
        if not self._fullscreen:
            margin_x = max(24, int(sw * 0.02))
            margin_y = max(40, int(sh * 0.04))
            self.W = max(640, sw - margin_x)
            self.H = max(520, sh - margin_y)
            _geo = f"{self.W}x{self.H}+{(sw-self.W)//2}+{max(0, (sh-self.H)//2 - 8)}"
            self.root.geometry(_geo)
            self._window_geometry = _geo
            self._normal_size = (self.W, self.H)
        else:
            self._window_geometry = f"{int(sw)}x{int(sh)}+0+0"
            self._normal_size = (int(sw), int(sh))

        self.root.after(3000, lambda: self.root.attributes('-topmost', False))

        self._set_layout_metrics(self.W, self.H)

        # ── State ────────────────────────────────────────────────────────────
        self.speaking        = False
        self.user_speaking   = False
        self.muted           = False
        self.paused          = False
        self.scale           = 1.0
        self.target_scale    = 1.0
        self.halo_a          = 55.0
        self.target_halo     = 55.0
        self.last_t          = time.time()
        self.tick            = 0
        self.rings_spin      = [0.0, 45.0, 90.0, 200.0]  # 4 ayrı halka
        self.pulse_r         = []
        self.status_blink    = True
        self._mira_state   = "INITIALISING"
        self._user_speaking_until = 0.0

        self._weather_card = {
            "city": get_user_city() or "Konum",
            "primary": "--",
            "details": ["Hava durumu yükleniyor..."],
        }
        self._panel_focus = ""
        self._panel_focus_until = 0.0
        self._brief_refresh_busy = False
        self._started_at = time.time()
        self._error_hold_until = 0.0
        self._settings_open = False
        self._settings_tab = "settings"
        self._debug_entries = deque(maxlen=160)
        self._startup_sfx_played = False
        self._settings_geometry = {
            "btn_x": 14,
            "btn_y": 12,
            "btn_w": 250,
            "btn_h": 46,
            "panel_x": 14,
            "panel_y": HDR_H + 10,
            "panel_w": 320,
            "panel_h": 348,
        }
        self.setup_frame = None
        self.api_entry = None
        self.youtube_api_entry = None
        self.youtube_handle_entry = None
        self.owner_name_entry = None
        self.owner_instagram_entry = None
        self.owner_youtube_entry = None

        # ── Callbacks ────────────────────────────────────────────────────────
        self.on_text_command = None
        self.on_pause_toggle = None
        self.on_stop_command = None
        self.on_voice_change = None
        self.on_assistant_rename = None
        self.on_effects_state_change = None

        # ── Voice ────────────────────────────────────────────────────────────
        self._current_voice = self._load_voice()

        # ── Sound ────────────────────────────────────────────────────────────
        self.sound = SoundManager()

        # ── Stats ────────────────────────────────────────────────────────────
        self._stats      = {'cpu': 0.0, 'ram': 0.0, 'disk': 0.0,
                            'battery': 100.0, 'net_up': 0.0, 'net_down': 0.0}
        self._cpu_hist   = [0.0] * 24
        self._last_net   = psutil.net_io_counters()
        self._last_net_t = time.time()
        self._wave_mira = [random.randint(4, 26) for _ in range(18)]
        self._wave_user   = [random.randint(2, 10) for _ in range(18)]

        # ── Typing ───────────────────────────────────────────────────────────
        self.typing_queue = deque()
        self.is_typing    = False

        # ── Partiküller (arka plan, az sayıda) ───────────────────────────────
        self.particles = [
            {
                'x':  random.uniform(0, self.W),
                'y':  random.uniform(0, self.H),
                'vx': random.uniform(-0.15, 0.15),
                'vy': random.uniform(-0.15, 0.15),
                'r':  random.uniform(0.5, 1.8),
                'a':  random.randint(15, 70),
            }
            for _ in range(14)
        ]

        self.orb_particles = [
            {
                'angle': random.uniform(0, math.tau),
                'orbit': random.uniform(0.06, 0.98),
                'speed': random.uniform(-0.030, 0.030),
                'size': random.uniform(0.8, 2.8),
                'phase': random.uniform(0, math.tau),
                'wobble': random.uniform(0.010, 0.040),
                'depth': random.uniform(0.30, 1.00),
            }
            for _ in range(72)
        ]
        self.orb_shell_particles = [
            {
                'angle': random.uniform(0, math.tau),
                'speed': random.uniform(-0.020, 0.020),
                'size': random.uniform(1.4, 3.8),
                'phase': random.uniform(0, math.tau),
                'glow': random.uniform(0.4, 1.0),
            }
            for _ in range(48)
        ]

        # ── Canvas ───────────────────────────────────────────────────────────
        self.bg = tk.Canvas(self.root, width=self.W, height=self.H,
                            bg=C_BG, highlightthickness=0)
        self.bg.place(x=0, y=0)

        # ── Log ──────────────────────────────────────────────────────────────
        self.log_frame = tk.Frame(self.root, bg=C_BG_CHAT,
                                  highlightbackground=C_DIM,
                                  highlightthickness=1)
        self.log_frame.place(x=self.CHAT_X, y=self.CHAT_Y,
                             width=self.CHAT_W, height=self.CHAT_H)
        self.log_text = tk.Text(
            self.log_frame, fg=C_TEXT, bg=C_BG_CHAT,
            insertbackground=C_ARC, borderwidth=0,
            wrap="word", font=font_body(13), padx=14, pady=12,
            spacing1=2, spacing2=4, spacing3=8)
        self.log_text.pack(fill="both", expand=True)
        self.log_text.configure(state="disabled")
        for tag, fg, bg in (
            ("you", "#e8f6ff", C_CHAT_USER),
            ("ai", C_ARC, C_CHAT_AI),
            ("sys", C_GOLD_DIM, C_CHAT_SYS),
            ("err", "#ff9aa8", C_CHAT_ERR),
        ):
            self.log_text.tag_config(
                tag, foreground=fg, background=bg,
                lmargin1=10, lmargin2=10, rmargin=10,
                spacing1=6, spacing3=10,
            )
        self.log_text.tag_config("you_lbl", foreground=C_TEXT_DIM, font=font_body_bold(10))
        self.log_text.tag_config("ai_lbl", foreground=C_ARC, font=font_body_bold(10))
        self.log_text.tag_config("sys_lbl", foreground=C_GOLD, font=font_body_bold(10))

        self._build_input_bar(self.CHAT_W)
        self._build_mute_button()
        self._build_pause_button()
        self._build_minimize_button()
        self._build_shutdown_button()
        self._build_settings_panel()
        self._build_assistant_name_settings(self._settings_body)
        self._build_voice_selector(self._settings_body)
        self._build_sfx_button(self._settings_body)
        self._build_api_button(self._settings_body)
        self._build_fx_slider(self._settings_body)
        self._layout_settings_controls()

        self._camera_device = int(get_app_config_value("camera_device_index", 0) or 0)
        self._camera = None
        self._camera_active = False
        self._camera_loading = False   # kamera aciliyor, henuz kare yok
        self._camera_photo = None
        self._pip_photo = None

        self._desktop_hud_active = False
        self._click_through = False
        self._hand_controller = None
        self._desktop_saved: dict = {}
        self._chat_panel_hidden = False
        self._pip_win = None
        self._pip_label = None
        self._pip_badge_lbl = None
        self._gesture_win = None
        self._gesture_live_lbl = None
        self._desktop_bar_win = None
        self._preview_hand = None
        self._camera_load_t0 = 0.0
        self._camera_prewarm_started = False

        self._place_layout_widgets()

        if self._fullscreen:
            self._enter_fullscreen()
        else:
            self._resize_surface(self.W, self.H)

        # Orb tıklama = pause/resume
        self.bg.bind("<Button-1>", self._on_canvas_click)

        self.root.bind("<F4>",        lambda e: self._toggle_mute())
        self.root.bind("<Control-m>", lambda e: self._toggle_mute())
        self.root.bind("<Escape>",    self._on_escape_key)
        self.root.bind("<F5>",        lambda e: self._toggle_pause())
        self.root.bind("<F11>",       lambda e: self._toggle_fullscreen())
        self.root.bind("<Control-f>", lambda e: self._toggle_fullscreen())
        self.root.bind("<F12>",       lambda e: self._minimize_window())
        self.root.bind("<F6>",        lambda e: self.toggle_camera())
        self.root.bind("<F7>",        lambda e: self.toggle_desktop_hud())
        self.root.bind("<F8>",        lambda e: self._toggle_click_through())

        if needs_assistant_onboarding():
            self._show_assistant_onboarding()
        self._api_key_ready = has_gemini_api_key()
        if not self._api_key_ready:
            self._show_setup_ui()

        self._effects_active = None
        self._sync_sound_state()
        self.root.after(180, self._play_startup_sfx_once)
        self._kick_brief_refresh()
        self._build_social_bar()
        self._animate()
        self.root.protocol("WM_DELETE_WINDOW", self._shutdown)
        if get_app_config_value("camera_prewarm", True):
            self.root.after(600, self._prewarm_camera_and_hand)
        if get_app_config_value("camera_on_startup"):
            self.root.after(1600, self.open_camera)

    def _force_startup_size(self):
        if self._fullscreen:
            self._enter_fullscreen()
            return
        self.root.geometry(self._window_geometry)
        self._resize_surface(*self._normal_size)
        self.root.update_idletasks()

    def _system_name(self) -> str:
        return get_assistant_display_name()

    def _model_badge(self) -> str:
        return f"{get_assistant_display_name()} HUD · Windows"

    def _show_assistant_onboarding(self):
        """Ilk acilista asistan adi secimi."""
        win = tk.Toplevel(self.root)
        win.title("Asistan adi")
        win.configure(bg="#080a12")
        win.attributes("-topmost", True)
        win.grab_set()
        win.transient(self.root)
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        ww, wh = 480, 320
        win.geometry(f"{ww}x{wh}+{(sw-ww)//2}+{(sh-wh)//2}")

        tk.Label(
            win, text="Asistaninizin adi ne olsun?",
            fg=C_TEXT, bg="#080a12", font=font_display(16),
        ).pack(pady=(24, 8))
        tk.Label(
            win, text="Mira, Jarvis veya ozel bir ad yazin.\nBu isimle konusacak.",
            fg=C_TEXT_DIM, bg="#080a12", font=font_body(10),
        ).pack(pady=(0, 12))

        entry = tk.Entry(
            win, width=36, fg=C_TEXT, bg="#0c1018",
            insertbackground=C_TEXT, font=font_body(14), borderwidth=0,
        )
        entry.pack(ipady=6, pady=8)
        entry.focus_set()

        preset = tk.Frame(win, bg="#080a12")
        preset.pack(pady=6)

        def pick(name: str):
            entry.delete(0, tk.END)
            entry.insert(0, name)

        for label in ("Mira", "Jarvis"):
            tk.Button(
                preset, text=label, command=lambda n=label: pick(n),
                bg=C_BG_PANEL, fg=C_ARC, font=font_body_bold(11),
                borderwidth=0, padx=14, pady=6,
            ).pack(side="left", padx=6)

        err_lbl = tk.Label(win, text="", fg=C_RED, bg="#080a12", font=font_body(9))
        err_lbl.pack()

        def save_name():
            name = entry.get().strip()
            if not name:
                err_lbl.config(text="Lutfen bir ad girin.")
                return
            ok, err = try_set_assistant_name(name)
            if not ok:
                err_lbl.config(text=err)
                return
            self.root.title(get_assistant_display_name())
            if self.on_assistant_rename:
                threading.Thread(target=self.on_assistant_rename, daemon=True).start()
            win.grab_release()
            win.destroy()

        tk.Button(
            win, text="Baslat", command=save_name,
            bg=C_PRI, fg="#001018", font=font_body_bold(12),
            borderwidth=0, padx=28, pady=10,
        ).pack(pady=16)
        win.bind("<Return>", lambda _e: save_name())
        self.root.wait_window(win)

    def _enter_fullscreen(self):
        sw = int(self.root.winfo_screenwidth())
        sh = int(self.root.winfo_screenheight())
        self.root.attributes("-fullscreen", True)
        self.root.geometry(f"{sw}x{sh}+0+0")
        self._resize_surface(sw, sh)

    def _set_layout_metrics(self, width: int, height: int):
        self.W = int(width)
        self.H = int(height)
        self.LEFT_W = min(LEFT_W_T, int(self.W * 0.23))
        self.RIGHT_W = min(RIGHT_W_T, max(380, int(self.W * 0.28)))
        center_w = self.W - self.LEFT_W - self.RIGHT_W
        orb_area_h = self.H - HDR_H - CONTROL_H - FOOTER_H - 24
        self.FCX = self.LEFT_W + center_w // 2
        self.FCY = HDR_H + orb_area_h // 2 + 6
        self.FACE = min(int(orb_area_h * 0.90), int(center_w * 0.86), 860)

        self.CENTER_X0 = self.LEFT_W
        self.CENTER_X1 = self.W - self.RIGHT_W
        self.CTRL_X = self.LEFT_W + 18
        self.CTRL_Y = HDR_H + orb_area_h + 2
        self.CTRL_W = center_w - 36
        self.CHAT_PANEL_X = self.W - self.RIGHT_W + 8
        self.CHAT_PANEL_Y = HDR_H + 8
        self.CHAT_PANEL_W = self.RIGHT_W - 14
        self.CHAT_PANEL_H = self.H - HDR_H - FOOTER_H - 16
        self.CHAT_X = self.CHAT_PANEL_X + 10
        self.CHAT_Y = self.CHAT_PANEL_Y + 48
        self.CHAT_W = self.CHAT_PANEL_W - 20
        self.CHAT_H = self.CHAT_PANEL_H - 104
        self.CHAT_INPUT_Y = self.CHAT_PANEL_Y + self.CHAT_PANEL_H - INPUT_H - 12

    # ── Social bar (owner profile from config) ───────────────────────────────
    def _owner_profile(self) -> dict:
        return get_owner_profile()

    def _owner_footer_text(self) -> str:
        profile = self._owner_profile()
        name = profile.get("display_name", "User")
        if name:
            return f"{get_assistant_display_name()} · {name} · Windows"
        return f"{get_assistant_display_name()} · Windows"

    def _rebuild_social_bar(self):
        if hasattr(self, "_social_bar") and self._social_bar.winfo_exists():
            self._social_bar.destroy()
        self._build_social_bar()

    def _build_social_bar(self):
        profile = self._owner_profile()
        if not profile.get("show_social_bar", True):
            self._social_bar = tk.Frame(self.root, bg=C_BG)
            return

        ICON_SIZE = 28
        ICON_DIR = BASE_DIR / "Icon"
        display_name = str(profile.get("display_name", "") or "").strip()

        bar = tk.Frame(self.root, bg=C_BG)
        self._social_bar = bar
        bar.place(x=14, y=self.H - FOOTER_H - 52)

        def _open(url: str):
            import webbrowser
            return lambda e: webbrowser.open(url) if url else None

        def _load_icon(filename: str):
            try:
                img = Image.open(ICON_DIR / filename).convert("RGBA")
                img = img.resize((ICON_SIZE, ICON_SIZE), Image.LANCZOS)
                return ImageTk.PhotoImage(img)
            except Exception:
                return None

        instagram = str(profile.get("instagram_url", "") or "").strip()
        youtube = str(profile.get("youtube_url", "") or "").strip()
        subtitle = str(profile.get("subtitle", "") or "").strip()
        has_link = bool(instagram or youtube)

        if display_name:
            name_lines = display_name.split(" ", 1)
            name_text = display_name if len(name_lines) == 1 else f"{name_lines[0]}\n{name_lines[1]}"
            name_lbl = tk.Label(
                bar,
                text=name_text,
                fg="#3a8a82",
                bg=C_BG,
                font=font_display(14),
                cursor="hand2" if has_link else "arrow",
                justify="left",
            )
            name_lbl.pack(side="left", padx=(0, 10))
            if instagram:
                name_lbl.bind("<Button-1>", _open(instagram))
            elif youtube:
                name_lbl.bind("<Button-1>", _open(youtube))

        if subtitle:
            tk.Label(
                bar,
                text=subtitle,
                fg="#4f7b78",
                bg=C_BG,
                font=font_body(9),
                justify="left",
            ).pack(side="left", padx=(0, 8))

        if instagram:
            self._icon_ig = _load_icon("instagram-logo.png")
            if self._icon_ig:
                ig_lbl = tk.Label(bar, image=self._icon_ig, bg=C_BG, cursor="hand2")
                ig_lbl.pack(side="left", padx=4)
                ig_lbl.bind("<Button-1>", _open(instagram))

        if youtube:
            self._icon_yt = _load_icon("youtube-logo.png")
            if self._icon_yt:
                yt_lbl = tk.Label(bar, image=self._icon_yt, bg=C_BG, cursor="hand2")
                yt_lbl.pack(side="left", padx=4)
                yt_lbl.bind("<Button-1>", _open(youtube))

    # ── Voice ─────────────────────────────────────────────────────────────────
    def _load_voice(self) -> str:
        try:
            return str(load_app_config().get("voice", "Aoede") or "Aoede")
        except Exception:
            return "Aoede"

    # ── Shutdown button (sağ alt, büyük) ────────────────────────────────────
    def _build_minimize_button(self):
        BW, BH = 132, 36
        self._minimize_canvas = tk.Canvas(
            self.root, width=BW, height=BH,
            bg=C_BG, highlightthickness=0, cursor="hand2")
        self._minimize_canvas.bind("<Button-1>", lambda e: self._minimize_window())
        self._draw_minimize_button()

    def _draw_minimize_button(self):
        self._draw_hud_button(self._minimize_canvas, "KUCULT", C_TEXT_DIM, muted_fill="#0e1218")

    def _minimize_window(self):
        if self._fullscreen:
            self._fullscreen = False
            self.root.attributes("-fullscreen", False)
            self.root.geometry(self._window_geometry)
            self._resize_surface(*self._normal_size)
        self.root.iconify()

    def _build_shutdown_button(self):
        BW, BH = 132, 36
        self._shutdown_canvas = tk.Canvas(
            self.root, width=BW, height=BH,
            bg=C_BG, highlightthickness=0, cursor="hand2")
        self._shutdown_canvas.bind("<Button-1>", lambda e: self._shutdown())
        self._draw_shutdown_button()

    def _draw_shutdown_button(self):
        self._draw_hud_button(self._shutdown_canvas, "KAPAT", C_RED, muted_fill="#1a0c10")

    def _build_settings_panel(self):
        geo = self._settings_geometry
        self._settings_btn_canvas = tk.Canvas(
            self.root,
            width=geo["btn_w"],
            height=geo["btn_h"],
            bg=C_BG,
            highlightthickness=0,
            cursor="hand2",
        )
        self._settings_btn_canvas.place(x=geo["btn_x"], y=geo["btn_y"])
        self._settings_btn_canvas.bind("<Button-1>", lambda e: self._toggle_settings_panel())
        self._draw_settings_button()

        self._settings_panel = tk.Frame(
            self.root,
            bg="#0c0e16",
            highlightbackground=C_IRON_DIM,
            highlightthickness=1,
        )
        self._settings_panel.place_forget()

        self._settings_title = tk.Label(
            self._settings_panel,
            text="SETTINGS",
            fg=C_PRI,
            bg="#0c0e16",
            font=font_display(11),
        )
        self._settings_tab_settings = tk.Canvas(
            self._settings_panel,
            width=108,
            height=28,
            bg="#0c0e16",
            highlightthickness=0,
            cursor="hand2",
        )
        self._settings_tab_settings.bind("<Button-1>", lambda e: self._set_settings_tab("settings"))
        self._settings_tab_debug = tk.Canvas(
            self._settings_panel,
            width=96,
            height=28,
            bg="#0c0e16",
            highlightthickness=0,
            cursor="hand2",
        )
        self._settings_tab_debug.bind("<Button-1>", lambda e: self._set_settings_tab("debug"))
        self._settings_body = tk.Frame(self._settings_panel, bg="#0c0e16")
        self._debug_body = tk.Frame(self._settings_panel, bg="#0c0e16")
        self._settings_sfx_label = tk.Label(
            self._settings_body,
            text="SFX",
            fg=C_MID,
            bg="#0c0e16",
            font=font_body_bold(8),
        )
        self._settings_status_primary = tk.Label(
            self._settings_body,
            text="",
            fg=C_TEXT,
            bg="#0c0e16",
            font=font_body_bold(9),
            anchor="w",
            justify="left",
        )
        self._settings_status_secondary = tk.Label(
            self._settings_body,
            text="",
            fg=C_MID,
            bg="#0c0e16",
            font=font_body(9),
            anchor="w",
            justify="left",
        )
        self._debug_text = tk.Text(
            self._debug_body,
            fg=C_TEXT,
            bg="#020a0a",
            insertbackground=C_ARC,
            borderwidth=0,
            wrap="word",
            font=font_body(10),
            padx=10,
            pady=10,
            highlightthickness=1,
            highlightbackground=C_DIM,
        )
        self._debug_text.tag_config("info", foreground=C_TEXT)
        self._debug_text.tag_config("warn", foreground=C_GOLD)
        self._debug_text.tag_config("err", foreground=C_RED)
        self._debug_text.configure(state="disabled")
        self._draw_settings_tabs()
        self._render_debug_logs()
        self._refresh_settings_status()

    def _draw_settings_button(self):
        c = self._settings_btn_canvas
        bw = int(c["width"])
        bh = int(c["height"])
        c.delete("all")
        accent = C_GOLD if self._settings_open else C_MID
        inner = "#1a1520" if self._settings_open else "#0a0c12"
        c.create_rectangle(0, 0, bw, bh, fill=inner, outline="")
        bl = 9
        for bx, by, sx, sy in [(0, 0, 1, 1), (bw, 0, -1, 1), (0, bh, 1, -1), (bw, bh, -1, -1)]:
            c.create_line(bx, by, bx + sx * bl, by, fill=accent, width=2)
            c.create_line(bx, by, bx, by + sy * bl, fill=accent, width=2)
        c.create_text(14, 15, text="SYSTEM SETTINGS", fill=C_PRI, font=font_display(10), anchor="w")
        c.create_text(14, 33, text=self._model_badge(), fill="#4f7b78", font=font_body(9), anchor="w")
        c.create_text(bw - 14, bh // 2, text="▾" if self._settings_open else "▸",
                      fill=accent, font=font_display(14), anchor="e")

    def _toggle_settings_panel(self):
        self._settings_open = not self._settings_open
        self._draw_settings_button()
        self._place_layout_widgets()

    def _draw_settings_tabs(self):
        for key, canvas, label in (
            ("settings", self._settings_tab_settings, "SETTINGS"),
            ("debug", self._settings_tab_debug, "DEBUG"),
        ):
            active = self._settings_tab == key
            bw = int(canvas["width"])
            bh = int(canvas["height"])
            canvas.delete("all")
            outline = C_PRI if active else C_DIM
            fill = "#1a2030" if active else "#0c0e16"
            text_col = C_PRI if active else "#5ea7a0"
            canvas.create_rectangle(0, 0, bw, bh, fill=fill, outline="")
            bl = 7
            for bx, by, sx, sy in [(0, 0, 1, 1), (bw, 0, -1, 1), (0, bh, 1, -1), (bw, bh, -1, -1)]:
                canvas.create_line(bx, by, bx + sx * bl, by, fill=outline, width=1)
                canvas.create_line(bx, by, bx, by + sy * bl, fill=outline, width=1)
            canvas.create_text(bw // 2, bh // 2, text=label, fill=text_col, font=font_body_bold(9))

    def _set_settings_tab(self, tab: str):
        self._settings_tab = "debug" if tab == "debug" else "settings"
        self._draw_settings_tabs()
        self._place_layout_widgets()

    def _layout_settings_controls(self):
        inner_w = self._settings_geometry["panel_w"] - 24
        self._assistant_label.place(x=0, y=0)
        self._assistant_entry.place(x=0, y=18, width=inner_w - 72, height=26)
        self._assistant_save_btn.place(x=inner_w - 66, y=16, width=66, height=28)
        self._assistant_hint.place(x=0, y=48, width=inner_w)
        self._api_canvas.place(x=0, y=72)
        self._sfx_canvas.place(x=inner_w - int(self._sfx_canvas["width"]) - 4, y=70)
        self._settings_status_primary.place(x=0, y=108, width=inner_w)
        self._settings_status_secondary.place(x=0, y=128, width=inner_w)
        self._settings_sfx_label.place(x=0, y=162)
        self._volume_label.place(x=0, y=186)
        self._volume_scale.place(x=0, y=206, width=inner_w, height=26)
        self._voice_label.place(x=0, y=248)
        self._voice_menu.place(x=88, y=242, width=inner_w - 88, height=30)
        self._voice_hint.place(x=0, y=276, width=inner_w)

    def _refresh_settings_status(self):
        if not hasattr(self, "_settings_status_primary"):
            return
        cfg = load_app_config()
        gemini_ready = bool(str(cfg.get("gemini_api_key", "") or "").strip())
        yt_key_ready = bool(str(cfg.get("youtube_api_key", "") or "").strip())
        yt_handle = str(cfg.get("youtube_channel_handle", "") or "").strip()

        primary = [
            "Gemini hazir" if gemini_ready else "Gemini API eksik",
            "YouTube hazir" if yt_key_ready and yt_handle else "YouTube ayari eksik",
        ]
        if yt_handle:
            handle_text = yt_handle
        else:
            handle_text = "@handle girilmedi"
        secondary = f"Kanal: {handle_text}"

        self._settings_status_primary.configure(text="  ·  ".join(primary))
        self._settings_status_secondary.configure(text=secondary)

    def write_debug(self, text: str, level: str = "INFO"):
        clean = " ".join(str(text or "").split())
        if not clean:
            return
        self.root.after(0, self._append_debug_entry, clean, level)

    def _append_debug_entry(self, text: str, level: str = "INFO"):
        stamp = time.strftime("%H:%M:%S")
        lvl = (level or "INFO").upper()
        self._debug_entries.append((lvl, f"[{stamp}] {lvl}: {text}"))
        self._render_debug_logs()

    def _render_debug_logs(self):
        if not hasattr(self, "_debug_text"):
            return
        self._debug_text.configure(state="normal")
        self._debug_text.delete("1.0", tk.END)
        if not self._debug_entries:
            self._debug_text.insert(tk.END, "Henüz not edilebilir hata yok.\n", "info")
        else:
            for level, line in self._debug_entries:
                tag = "err" if level == "ERROR" else "warn" if level == "WARN" else "info"
                self._debug_text.insert(tk.END, line + "\n", tag)
        self._debug_text.see(tk.END)
        self._debug_text.configure(state="disabled")

    def _build_assistant_name_settings(self, parent=None):
        parent = parent or self.root
        from app_config import get_assistant_name

        self._assistant_label = tk.Label(
            parent,
            text="ASISTAN ADI",
            fg=C_MID,
            bg=parent.cget("bg"),
            font=font_body_bold(8),
        )
        self._assistant_entry = tk.Entry(
            parent,
            fg=C_TEXT,
            bg="#0c1018",
            insertbackground=C_TEXT,
            font=font_body(11),
            borderwidth=0,
            highlightthickness=1,
            highlightbackground=C_DIM,
        )
        cur = get_assistant_name()
        if cur:
            self._assistant_entry.insert(0, cur)
        self._assistant_save_btn = tk.Button(
            parent,
            text="KAYDET",
            command=self._save_assistant_name_from_settings,
            bg=C_PRI,
            fg="#001018",
            activebackground="#00c4b8",
            font=font_body_bold(9),
            borderwidth=0,
            padx=4,
            pady=2,
        )
        self._assistant_hint = tk.Label(
            parent,
            text="2-24 karakter. Kufur ve hakaret engellenir.",
            fg=C_TEXT_DIM,
            bg=parent.cget("bg"),
            font=font_body(8),
            anchor="w",
            justify="left",
            wraplength=300,
        )
        self._assistant_entry.bind("<Return>", lambda _e: self._save_assistant_name_from_settings())

    def _save_assistant_name_from_settings(self):
        name = self._assistant_entry.get().strip() if getattr(self, "_assistant_entry", None) else ""
        if not name:
            self._assistant_hint.configure(text="Lutfen bir ad girin.", fg=C_RED)
            return
        ok, err = try_set_assistant_name(name)
        if not ok:
            self._assistant_hint.configure(text=err, fg=C_RED)
            return
        self._assistant_hint.configure(
            text="Ad kaydedildi. Ses baglantisi yenileniyor...",
            fg=C_ARC,
        )
        self.root.title(get_assistant_display_name())
        self._refresh_settings_status()
        self.write_log(f"SYS: Asistan adi: {get_assistant_display_name()}")
        if self.on_assistant_rename:
            threading.Thread(target=self.on_assistant_rename, daemon=True).start()

    def _build_api_button(self, parent=None):
        parent = parent or self.root
        bw, bh = 154, 28
        self._api_canvas = tk.Canvas(
            parent, width=bw, height=bh,
            bg=parent.cget("bg"), highlightthickness=0, cursor="hand2")
        self._api_canvas.bind("<Button-1>", lambda e: self._open_api_settings())
        self._draw_api_button()

    def _draw_api_button(self):
        c = self._api_canvas
        bw = int(c["width"])
        bh = int(c["height"])
        c.delete("all")
        bl = 6
        for bx, by, sx, sy in [(0, 0, 1, 1), (bw, 0, -1, 1), (0, bh, 1, -1), (bw, bh, -1, -1)]:
            c.create_line(bx, by, bx + sx * bl, by, fill=C_ARC, width=1)
            c.create_line(bx, by, bx, by + sy * bl, fill=C_ARC, width=1)
        c.create_text(bw // 2, bh // 2, text="⌘ API SETTINGS",
                      fill=C_ARC, font=font_body_bold(10))

    def _build_fx_slider(self, parent=None):
        parent = parent or self.root
        slider_w = 280
        self._volume_label = tk.Label(
            parent,
            text=f"FX LEVEL  {int(self.sound.get_volume() * 100)}%",
            fg=C_PRI,
            bg=parent.cget("bg"),
            font=font_body_bold(10),
        )
        self._volume_scale = tk.Scale(
            parent,
            from_=0,
            to=100,
            orient="horizontal",
            length=slider_w,
            showvalue=False,
            resolution=1,
            troughcolor="#071818",
            bg=parent.cget("bg"),
            fg=C_TEXT,
            activebackground=C_PRI,
            highlightthickness=0,
            borderwidth=0,
            sliderlength=18,
            width=10,
            command=self._on_volume_change,
        )
        self._volume_scale.set(int(self.sound.get_volume() * 100))

    def _on_volume_change(self, value):
        try:
            volume = max(0, min(100, int(float(value))))
        except (TypeError, ValueError):
            return
        self._volume_label.configure(text=f"FX LEVEL  {volume}%")
        self.sound.set_volume(volume / 100.0)

    def _play_startup_sfx_once(self):
        pass

    def _sync_sound_state(self):
        enabled = self._sfx_on and not self.paused
        self.sound.set_enabled(enabled)
        if enabled and self._mira_state == "THINKING":
            self.sound.start_thinking()
        if enabled != self._effects_active:
            self._effects_active = enabled
            if self.on_effects_state_change:
                threading.Thread(
                    target=self.on_effects_state_change,
                    args=(enabled,),
                    daemon=True,
                ).start()

    def _open_api_settings(self):
        self._show_setup_ui(edit_mode=self._api_key_ready)

    def _close_setup_ui(self):
        if self.setup_frame and self.setup_frame.winfo_exists():
            self.setup_frame.destroy()
        self.setup_frame = None
        self.api_entry = None
        self.youtube_api_entry = None
        self.youtube_handle_entry = None
        self.owner_name_entry = None
        self.owner_instagram_entry = None
        self.owner_youtube_entry = None
        self.assistant_name_entry = None

    # ── SFX toggle ───────────────────────────────────────────────────────────
    def _build_sfx_button(self, parent=None):
        parent = parent or self.root
        BW, BH = 98, 36
        self._sfx_canvas = tk.Canvas(parent, width=BW, height=BH,
                                     bg=parent.cget("bg"), highlightthickness=0, cursor="hand2")
        self._sfx_canvas.bind("<Button-1>", lambda e: self._toggle_sfx())
        self._sfx_on = True
        self._draw_sfx_button()

    def _draw_sfx_button(self):
        c = self._sfx_canvas
        BW = int(c["width"])
        BH = int(c["height"])
        c.delete("all")
        col  = C_GOLD if self._sfx_on else C_MID
        text = "♪ SFX ON" if self._sfx_on else "♪ SFX OFF"
        bl = 6
        for bx, by, sx, sy in [(0, 0, 1, 1), (BW, 0, -1, 1),
                                (0, BH, 1, -1), (BW, BH, -1, -1)]:
            c.create_line(bx, by, bx+sx*bl, by, fill=col, width=1)
            c.create_line(bx, by, bx, by+sy*bl, fill=col, width=1)
        c.create_text(BW//2, BH//2, text=text, fill=col, font=font_body_bold(9))

    def _toggle_sfx(self):
        self._sfx_on = not self._sfx_on
        self._draw_sfx_button()
        self._sync_sound_state()

    # ── Voice selector ───────────────────────────────────────────────────────
    def _voice_hint_text(self, voice: str | None = None) -> str:
        name = voice or self._current_voice
        return VOICE_HINTS.get(name, "Gemini Live səsi")

    def _build_voice_selector(self, parent=None):
        parent = parent or self.root
        self._voice_var = tk.StringVar(value=self._current_voice)
        self._voice_label = tk.Label(parent, text="VOICE", fg=C_MID, bg=parent.cget("bg"),
                                     font=font_body_bold(8))

        self._voice_menu = tk.OptionMenu(parent, self._voice_var, *VOICES,
                                         command=self._on_voice_select)
        self._voice_menu.config(
            fg=C_PRI, bg=C_PANEL, activeforeground=C_BG,
            activebackground=C_PRI, font=font_body(10),
            borderwidth=0, highlightthickness=1,
            highlightbackground=C_MID, width=12)
        self._voice_menu["menu"].config(
            fg=C_PRI, bg=C_PANEL, font=font_body(10),
            activeforeground=C_BG, activebackground=C_PRI)
        self._voice_hint = tk.Label(
            parent,
            text=self._voice_hint_text(),
            fg=C_TEXT_DIM,
            bg=parent.cget("bg"),
            font=font_body(9),
            anchor="w",
            justify="left",
            wraplength=320,
        )

    def _on_voice_select(self, voice: str):
        self._current_voice = voice
        if hasattr(self, "_voice_hint"):
            self._voice_hint.configure(text=self._voice_hint_text(voice))
        save_app_config({"voice": voice})
        if self.on_voice_change:
            threading.Thread(target=self.on_voice_change, args=(voice,), daemon=True).start()

    # ── Mute button ──────────────────────────────────────────────────────────
    def _build_mute_button(self):
        self._mute_canvas = tk.Canvas(self.root, width=140, height=36,
                                      bg=C_BG, highlightthickness=0, cursor="hand2")
        self._mute_canvas.bind("<Button-1>", lambda e: self._toggle_mute())
        self._draw_mute_button()

    def _draw_hud_button(self, canvas, label: str, accent: str, *, muted_fill: str = "#121820"):
        c = canvas
        bw = int(c["width"])
        bh = int(c["height"])
        c.delete("all")
        c.create_rectangle(2, 2, bw - 2, bh - 2, fill=muted_fill, outline=C_DIM, width=1)
        bl = 7
        for bx, by, sx, sy in [(0, 0, 1, 1), (bw, 0, -1, 1), (0, bh, 1, -1), (bw, bh, -1, -1)]:
            c.create_line(bx, by, bx + sx * bl, by, fill=accent, width=2)
            c.create_line(bx, by, bx, by + sy * bl, fill=accent, width=2)
        c.create_text(bw // 2, bh // 2, text=label, fill=accent, font=font_body_bold(11))

    def _draw_mute_button(self):
        if self.muted:
            self._draw_hud_button(self._mute_canvas, "MUTED", C_MUTED, muted_fill="#1a1014")
        else:
            self._draw_hud_button(self._mute_canvas, "LIVE", C_ARC)

    def _build_pause_button(self):
        self._pause_canvas = tk.Canvas(self.root, width=140, height=36,
                                       bg=C_BG, highlightthickness=0, cursor="hand2")
        self._pause_canvas.bind("<Button-1>", lambda e: self._toggle_pause())
        self._draw_pause_button()

    def _draw_pause_button(self):
        if self.paused:
            self._draw_hud_button(self._pause_canvas, "DEVAM", C_GOLD, muted_fill="#1a1810")
        else:
            self._draw_hud_button(self._pause_canvas, "DURAKLAT", C_ARC)

    def _toggle_mute(self):
        self.muted = not self.muted
        self._draw_mute_button()
        if self.muted:
            self.write_log("SYS: Mikrofon kapatıldı.")
        else:
            self.write_log("SYS: Mikrofon açık.")
        self._sync_sound_state()

    # ── Orb tıklama = pause ──────────────────────────────────────────────────
    def _on_canvas_click(self, event):
        dx = event.x - self.FCX
        dy = event.y - self.FCY
        if dx*dx + dy*dy <= (self.FACE * 0.40)**2:
            self._toggle_pause()

    def _toggle_pause(self):
        self.paused = not self.paused
        self._draw_pause_button()
        if self.paused:
            self.set_state("PAUSED")
            self.write_log(f"SYS: {get_assistant_display_name()} duraklatildi.")
        else:
            self.set_state("THINKING")
            self.write_log(f"SYS: {get_assistant_display_name()} devam ediyor...")
        self._sync_sound_state()
        if self.on_pause_toggle:
            threading.Thread(target=self.on_pause_toggle, args=(self.paused,), daemon=True).start()

    def _on_escape_key(self, _event=None):
        if self._desktop_hud_active:
            self.close_desktop_hud()
            return
        if self._camera_active or self._camera_loading:
            self.close_camera()
            return
        self._shutdown()

    def _shutdown(self):
        if self._desktop_hud_active:
            self.close_desktop_hud()
        if self._camera_active or self._camera_loading:
            self.close_camera()
        self.sound.stop_all()
        self.write_log(f"SYS: {get_assistant_display_name()} kapatiliyor...")
        self.root.after(380, os._exit, 0)

    def _toggle_fullscreen(self):
        self._fullscreen = not self._fullscreen
        if self._fullscreen:
            self._enter_fullscreen()
        else:
            self.root.attributes("-fullscreen", False)
            self.root.geometry(self._window_geometry)
            self._resize_surface(*self._normal_size)

    def _resize_surface(self, width: int, height: int):
        self._set_layout_metrics(width, height)
        if not hasattr(self, "bg") or self.bg is None:
            return
        self.bg.configure(width=self.W, height=self.H)
        self.bg.place(x=0, y=0)
        self._place_layout_widgets()
        if hasattr(self, "_social_bar"):
            self._social_bar.place(x=14, y=self.H - FOOTER_H - 52)
        for p in self.particles:
            p["x"] %= self.W
            p["y"] %= self.H

    # ── Input bar ────────────────────────────────────────────────────────────
    def _build_input_bar(self, lw: int):
        x0 = self.CHAT_X
        btn_w = 76
        gap = 8
        inp_w = lw - btn_w - gap

        self._input_var   = tk.StringVar()
        self._input_placeholder = "Mira'ya yazın veya Enter..."
        self._input_entry = tk.Entry(
            self.root, textvariable=self._input_var,
            fg=C_TEXT, bg="#0a0f18", insertbackground=C_ARC,
            borderwidth=0, font=font_body(12),
            highlightthickness=2, highlightbackground=C_DIM,
            highlightcolor=C_ARC)
        self._input_entry.place(
            x=x0, y=self.CHAT_INPUT_Y, width=inp_w, height=INPUT_H)
        self._input_entry.bind("<Return>",   self._on_input_submit)
        self._input_entry.bind("<KP_Enter>", self._on_input_submit)
        self._input_entry.bind("<FocusIn>", self._on_input_focus_in)
        self._input_entry.bind("<FocusOut>", self._on_input_focus_out)
        self._show_input_placeholder()

        self._send_btn = tk.Button(
            self.root, text="GÖNDER",
            command=self._on_input_submit,
            fg=C_BG, bg=C_GOLD,
            activeforeground=C_BG, activebackground=C_ARC,
            font=font_body_bold(11),
            borderwidth=0, cursor="hand2",
            highlightthickness=0, padx=8, pady=4)
        self._send_btn.place(
            x=x0+inp_w+gap, y=self.CHAT_INPUT_Y,
            width=btn_w, height=INPUT_H)

    def _place_layout_widgets(self):
        self.log_frame.place(x=self.CHAT_X, y=self.CHAT_Y, width=self.CHAT_W, height=self.CHAT_H)
        gap = 12
        mute_w = 140
        pause_w = 140
        minimize_w = int(self._minimize_canvas["width"])
        shutdown_w = int(self._shutdown_canvas["width"])
        total = mute_w + pause_w + minimize_w + shutdown_w + gap * 3
        start_x = self.FCX - total // 2
        row1_y = self.CTRL_Y + 20

        self._mute_canvas.place(x=start_x, y=row1_y)
        self._pause_canvas.place(x=start_x + mute_w + gap, y=row1_y)
        self._minimize_canvas.place(x=start_x + mute_w + pause_w + gap * 2, y=row1_y)
        self._shutdown_canvas.place(
            x=start_x + mute_w + pause_w + minimize_w + gap * 3, y=row1_y)

        geo = self._settings_geometry
        panel_x = geo["panel_x"]
        panel_y = geo["panel_y"]
        panel_w = geo["panel_w"]
        panel_h = geo["panel_h"]
        if self._settings_open:
            self._settings_panel.place(x=panel_x, y=panel_y, width=panel_w, height=panel_h)
            self._settings_panel.lift()
            self._settings_title.place(x=14, y=12)
            self._settings_tab_settings.place(x=14, y=40)
            self._settings_tab_debug.place(x=130, y=40)
            if self._settings_tab == "debug":
                self._settings_body.place_forget()
                self._debug_body.place(x=12, y=76, width=panel_w - 24, height=panel_h - 88)
                self._debug_text.place(x=0, y=0, width=panel_w - 24, height=panel_h - 88)
                self._debug_body.lift()
            else:
                self._debug_body.place_forget()
                self._settings_body.place(x=12, y=76, width=panel_w - 24, height=panel_h - 88)
                self._settings_body.lift()
        else:
            self._settings_panel.place_forget()
            self._settings_title.place_forget()
            self._settings_tab_settings.place_forget()
            self._settings_tab_debug.place_forget()
            self._settings_body.place_forget()
            self._debug_body.place_forget()

        inp_w = self.CHAT_W - 84
        self._input_entry.place(x=self.CHAT_X, y=self.CHAT_INPUT_Y, width=inp_w, height=INPUT_H)
        self._send_btn.place(x=self.CHAT_X + inp_w + 8, y=self.CHAT_INPUT_Y, width=76, height=INPUT_H)

    def _on_input_focus_in(self, _event=None):
        if self._input_var.get() == self._input_placeholder:
            self._input_var.set("")
            self._input_entry.configure(fg=C_TEXT)

    def _on_input_focus_out(self, _event=None):
        self._show_input_placeholder()

    def _show_input_placeholder(self):
        if not self._input_var.get().strip():
            self._input_var.set(self._input_placeholder)
            self._input_entry.configure(fg=C_TEXT_DIM)

    def _on_input_submit(self, event=None):
        text = self._input_var.get().strip()
        if not text or text == self._input_placeholder:
            return
        if self.paused:
            self.write_log(f"SYS: {get_assistant_display_name()} duraklatilmis. Devam icin pause'u kapat.")
            return
        self._input_var.set("")
        if text.lower() in ("sus", "dur", "stop", "sessiz", "kes"):
            self.write_log("SYS: ⏹ Ses kesildi.")
            if self.on_stop_command:
                threading.Thread(target=self.on_stop_command, daemon=True).start()
            return
        if self.on_text_command:
            threading.Thread(target=self.on_text_command, args=(text,), daemon=True).start()

    # ── State & callbacks ────────────────────────────────────────────────────
    def set_state(self, state: str):
        previous = getattr(self, "_mira_state", "")
        self._mira_state = state
        self.speaking = (state == "SPEAKING")
        if state == "THINKING":
            self.sound.start_thinking()
        elif previous == "THINKING":
            self.sound.stop_thinking()
        if state == "ERROR" and previous != "ERROR":
            self.sound.play_error()

    def set_user_speaking(self, value: bool):
        self.mark_user_activity(value)

    def mark_user_activity(self, active: bool = True):
        self.user_speaking = active
        self._user_speaking_until = time.time() + (0.9 if active else 0.0)

    def get_effects_volume(self) -> float:
        return self.sound.get_volume()

    def effects_enabled(self) -> bool:
        return bool(self._effects_active)

    def play_success_sfx(self):
        self.root.after(0, self.sound.play_success)

    def play_error_sfx(self):
        self.root.after(0, self.sound.play_error)

    def announce_whatsapp_incoming(self, sender: str, preview: str = ""):
        sender_clean = " ".join(str(sender or "").split()).strip() or "Bir kisi"
        preview_clean = " ".join(str(preview or "").split()).strip()
        if preview_clean:
            line = f"SYS: WhatsApp — {sender_clean} size mesaj gonderdi: {preview_clean}"
        else:
            line = f"SYS: WhatsApp — {sender_clean} size mesaj gonderdi."

        def _apply():
            self.write_log(line)
            self.set_state("LISTENING")

        self.root.after(0, _apply)

    def announce_notification(self, app: str, title: str, body: str = ""):
        app_clean = " ".join(str(app or "").split()).strip() or "Uygulama"
        title_clean = " ".join(str(title or "").split()).strip()
        body_clean = " ".join(str(body or "").split()).strip()
        if body_clean:
            line = f"SYS: {app_clean} — {title_clean}: {body_clean}"
        elif title_clean:
            line = f"SYS: {app_clean} — {title_clean}"
        else:
            line = f"SYS: {app_clean} bildirimi geldi."

        def _apply():
            self.write_log(line)
            self.set_state("LISTENING")

        self.root.after(0, _apply)

    def wake_up(self):
        """Çift alkışla tetiklenir — pencereyi öne getirir."""
        def _do():
            self.root.deiconify()
            self.root.attributes("-topmost", True)
            self.root.lift()
            self.root.focus_force()
            self.root.after(3000, lambda: self.root.attributes("-topmost", False))
        self.root.after(0, _do)

    def focus_panel(self, section: str, duration_ms: int = 4200):
        section = (section or "").strip().lower()
        if not section:
            return

        def _apply():
            self._panel_focus = section
            self._panel_focus_until = time.time() + max(0.8, duration_ms / 1000.0)

        self.root.after(0, _apply)

    def _state_color(self, state: str | None = None) -> str:
        effective = state or self._mira_state
        if effective == "PAUSED":
            return C_MID
        return STATE_HEX_COLORS.get(effective, C_PRI)

    @staticmethod
    def _state_badge_text(state: str) -> str:
        if state == "INITIALISING":
            return "BAGLANIYOR"
        if state == "ERROR":
            return "HATA"
        if state == "PAUSED":
            return "DURAKLATILDI"
        return "CEVRIMICI"

    @staticmethod
    def _state_display_label(state: str) -> str:
        labels = {
            "LISTENING": "Dinliyor",
            "SPEAKING": "Konusuyor",
            "THINKING": "Dusunuyor",
            "INITIALISING": "Baslatiliyor",
            "ERROR": "Hata",
            "PAUSED": "Duraklatildi",
            "MUTED": "Sessiz",
        }
        return labels.get(state, state.replace("_", " ").title())

    # ── Log ──────────────────────────────────────────────────────────────────
    def write_log(self, text: str):
        tl = (text or "").lower()
        if tl.startswith("siz:") or tl.startswith("you:"):
            self.mark_user_activity(True)
            self.set_state("THINKING")
        elif tl.startswith("err:") or "error" in tl:
            self._error_hold_until = time.time() + 8.0
            self.set_state("ERROR")
            self.write_debug(text, level="ERROR")
        self.root.after(0, self._append_log_line, text)

    def _log_tags_for(self, text: str) -> tuple[str, str, str]:
        tl = (text or "").lower()
        if tl.startswith("siz:") or tl.startswith("you:"):
            return "you_lbl", "you", "Siz"
        if tl.startswith("mira:") or tl.startswith("jarvis:") or tl.startswith("ai:"):
            return "ai_lbl", "ai", get_assistant_display_name()
        if tl.startswith("err:") or "error" in tl:
            return "sys_lbl", "err", "Hata"
        if tl.startswith("sys:"):
            return "sys_lbl", "sys", "Sistem"
        return "sys_lbl", "sys", "Sistem"

    def _append_log_line(self, text: str):
        raw = (text or "").strip()
        if not raw:
            return
        lbl_tag, body_tag, default_label = self._log_tags_for(raw)
        label = default_label
        body = raw
        if ":" in raw[:24]:
            head, _, rest = raw.partition(":")
            label = head.strip()
            body = rest.strip() or raw

        self.log_text.configure(state="normal")
        self.log_text.insert(tk.END, f"{label}\n", lbl_tag)
        self.log_text.insert(tk.END, f"{body}\n\n", body_tag)
        self.log_text.see(tk.END)
        self.log_text.configure(state="disabled")
        if self.typing_queue:
            self.typing_queue.clear()
        self.is_typing = False

    # ── Stats ────────────────────────────────────────────────────────────────
    def _update_stats(self):
        try:
            self._stats['cpu']  = psutil.cpu_percent()
            self._stats['ram']  = psutil.virtual_memory().percent
            self._stats['disk'] = psutil.disk_usage('C:\\').percent
            batt = psutil.sensors_battery()
            self._stats['battery'] = batt.percent if batt else 100.0
            now = time.time()
            net = psutil.net_io_counters()
            dt  = now - self._last_net_t
            if dt > 0:
                self._stats['net_up']   = max(0, (net.bytes_sent - self._last_net.bytes_sent) / dt / 1024)
                self._stats['net_down'] = max(0, (net.bytes_recv - self._last_net.bytes_recv) / dt / 1024)
            self._last_net   = net
            self._last_net_t = now
            self._cpu_hist.pop(0)
            self._cpu_hist.append(self._stats['cpu'])
        except Exception:
            pass

    # ── Animation loop ───────────────────────────────────────────────────────
    def _animate(self):
        self.tick += 1
        t   = self.tick
        now = time.time()

        if self.user_speaking and now > self._user_speaking_until:
            self.user_speaking = False

        if t % 120 == 0:
            threading.Thread(target=self._update_stats, daemon=True).start()
        if t % 2400 == 1:
            self._kick_brief_refresh()

        if self.speaking and t % 3 == 0:
            self._wave_mira = [random.randint(6, 30) for _ in range(18)]
        if self.user_speaking and t % 3 == 0:
            self._wave_user = [random.randint(5, 24) for _ in range(18)]

        if now - self.last_t > (0.12 if self.speaking else 0.50):
            if self.paused:
                self.target_scale = random.uniform(0.58, 0.64)
                self.target_halo  = random.uniform(5, 10)
            elif self.speaking:
                self.target_scale = random.uniform(0.98, 1.10)
                self.target_halo  = random.uniform(180, 250)
            elif self.user_speaking:
                self.target_scale = random.uniform(0.88, 0.98)
                self.target_halo  = random.uniform(120, 175)
            elif self._mira_state in ("THINKING", "INITIALISING"):
                self.target_scale = random.uniform(0.80, 0.88)
                self.target_halo  = random.uniform(95, 145)
            else:
                self.target_scale = random.uniform(0.72, 0.80)
                self.target_halo  = random.uniform(34, 58)
            self.last_t = now

        sp          = 0.34 if self.speaking else 0.18
        self.scale  += (self.target_scale - self.scale) * sp
        self.halo_a += (self.target_halo   - self.halo_a) * sp

        if self.paused:
            spds = [0.0, 0.0, 0.0, 0.0]
        elif self.speaking:
            spds = [1.6, -1.1, 2.4, -0.7]
        else:
            spds = [0.55, -0.35, 0.90, -0.28]
        for i, spd in enumerate(spds):
            self.rings_spin[i] = (self.rings_spin[i] + spd) % 360

        # Pulse rings
        pspd  = 4.2 if self.speaking else 1.8
        limit = self.FACE * 0.68
        self.pulse_r = [r + pspd for r in self.pulse_r if r + pspd < limit]
        if len(self.pulse_r) < 3 and random.random() < (0.07 if self.speaking else 0.02):
            self.pulse_r.append(0.0)

        for p in self.particles:
            p['x'] = (p['x'] + p['vx']) % self.W
            p['y'] = (p['y'] + p['vy']) % self.H

        if t % 38 == 0:
            self.status_blink = not self.status_blink

        if (self._camera_active or self._camera_loading or self._desktop_hud_active) and t % 2 == 0:
            self._update_camera_frame()
        if self._desktop_hud_active and t % 8 == 0:
            self._update_desktop_panels()

        self._draw()
        delay = 40 if self._mira_state in ("LISTENING", "PAUSED") else 33
        self.root.after(delay, self._animate)

    # ── Yardımcı ─────────────────────────────────────────────────────────────
    @staticmethod
    def _ac(r, g, b, a):
        f = max(0, min(255, int(a))) / 255.0
        return f"#{int(r*f):02x}{int(g*f):02x}{int(b*f):02x}"

    def _orb_rgb(self):
        state = "PAUSED" if self.paused else self._mira_state
        return ORB_COLORS.get(state, ORB_COLORS["LISTENING"])

    @staticmethod
    def _split_summary_lines(text: str, limit: int = 4) -> list[str]:
        raw = (text or "").strip()
        if not raw:
            return []
        raw = raw.replace(" ve ", ", ")
        parts = [part.strip(" .") for part in raw.split(",") if part.strip()]
        return parts[:limit]

    def _parse_weather_card(self, text: str) -> dict:
        if not text or "alınamadı" in text.lower() or "alınamadi" in text.lower():
            return {
                "city": get_user_city() or "Konum",
                "primary": "--",
                "details": ["Hava durumu alınamadı."],
            }

        prefix, _, body = text.partition(":")
        city = get_user_city() or "Konum"
        if " için" in prefix:
            city = prefix.split(" için", 1)[0].strip().title()

        details = []
        for part in body.split(","):
            line = part.strip(" .")
            if not line:
                continue
            low = line.lower()
            if low.startswith("nem yüzde "):
                line = f"humidity {line.split()[-1]}%"
            elif low.startswith("nem "):
                line = line.replace("nem yüzde", "humidity").replace("nem", "humidity")
            details.append(line)
        primary = "--"
        if details:
            primary = details[0].replace(" derece", "°C")
        return {
            "city": city,
            "primary": primary,
            "details": details[1:4] or ["Anlık veri hazır."],
        }

    def _kick_brief_refresh(self):
        if self._brief_refresh_busy:
            return
        self._brief_refresh_busy = True
        threading.Thread(target=self._refresh_brief_cards, daemon=True).start()

    def _refresh_brief_cards(self):
        try:
            weather = get_weather_summary(None)
            self._weather_card = self._parse_weather_card(weather)
        except Exception:
            self._weather_card = {
                "city": get_user_city() or "Konum",
                "primary": "--",
                "details": ["Hava durumu alınamadı."],
            }
        finally:
            self._brief_refresh_busy = False

    def _bar(self, c, x, y, w, h, pct, color):
        c.create_rectangle(x, y, x+w, y+h, fill="#061212", outline=C_DIM, width=1)
        fw = max(1, int(w * pct / 100))
        c.create_rectangle(x+1, y+1, x+fw, y+h-1, fill=color, outline="")

    def _sparkline(self, c, x, y, w, h, data):
        c.create_rectangle(x, y, x+w, y+h, fill="#050e0e", outline=C_DIM, width=1)
        n = len(data)
        if n < 2:
            return
        step = (w - 2) / (n - 1)
        h2   = h - 2
        coords = []
        for i, v in enumerate(data):
            coords.append(x + 1 + i * step)
            coords.append(y + h - 1 - int(h2 * v / 100))
        c.create_line(*coords, fill=C_PRI, width=1, smooth=True)

    def _bracket(self, c, x0, y0, pw, ph, col=None, bl=12):
        col = col or C_PRI
        for bx, by, sx, sy in [(x0, y0, 1, 1), (x0+pw, y0, -1, 1),
                                (x0, y0+ph, 1, -1), (x0+pw, y0+ph, -1, -1)]:
            c.create_line(bx, by, bx+sx*bl, by, fill=col, width=2)
            c.create_line(bx, by, bx, by+sy*bl, fill=col, width=2)

    def _draw_info_card(self, c, x0, y0, pw, ph, title, accent=C_PRI):
        focus = max(0.0, min(1.0, getattr(self, "_card_focus_boost", 0.0)))
        dimmed = bool(getattr(self, "_card_dimmed", False))
        glow = int(55 + 120 * focus)
        border = accent if focus > 0.08 else ("#4a3540" if dimmed else self._ac(0, 140, 200, 160))
        if not (self._camera_active or self._camera_loading):
            fill = "#0a0c14" if dimmed else "#080a10"
            c.create_rectangle(x0, y0, x0+pw, y0+ph, fill=fill, outline="")
        if focus > 0.08:
            for inset in range(3):
                c.create_rectangle(
                    x0-inset, y0-inset, x0+pw+inset, y0+ph+inset,
                    outline=self._ac(*ORB_COLORS["LISTENING"], max(12, glow - inset * 28)),
                    width=1,
                )
        self._bracket(c, x0, y0, pw, ph, col=border, bl=10)
        title_fill = "#6f7d7b" if dimmed else accent
        line_fill = "#173130" if dimmed else C_DIM
        c.create_text(x0+14, y0+14, text=title, fill=title_fill,
                      font=font_display(10), anchor="w")
        c.create_line(x0+12, y0+28, x0+pw-12, y0+28, fill=line_fill)

    def _focus_boost_for(self, section: str) -> float:
        if self._panel_focus != section:
            return 0.0
        remaining = self._panel_focus_until - time.time()
        if remaining <= 0:
            return 0.0
        pulse = 0.65 + 0.35 * math.sin(self.tick * 0.12)
        return min(1.0, remaining / 4.0) * pulse

    # ── Sol panel ─────────────────────────────────────────────────────────────
    def _draw_left_panel(self, c):
        x0 = 10
        y0 = HDR_H + 10
        pw = self.LEFT_W - 18
        gap = 14
        total_h = self.H - HDR_H - FOOTER_H - 20
        card_area_h = total_h - gap * 2
        pad = 14
        bw = pw - 2 * pad

        cards = [
            ("time", 0.26, "◈ TIME", C_GOLD),
            ("weather", 0.28, f"◈ WEATHER · {(self._weather_card.get('city') or 'KONUM').upper()}", C_ARC),
            ("system", 0.46, "◈ SYSTEM STATUS", C_PRI),
        ]
        any_focus_active = bool(self._panel_focus) and (self._panel_focus_until > time.time())
        weights = []
        for section, weight, _, _ in cards:
            weights.append(weight + (0.12 if self._focus_boost_for(section) > 0.08 else 0.0))
        total_weight = sum(weights)
        heights = [int(card_area_h * (weight / total_weight)) for weight in weights]
        heights[-1] += card_area_h - sum(heights)

        current_y = y0
        for (section, _, title, accent), ph in zip(cards, heights):
            focus_boost = self._focus_boost_for(section)
            dimmed = any_focus_active and focus_boost <= 0.08
            shift_x = int(14 * focus_boost)
            extra_w = int(22 * focus_boost)
            section_x = x0 + shift_x
            section_pw = pw + extra_w
            section_pad = pad + int(2 * focus_boost)
            section_bw = section_pw - 2 * section_pad
            muted_label = "#647270" if dimmed else C_MID
            muted_text = "#7e8a88" if dimmed else C_TEXT
            muted_primary = "#8ea19d" if dimmed else C_PRI
            muted_blue = "#829594" if dimmed else C_BLUE
            muted_green = "#85a393" if dimmed else C_GREEN
            muted_gold = "#a1997e" if dimmed else C_GOLD
            muted_warn = "#8d7f77" if dimmed else C_ORG2
            muted_red = "#8a7779" if dimmed else C_RED
            self._card_focus_boost = focus_boost
            self._card_dimmed = dimmed
            card_accent = accent if not dimmed else "#5a6a78"
            self._draw_info_card(c, section_x, current_y, section_pw, ph, title, accent=card_accent)

            if section == "time":
                c.create_text(section_x+section_pad, current_y+64, text=time.strftime("%H:%M"),
                              fill=muted_primary, font=font_display(36 if focus_boost > 0.08 else 34), anchor="w")
                c.create_text(section_x+section_pad, current_y+92, text=time.strftime(":%S"),
                              fill=muted_label, font=font_body_bold(13), anchor="w")
                c.create_text(section_x+section_pad, current_y+118, text=time.strftime("%d %B %Y").upper(),
                              fill=muted_gold, font=font_body_bold(11), anchor="w")
                c.create_text(section_x+section_pad, current_y+138, text=time.strftime("%A").upper(),
                              fill=muted_text, font=font_body(10), anchor="w")

            elif section == "weather":
                c.create_text(section_x+section_pad, current_y+58, text=self._weather_card["primary"],
                              fill=muted_primary, font=font_display(30 if focus_boost > 0.08 else 28), anchor="w")
                c.create_text(section_x+section_pad, current_y+84, text=self._weather_card["city"].upper(),
                              fill=muted_label, font=font_body_bold(10), anchor="w")
                wy = current_y + 108
                for line in self._weather_card["details"][:3]:
                    c.create_text(section_x+section_pad, wy, text=f"• {line}", fill=muted_text,
                                  font=font_body(10), anchor="w")
                    wy += 17

            elif section == "system":
                cy = current_y + 44
                uptime = int(time.time() - self._started_at)
                up_min, up_sec = divmod(uptime, 60)
                up_hr, up_min = divmod(up_min, 60)
                c.create_text(section_x+section_pad, cy, text=f"UPTIME  {up_hr:02d}:{up_min:02d}:{up_sec:02d}",
                              fill=muted_label, font=font_body_bold(9), anchor="w")
                cy += 22
                for label, key, unit in [("CPU", "cpu", "%"), ("RAM", "ram", "%"), ("DISK", "disk", "%"), ("BATTERY", "battery", "%")]:
                    val = self._stats[key]
                    col = C_RED if val > 80 and key != "battery" else C_ORG if val > 55 and key != "battery" else (C_RED if key == "battery" and val < 20 else C_GREEN if key == "battery" else C_PRI)
                    if dimmed:
                        col = muted_red if col == C_RED else muted_warn if col == C_ORG else muted_green if col == C_GREEN else muted_primary
                    c.create_text(section_x+section_pad, cy, text=label, fill=muted_label, font=font_body(10), anchor="w")
                    c.create_text(section_x+section_pw-section_pad, cy, text=f"{val:.0f}{unit}", fill=col, font=font_body_bold(10), anchor="e")
                    cy += 14
                    self._bar(c, section_x+section_pad, cy, section_bw, 7, val, col)
                    cy += 16
                up = self._stats["net_up"]
                down = self._stats["net_down"]
                up_s = f"{up:.1f} KB/s" if up < 1000 else f"{up/1024:.1f} MB/s"
                down_s = f"{down:.1f} KB/s" if down < 1000 else f"{down/1024:.1f} MB/s"
                c.create_line(section_x+section_pad, cy-4, section_x+section_pw-section_pad, cy-4, fill="#173130" if dimmed else C_DIM)
                c.create_text(section_x+section_pad, cy+10, text=f"▲ {up_s}", fill=muted_warn, font=font_body(10), anchor="w")
                c.create_text(section_x+section_pw-section_pad, cy+10, text=f"▼ {down_s}", fill=muted_green, font=font_body(10), anchor="e")

            current_y += ph + gap

        self._card_focus_boost = 0.0
        self._card_dimmed = False

    # ── Sağ panel ─────────────────────────────────────────────────────────────
    def _draw_right_panel(self, c):
        x0  = self.CHAT_PANEL_X
        y0  = self.CHAT_PANEL_Y
        pw  = self.CHAT_PANEL_W
        ph  = self.CHAT_PANEL_H
        pad = 12

        if not (self._camera_active or self._camera_loading):
            c.create_rectangle(x0, y0, x0 + pw, y0 + ph, fill=C_BG_PANEL, outline="")
        self._bracket(c, x0, y0, pw, ph, col=self._ac(0, 180, 255, 140))

        if self.paused:
            sc, st = C_MID, "Duraklatildi"
        else:
            sc = self._state_color(self._mira_state)
            st = self._state_display_label(self._mira_state)

        c.create_text(x0 + 14, y0 + 14, text="SOHBET", fill=C_PRI,
                      font=font_display(12), anchor="w")
        c.create_text(x0 + 14, y0 + 30, text="Sesli veya yazili komutlar",
                      fill=C_TEXT_DIM, font=font_body(9), anchor="w")

        badge_w = min(120, max(72, len(st) * 7 + 24))
        bx1 = x0 + pw - pad - badge_w
        bx2 = x0 + pw - pad
        c.create_rectangle(bx1, y0 + 10, bx2, y0 + 30, fill="#0f1520", outline=sc, width=1)
        c.create_text((bx1 + bx2) // 2, y0 + 20, text=st, fill=sc,
                      font=font_body_bold(9))
        c.create_line(x0 + pad, y0 + 38, x0 + pw - pad, y0 + 38, fill=C_DIM)

    # ── ORB (ana çizim) ───────────────────────────────────────────────────────
    def _camera_viewport(self) -> tuple[int, int]:
        """Kamera arka plan alani (header alti, footer ustu)."""
        vw = max(320, int(self.W))
        vh = max(240, int(self.H - HDR_H - FOOTER_H))
        return vw, vh

    def _build_camera_fullscreen_photo(self, pil_frame: Image.Image) -> ImageTk.PhotoImage | None:
        """Silüet kareyi HUD arkaplan boyutuna ulastirir (hafif saydam)."""
        try:
            vw, vh = self._camera_viewport()
            frame = pil_frame.convert("RGB")
            sw, sh = frame.size
            scale = max(vw / sw, vh / sh)
            nw, nh = max(1, int(sw * scale)), max(1, int(sh * scale))
            frame = frame.resize((nw, nh), Image.LANCZOS)
            left = max(0, (nw - vw) // 2)
            top = max(0, (nh - vh) // 2)
            frame = frame.crop((left, top, left + vw, top + vh))
            return ImageTk.PhotoImage(frame)
        except Exception:
            return None

    def _draw_camera_loader(self, c, W: int, H: int, t: int):
        """Kamera acilirken sade yukleme cubugu."""
        top, bot = HDR_H, H - FOOTER_H
        cx = W // 2
        cy = top + (bot - top) // 2
        c.create_rectangle(0, top, W, bot, fill="#03060c", outline="")
        elapsed = max(0.0, time.time() - (self._camera_load_t0 or time.time()))
        progress = min(0.92, elapsed / 2.8)
        if self._camera and getattr(self._camera, "is_ready", lambda: False)():
            progress = 1.0
        label = "Kamera hazirlaniyor..."
        if self._camera and self._camera.is_running() and not progress >= 1.0:
            label = "Goruntu aliniyor..."
        if progress >= 1.0:
            label = "Baglanti kuruldu"
        c.create_text(cx, cy - 28, text=label, fill=C_TEXT, font=font_body_bold(13))
        bar_w = min(340, W - 100)
        bx1, bx2 = cx - bar_w // 2, cx + bar_w // 2
        by = cy + 4
        c.create_rectangle(bx1, by, bx2, by + 8, fill="#0a1218", outline=C_DIM)
        fill_x = bx1 + int(bar_w * progress)
        if fill_x > bx1:
            c.create_rectangle(bx1, by, fill_x, by + 8, fill=C_PRI, outline="")
        pct = int(progress * 100)
        c.create_text(cx, cy + 28, text=f"{pct}%", fill=C_TEXT_DIM, font=font_body(10))

    def _draw_orb(self, c):
        state = "PAUSED" if self.paused else self._mira_state
        t    = self.tick
        speak_pulse = 1.0
        if self.speaking:
            speak_pulse = 1.0 + 0.12 * math.sin(t * 0.23) + 0.05 * math.sin(t * 0.11 + 1.2)
        elif self.user_speaking:
            speak_pulse = 1.0 + 0.06 * math.sin(t * 0.18 + 0.7)
        elif state in ("THINKING", "INITIALISING"):
            speak_pulse = 1.0 + 0.03 * math.sin(t * 0.10)
        else:
            speak_pulse = 1.0 + 0.01 * math.sin(t * 0.07)

        move_x = 0
        move_y = 0
        if self.user_speaking:
            move_x = int(6 * math.sin(t * 0.06))
            move_y = int(4 * math.cos(t * 0.09 + 0.5))
        elif state in ("THINKING", "INITIALISING"):
            move_x = int(3 * math.sin(t * 0.045))
            move_y = int(2 * math.cos(t * 0.05 + 0.4))

        FCX  = self.FCX + move_x
        FCY  = self.FCY + move_y
        FW   = int(self.FACE * self.scale * speak_pulse)
        R, G, B = self._orb_rgb()
        ha   = self.halo_a
        field_r = int(FW * 0.49)
        inner_r = int(FW * 0.34)
        activity = (
            0.10 if self.paused else
            1.00 if self.speaking else
            0.78 if self.user_speaking else
            0.62 if state in ("THINKING", "INITIALISING") else
            0.26
        )
        if state in ("THINKING", "INITIALISING"):
            accent_rgb = (255, 140, 50)
        elif self.speaking:
            accent_rgb = (245, 197, 66)
        elif self.user_speaking:
            accent_rgb = (100, 210, 255)
        else:
            accent_rgb = (0, 220, 255)

        cam_overlay = self._camera_active or self._camera_loading

        # Pulse rings
        for pr in self.pulse_r:
            alpha = max(0, int(160 * (1.0 - pr / (FW * 0.70))))
            rr = int(pr + field_r * 0.96)
            c.create_oval(
                FCX-rr, FCY-rr, FCX+rr, FCY+rr,
                outline=self._ac(R, G, B, alpha),
                width=1,
            )

        # Large outer glow (kamera aktiken atla — saydam HUD)
        if not self.paused and not cam_overlay:
            for i in range(10, 0, -1):
                frac = i / 10
                rr = int(field_r * (1.02 + 0.045 * frac))
                alpha = int(ha * 0.10 * frac)
                if self.speaking:
                    ox = 0
                    oy = 0
                else:
                    ox = int(3 * math.sin(t * 0.010 + i))
                    oy = int(3 * math.cos(t * 0.009 + i * 1.3))
                c.create_oval(
                    FCX-rr+ox, FCY-rr+oy, FCX+rr+ox, FCY+rr+oy,
                    outline=self._ac(R, G, B, alpha),
                    width=3,
                )

        # Structural circles — kamera modunda yalniz iki ince halka
        rings_def = (
            ((1.00, 2, 0.34), (0.90, 2, 0.24), (0.76, 1, 0.18), (0.62, 1, 0.12))
            if not cam_overlay else
            ((1.00, 1, 0.55), (0.76, 1, 0.30))
        )
        for frac, width, alpha_mult in rings_def:
            rr = int(field_r * frac)
            c.create_oval(
                FCX-rr, FCY-rr, FCX+rr, FCY+rr,
                outline=self._ac(R, G, B, int(ha * alpha_mult * (0.4 if self.paused else 1.0))),
                width=width,
            )

        speak_shell_push = 1.16 if self.speaking else 1.07 if self.user_speaking else 1.0
        # Orb shell particles
        shell_r = field_r * 0.93 * speak_shell_push
        shell_iter = self.orb_shell_particles if not cam_overlay else self.orb_shell_particles[::4]
        for idx, sp in enumerate(shell_iter):
            angle = sp['angle'] + t * sp['speed'] * (2.8 if self.speaking else 1.6 if self.user_speaking else 1.1)
            wobble = 1.0 + (0.07 if self.speaking else 0.035) * math.sin(t * 0.08 + sp['phase'])
            x = FCX + math.cos(angle) * shell_r * wobble
            y = FCY + math.sin(angle) * shell_r * wobble
            alpha = int((70 + 120 * sp['glow']) * (0.26 if self.paused else 0.52 + activity * 0.45))
            if cam_overlay:
                alpha = min(255, alpha + 80)  # kamera ustunde parlak gorunsun
            if idx % 9 == 0 and not self.paused:
                col = self._ac(accent_rgb[0], accent_rgb[1], accent_rgb[2], min(255, alpha + 30))
            else:
                col = self._ac(R, G, B, alpha)
            pr = sp['size'] * (1.0 + 0.24 * math.sin(t * 0.05 + sp['phase']))
            c.create_oval(x-pr, y-pr, x+pr, y+pr, fill=col, outline="")

        # Rotating segmented arcs
        arc_r1 = int(field_r * 0.96)
        arc_r2 = int(field_r * 0.78)
        for start, extent, width, accent in (
            (self.rings_spin[0], 52 if self.speaking else 34, 3, False),
            ((self.rings_spin[0] + 148) % 360, 26, 2, True),
            ((self.rings_spin[2] + 28) % 360, 64 if self.user_speaking else 40, 3, False),
            ((self.rings_spin[2] + 212) % 360, 18, 2, True),
        ):
            rr = arc_r1 if width == 3 else arc_r2
            if accent and not self.paused:
                col = self._ac(accent_rgb[0], accent_rgb[1], accent_rgb[2], int(120 + 80 * activity))
            else:
                col = self._ac(R, G, B, int(ha * (1.2 if width == 3 else 0.7)))
            c.create_arc(
                FCX-rr, FCY-rr, FCX+rr, FCY+rr,
                start=start, extent=extent,
                outline=col, width=width, style="arc",
            )

        # Particle orb field — kamera aktiken yogun dolguyu atla (saydam HUD)
        field_limit = inner_r * (
            0.82 if self.paused else
            1.36 if self.speaking else
            1.16 if self.user_speaking else
            1.0
        )
        particle_iter = [] if cam_overlay else self.orb_particles
        for idx, p in enumerate(particle_iter):
            speed_mult = (
                0.10 if self.paused else
                3.10 if self.speaking else
                2.00 if self.user_speaking else
                1.10
            )
            angle = p['angle'] + t * p['speed'] * speed_mult
            wobble = 1.0 + (0.30 if self.speaking else 0.18) * math.sin(t * p['wobble'] + p['phase'])
            orbit = field_limit * p['orbit'] * wobble
            depth = 0.5 + 0.5 * math.sin(angle * 2.0 + t * 0.013 + p['phase'])
            y_squash = 0.62 + depth * 0.38
            drift = (8.0 if self.speaking else 5.0 if self.user_speaking else 4.0) * p['depth']
            x = FCX + math.cos(angle) * orbit + math.sin(t * 0.011 + p['phase']) * drift
            y = FCY + math.sin(angle) * orbit * y_squash + math.cos(t * 0.010 + p['phase']) * drift
            base_alpha = int((18 + 155 * p['depth']) * (0.24 + activity * 0.86) * (0.45 + depth * 0.75))
            if self.paused:
                base_alpha = int(base_alpha * 0.40)
            if idx % 11 == 0 and not self.paused:
                col = self._ac(accent_rgb[0], accent_rgb[1], accent_rgb[2], min(255, base_alpha + 25))
            elif self.user_speaking and idx % 7 == 0:
                col = self._ac(120, 205, 255, min(255, base_alpha + 20))
            else:
                col = self._ac(R, G, B, base_alpha)
            pr = p['size'] * (0.70 if self.paused else 0.90 + depth * 0.65 + 0.30 * activity * p['depth'])
            c.create_oval(x-pr, y-pr, x+pr, y+pr, fill=col, outline="")
            if idx % 18 == 0 and not self.paused:
                c.create_line(
                    FCX + (x-FCX) * 0.18,
                    FCY + (y-FCY) * 0.18,
                    x, y,
                    fill=self._ac(R, G, B, int(18 + 35 * p['depth'] * activity)),
                    width=1,
                )

        # Center void keeps the orb airy instead of lens-like.
        void_r = int(inner_r * (0.18 if self.paused else 0.12))
        if void_r > 0 and not cam_overlay:
            c.create_oval(
                FCX-void_r, FCY-void_r, FCX+void_r, FCY+void_r,
                fill=C_BG,
                outline="",
            )

    def _draw_hud_corners(self, c, W: int, H: int, t: int):
        """Iron Man suit HUD — kose bracketleri."""
        bl = 22
        pulse = 0.7 + 0.3 * math.sin(t * 0.06)
        col = self._ac(230, 36, 41, int(140 * pulse))
        arc_col = self._ac(0, 212, 255, int(90 * pulse))
        margin_top = HDR_H + 6
        margin_bot = H - FOOTER_H - 6
        corners = (
            (12, margin_top, 1, 1),
            (W - 12, margin_top, -1, 1),
            (12, margin_bot, 1, -1),
            (W - 12, margin_bot, -1, -1),
        )
        for bx, by, sx, sy in corners:
            c.create_line(bx, by, bx + sx * bl, by, fill=col, width=2)
            c.create_line(bx, by, bx, by + sy * bl, fill=col, width=2)
            c.create_line(bx, by, bx + sx * 8, by + sy * 8, fill=arc_col, width=1)

    def _draw_arc_reactor_glow(self, c, t: int):
        """Orb merkezinde arc reactor pariltisi."""
        pulse = 0.85 + 0.15 * math.sin(t * 0.08)
        for i in range(10, 0, -1):
            r = int(self.FACE * 0.06 * i * pulse)
            alpha = max(6, 42 - i * 4)
            c.create_oval(
                self.FCX - r, self.FCY - r,
                self.FCX + r, self.FCY + r,
                fill=self._ac(0, 180, 255, alpha),
                outline="",
            )

    # ── Desktop HUD (masaustu + el kontrolu) ───────────────────────────────────
    def _hide_chat_panel(self):
        """Sohbet panelini gizle (kamera / masaustu modu)."""
        self._chat_panel_hidden = True
        self.log_frame.place_forget()
        self._input_entry.place_forget()
        self._send_btn.place_forget()

    def _show_chat_panel(self):
        """Sohbet panelini geri getir."""
        if not self._chat_panel_hidden:
            return
        self._chat_panel_hidden = False
        if not self._desktop_hud_active:
            self.log_frame.place(x=self.CHAT_X, y=self.CHAT_Y, width=self.CHAT_W, height=self.CHAT_H)
            self._input_entry.place(
                x=self.CHAT_X, y=self.CHAT_INPUT_Y,
                width=self.CHAT_W - 88, height=INPUT_H,
            )
            self._send_btn.place(
                x=self.CHAT_X + self.CHAT_W - 80, y=self.CHAT_INPUT_Y,
                width=76, height=INPUT_H,
            )

    def _hide_hud_widgets(self):
        for w in (
            self.log_frame, self._input_entry, self._send_btn,
            self._mute_canvas, self._pause_canvas,
            self._minimize_canvas, self._shutdown_canvas,
        ):
            w.place_forget()
        if hasattr(self, "_settings_btn_canvas"):
            self._settings_btn_canvas.place_forget()
        if hasattr(self, "_social_bar"):
            self._social_bar.place_forget()

    def _pip_dimensions(self) -> tuple[int, int]:
        pw = int(get_app_config_value("camera_pip_width", 440) or 440)
        ph = int(get_app_config_value("camera_pip_height", 330) or 330)
        return max(280, pw), max(210, ph)

    def _build_pip_photo(self, pil_frame: Image.Image) -> ImageTk.PhotoImage | None:
        """PIP: tam kare — eli daha iyi gormek icin buyuk panel."""
        try:
            pw, ph = self._pip_dimensions()
            frame = pil_frame.convert("RGB")
            sw, sh = frame.size
            scale = min(pw / sw, ph / sh)
            nw, nh = max(1, int(sw * scale)), max(1, int(sh * scale))
            frame = frame.resize((nw, nh), Image.LANCZOS)
            out = Image.new("RGB", (pw, ph), (11, 16, 25))
            out.paste(frame, ((pw - nw) // 2, (ph - nh) // 2))
            return ImageTk.PhotoImage(out)
        except Exception:
            return None

    def _create_desktop_windows(self):
        """Ana pencere gizli; masaustu tam gorunur — ayri PIP ve jest panelleri."""
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()

        self._pip_win = tk.Toplevel(self.root)
        self._pip_win.overrideredirect(True)
        self._pip_win.attributes("-topmost", True)
        self._pip_win.configure(bg="#0b1019")
        pw, ph = self._pip_dimensions()
        px, py = sw - pw - 16, sh - ph - 48
        self._pip_win.geometry(f"{pw}x{ph}+{px}+{py}")
        tk.Label(
            self._pip_win, text="KAMERA", bg="#0b1019", fg=C_ARC,
            font=font_body_bold(9),
        ).pack(fill="x", padx=6, pady=(4, 0))
        badge_row = tk.Frame(self._pip_win, bg="#0b1019")
        badge_row.pack(fill="x", padx=6, pady=(0, 2))
        self._pip_badge_lbl = tk.Label(
            badge_row, text="KAMERA BEKLENIYOR", bg="#1a2438", fg=C_TEXT_DIM,
            font=font_body_bold(9), padx=8, pady=2,
        )
        self._pip_badge_lbl.pack(side="right")
        self._pip_label = tk.Label(self._pip_win, bg="#0b1019")
        self._pip_label.pack(expand=True, fill="both", padx=4, pady=4)

        self._gesture_win = tk.Toplevel(self.root)
        self._gesture_win.overrideredirect(True)
        self._gesture_win.attributes("-topmost", True)
        self._gesture_win.configure(bg=C_BG_PANEL)
        gw, gh = 320, 380
        self._gesture_win.geometry(f"{gw}x{gh}+16+{HDR_H + 12}")
        tk.Label(
            self._gesture_win, text="EL JESTLERI", bg=C_BG_PANEL, fg=C_ARC,
            font=font_display(11),
        ).pack(anchor="w", padx=12, pady=(10, 4))
        guide = (
            "Avuc + isaret ucu  →  Kursor (genis alan)\n"
            "Yesil cerceve icinde kalin\n"
            "Bas + isaret (pinch)  →  Kisa: TIKLA\n"
            "Pinch tut  →  Surukle\n\n"
            "El kisa sure kaybolursa kursor sabit kalir\n"
            "F7 veya ESC  →  Modu kapat"
        )
        tk.Label(
            self._gesture_win, text=guide, bg=C_BG_PANEL, fg=C_TEXT,
            font=font_body(10), justify="left", anchor="w",
        ).pack(anchor="w", padx=12, pady=4)
        tk.Frame(self._gesture_win, bg=C_DIM, height=1).pack(fill="x", padx=10, pady=6)
        tk.Label(
            self._gesture_win, text="CANLI DURUM", bg=C_BG_PANEL, fg=C_GOLD_DIM,
            font=font_body_bold(9),
        ).pack(anchor="w", padx=12)
        self._gesture_live_lbl = tk.Label(
            self._gesture_win,
            text="Kamera aciliyor...",
            bg=C_BG_PANEL, fg=C_TEXT_DIM,
            font=font_body(10), justify="left", anchor="w",
        )
        self._gesture_live_lbl.pack(anchor="w", padx=12, pady=6)

        self._desktop_bar_win = tk.Toplevel(self.root)
        self._desktop_bar_win.overrideredirect(True)
        self._desktop_bar_win.attributes("-topmost", True)
        self._desktop_bar_win.configure(bg="#050810")
        bw, bh = min(520, sw - 40), 36
        bx = (sw - bw) // 2
        self._desktop_bar_win.geometry(f"{bw}x{bh}+{bx}+8")
        st = self._state_display_label(self._mira_state)
        tk.Label(
            self._desktop_bar_win,
            text=f"{self._system_name()}  ·  MASAUSTU MOD  ·  {st}",
            bg="#050810", fg=C_ARC, font=font_body_bold(10),
        ).pack(expand=True)

    def _destroy_desktop_windows(self):
        for win in (self._pip_win, self._gesture_win, self._desktop_bar_win):
            if win is not None:
                try:
                    win.destroy()
                except Exception:
                    pass
        self._pip_win = None
        self._pip_label = None
        self._pip_badge_lbl = None
        self._gesture_win = None
        self._gesture_live_lbl = None
        self._desktop_bar_win = None

    def _format_hand_debug_text(self) -> tuple[str, str]:
        """Gesture panel metni ve rengi."""
        lines = []
        col = C_TEXT_DIM
        if self._camera_loading:
            return "Kamera aciliyor...\nEli kameraya gosterin.", C_TEXT_DIM

        hc = self._hand_controller or self._preview_hand
        if self._camera:
            st = self._camera.get_stats()
            lines.append(
                f"Kamera idx={st['device_index']} {st['resolution']}\n"
                f"Kare: {'var' if st['has_frame'] else 'YOK'} "
                f"{'SIYAH' if st.get('is_black') else 'OK'} "
                f"ok={st['frames_read']} fail={st['frames_failed']}"
            )
            if st.get("last_error"):
                lines.append(f"Kamera hata: {st['last_error']}")

        if not hc:
            lines.append("El kontrolu: baslatilmadi")
            return "\n".join(lines), C_ORG2

        hs = hc.get_status()
        dbg = hc.get_debug()
        lines.append(f"Thread: {'aktif' if dbg.thread_alive else 'durdu'}")
        lines.append(f"MediaPipe: {'OK' if dbg.mp_initialized else 'FAIL'} ({dbg.mp_backend or '?'})")
        if dbg.mp_init_error:
            lines.append(f"  MP hata: {dbg.mp_init_error}")
        lines.append(f"pyautogui: {'OK' if dbg.pyautogui_ok else 'FAIL'}")
        if dbg.pyautogui_error:
            lines.append(f"  {dbg.pyautogui_error}")
        lines.append(f"FPS: {dbg.fps:.1f}  islenen={dbg.frames_processed}")
        lines.append(f"None kare: {dbg.frames_none}  siyah: {dbg.frames_black}")
        lines.append(f"pinch={dbg.pinch_distance:.3f} (on<{hc.pinch_on} off>{hc.pinch_off})")

        if hs.failure_reason or dbg.failure_reason:
            lines.append(f"HATA: {hs.failure_reason or dbg.failure_reason}")
            col = C_RED
        elif dbg.hand_detected:
            if hs.pinching:
                lines.append("PINCH AKTIF — surukluyorsunuz")
            else:
                lines.append("HAND DETECTED — kursor hareket ediyor")
            lines.append(f"Kursor: {hs.cursor_x}, {hs.cursor_y}")
            col = C_GREEN if dbg.hand_detected else C_ORG2
        else:
            lines.append("El algilanmadi — eli kameraya gosterin")
            if dbg.last_exception:
                lines.append(dbg.last_exception)
        return "\n".join(lines), col

    def _update_desktop_panels(self):
        if not self._desktop_hud_active or not self._gesture_live_lbl:
            return
        txt, col = self._format_hand_debug_text()
        self._gesture_live_lbl.config(text=txt, fg=col)
        if self._pip_badge_lbl:
            hc = self._hand_controller
            if hc:
                dbg = hc.get_debug()
                if dbg.hand_detected:
                    self._pip_badge_lbl.config(text="HAND DETECTED", bg="#0d3d28", fg=C_GREEN)
                elif dbg.failure_reason or hc.get_status().failure_reason:
                    self._pip_badge_lbl.config(
                        text="HATA", bg="#3d1018", fg=C_RED,
                    )
                elif not dbg.thread_alive:
                    self._pip_badge_lbl.config(text="EL KAPALI", bg="#1a2438", fg=C_ORG2)
                else:
                    self._pip_badge_lbl.config(text="EL ARANIYOR", bg="#1a2438", fg=C_ARC)
            elif self._camera_loading:
                self._pip_badge_lbl.config(text="YUKLENIYOR", bg="#1a2438", fg=C_TEXT_DIM)

    def _toggle_click_through(self):
        if not self._desktop_hud_active:
            return
        self.write_log("SYS: Masaustu modunda fare el ile kontrol edilir.")

    def _camera_frame_provider(self):
        if not self._camera:
            return None
        return self._camera.get_bgr_frame(mirror=True)

    def _start_hand_control_if_ready(self):
        if not self._desktop_hud_active or self._hand_controller is None:
            return
        if not self._camera or not self._camera.is_running():
            return
        if self._hand_controller.is_running():
            return

        stats = self._camera.get_stats()
        if not stats.get("has_frame") or stats.get("is_black"):
            self.root.after(200, self._start_hand_control_if_ready)
            return

        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        from services.hand_control import hand_controller_from_config
        fresh = hand_controller_from_config(sw, sh, enable_mouse=True)
        self._hand_controller.smoothing = fresh.smoothing
        self._hand_controller.cursor_sensitivity = fresh.cursor_sensitivity
        self._hand_controller.edge_margin = fresh.edge_margin
        self._hand_controller.lost_hold_sec = fresh.lost_hold_sec
        self._hand_controller.pinch_on = fresh.pinch_on
        self._hand_controller.pinch_off = fresh.pinch_off
        self._hand_controller.mirror_cursor = fresh.mirror_cursor
        self._hand_controller.screen_w = sw
        self._hand_controller.screen_h = sh
        ok, err = self._hand_controller.start(self._camera_frame_provider)
        if not ok:
            self.write_log(f"SYS: El kontrolu basarisiz: {err}")
        else:
            self.write_log("SYS: El kontrolu aktif.")

    def _start_preview_hand_if_ready(self):
        """Normal kamera modunda landmark onizleme (fare kapali)."""
        if self._desktop_hud_active or not self._camera_active:
            return
        if self._preview_hand and self._preview_hand.is_running():
            return
        from services.hand_control import HandController, hand_preview_available
        if not hand_preview_available():
            return
        if not self._camera or not self._camera.is_running():
            self.root.after(200, self._start_preview_hand_if_ready)
            return
        stats = self._camera.get_stats()
        if not stats.get("has_frame") or stats.get("is_black"):
            self.root.after(200, self._start_preview_hand_if_ready)
            return
        if self._preview_hand is None:
            from services.hand_control import hand_controller_from_config
            self._preview_hand = hand_controller_from_config(
                self.W, self.H, enable_mouse=False,
            )
        self._preview_hand.start(self._camera_frame_provider)

    def _stop_preview_hand(self):
        if self._preview_hand:
            self._preview_hand.stop()
            self._preview_hand = None

    def _bgr_to_pip_photo(self, bgr) -> ImageTk.PhotoImage | None:
        if bgr is None or not self._camera:
            return None
        zoom = float(get_app_config_value("camera_pip_zoom", 1.0) or 1.0)
        pil = self._camera.get_pil_frame(mirror=False, max_size=960, fit_scale=zoom, bgr_source=bgr)
        if pil is None:
            return None
        return self._build_pip_photo(pil)

    # ── Ana çizim ─────────────────────────────────────────────────────────────
    def _draw(self):
        c  = self.bg
        W  = self.W
        H  = self.H
        t  = self.tick
        c.delete("all")

        # ── Arka plan (Iron Man HUD) ─────────────────────────────────────────
        c.create_rectangle(0, 0, W, H, fill=C_BG, outline="")

        cam_on = self._camera_active and self._camera_photo is not None
        cam_busy = cam_on or self._camera_loading

        # Kamera fotosu en altta — uzerine HUD katmani
        if cam_on:
            cy = HDR_H + (H - HDR_H - FOOTER_H) // 2
            c.create_image(W // 2, cy, image=self._camera_photo)
        elif self._camera_loading:
            self._draw_camera_loader(c, W, H, t)

        if not cam_on:
            step = 48
            for x in range(0, W, step):
                c.create_line(x, HDR_H, x, H - FOOTER_H, fill=self._ac(0, 70, 120, 6))
            for y in range(HDR_H, H - FOOTER_H, step):
                c.create_line(0, y, W, y, fill=self._ac(0, 70, 120, 6))

            scan_y = (t * 0.35) % (H + 50) - 25
            c.create_line(0, int(scan_y), W, int(scan_y) + 1, fill=self._ac(0, 140, 220, 8), width=1)

            self._draw_arc_reactor_glow(c, t)
        self._draw_hud_corners(c, W, H, t)

        R, G, B = self._orb_rgb()
        if not cam_busy:
            for p in self.particles:
                if self.speaking:
                    col = self._ac(245, 180, 50, p["a"])
                elif self._mira_state in ("THINKING", "INITIALISING"):
                    col = self._ac(255, 90, 40, p["a"])
                else:
                    col = self._ac(R, G, B, p["a"])
                r = p["r"]
                c.create_oval(
                    p["x"] - r, p["y"] - r, p["x"] + r, p["y"] + r,
                    fill=col, outline="",
                )

        c.create_line(self.LEFT_W, HDR_H, self.LEFT_W, H - FOOTER_H,
                      fill=self._ac(230, 36, 41, 80), width=1)
        c.create_line(W - self.RIGHT_W, HDR_H, W - self.RIGHT_W, H - FOOTER_H,
                      fill=self._ac(0, 180, 255, 70), width=1)

        # ── Yan paneller ──────────────────────────────────────────────────────
        self._draw_left_panel(c)
        if not self._chat_panel_hidden:
            self._draw_right_panel(c)

        # ── Orb ──────────────────────────────────────────────────────────────
        self._draw_orb(c)

        state_key = "PAUSED" if self.paused else self._mira_state
        state_col = self._state_color(state_key)
        state_text = self._state_display_label(state_key)
        c.create_text(self.FCX, self.CTRL_Y - 34, text=self._system_name(),
                      fill=C_TEXT, font=font_display(18))
        c.create_text(self.FCX, self.CTRL_Y - 12, text=f"● {state_text}",
                      fill=state_col, font=font_body_bold(11))

        # ── HEADER (Stark HUD) ─────────────────────────────────────────────────
        hdr_fill = "" if cam_busy else "#050810"
        c.create_rectangle(0, 0, W, HDR_H, fill=hdr_fill, outline="")
        c.create_line(0, HDR_H, W, HDR_H, fill=C_IRON_RED, width=2)
        for i in range(4):
            a = 70 - i * 16
            c.create_line(0, HDR_H - 1 - i, W, HDR_H - 1 - i,
                          fill=self._ac(0, 200, 255, a), width=1)

        owner = self._owner_profile().get("display_name", "").strip()
        header_left = self._system_name()
        if owner:
            header_left = f"{self._system_name()} · {owner}"
        c.create_text(22, 28, text=header_left,
                      fill=C_TEXT_DIM, font=font_body_bold(11), anchor="w")
        c.create_text(22, 48, text=self._model_badge(),
                      fill=C_MID, font=font_body(9), anchor="w")

        c.create_text(W // 2, 26, text=self._system_name(),
                      fill=C_ARC, font=font_display(30))
        c.create_text(W // 2, 54, text=HUD_SUBTITLE,
                      fill=C_GOLD_DIM, font=font_body(10))

        # Sağ: durum indikatörü
        indicator_state = "PAUSED" if self.paused else self._mira_state
        ind_col = self._state_color(indicator_state)
        indicator_text = self._state_badge_text(indicator_state)
        sym = "●" if self.status_blink else "○"
        c.create_text(W-22, 36, text=f"{sym}  {indicator_text}",
                      fill=ind_col, font=font_body_bold(11), anchor="e")

        # ── FOOTER ───────────────────────────────────────────────────────────
        ftr_fill = "" if cam_busy else "#050810"
        c.create_rectangle(0, H - FOOTER_H, W, H, fill=ftr_fill, outline="")
        c.create_line(0, H - FOOTER_H, W, H - FOOTER_H, fill=C_IRON_DIM, width=1)
        c.create_text(W // 2, H - 13, fill=C_MID, font=font_body(9),
                      text=self._owner_footer_text())
        c.create_text(W - 18, H - 13, fill=C_GOLD_DIM, font=font_body(9),
                      text="[F4] MUTE  [F5] PAUSE  [F7] MASAUSTU  [F12] MIN  [F11] FULL  [ESC] EXIT",
                      anchor="e")

    def wait_for_api_key(self):
        while not self._api_key_ready:
            time.sleep(0.1)

    def _show_setup_ui(self, edit_mode: bool = False):
        self._close_setup_ui()

        self.setup_frame = tk.Frame(self.root, bg="#080a12",
                                    highlightbackground=C_IRON_RED,
                                    highlightthickness=2)
        setup_w = min(760, max(560, int(self.W * 0.42)))
        setup_h = min(620, max(500, int(self.H * 0.52)))
        self.setup_frame.place(relx=0.5, rely=0.5, anchor="center", width=setup_w, height=setup_h)
        self.setup_frame.pack_propagate(False)

        title = "◈ API AYARLARI" if edit_mode else "◈ İLK KURULUM GEREKLİ"
        subtitle = (
            "Gemini ve YouTube ayarlarinizi guncelleyin."
            if edit_mode else
            "Gemini API anahtarini girin. YouTube alanlari opsiyoneldir."
        )
        config = load_app_config()

        tk.Label(self.setup_frame, text=title,
                 fg=C_ARC, bg="#080a12", font=font_display(20)).pack(pady=(28, 6))
        tk.Label(self.setup_frame, text=subtitle,
                 fg=C_GOLD_DIM, bg="#080a12", font=font_body(13)).pack(pady=(0, 14))
        tk.Label(self.setup_frame, text="ASISTAN ADI",
                 fg=C_MID, bg="#080a12", font=font_body(12)).pack(pady=(4, 4))
        self.assistant_name_entry = tk.Entry(
            self.setup_frame, width=60,
            fg=C_TEXT, bg="#0c1018", insertbackground=C_ARC,
            borderwidth=0, font=font_body(14))
        self.assistant_name_entry.pack(pady=(0, 10), ipady=5)
        from app_config import get_assistant_name
        cur_asst = get_assistant_name()
        if cur_asst:
            self.assistant_name_entry.insert(0, cur_asst)

        tk.Label(self.setup_frame, text="GEMINI API KEY",
                 fg=C_MID, bg="#080a12", font=font_body(12)).pack(pady=(8, 4))

        self.api_entry = tk.Entry(
            self.setup_frame, width=60,
            fg=C_TEXT, bg="#0c1018", insertbackground=C_ARC,
            borderwidth=0, font=font_body(14), show="*")
        self.api_entry.pack(pady=(0, 8), ipady=5)

        current_key = str(config.get("gemini_api_key", "") or "")
        if current_key:
            self.api_entry.insert(0, current_key)

        tk.Label(self.setup_frame, text="YOUTUBE API KEY",
                 fg=C_DIM, bg="#080a12", font=font_body(12)).pack(pady=(10, 4))

        self.youtube_api_entry = tk.Entry(
            self.setup_frame, width=60,
            fg=C_TEXT, bg="#0c1018", insertbackground=C_TEXT,
            borderwidth=0, font=font_body(14), show="*")
        self.youtube_api_entry.pack(pady=(0, 8), ipady=5)
        current_youtube_key = str(config.get("youtube_api_key", "") or "")
        if current_youtube_key:
            self.youtube_api_entry.insert(0, current_youtube_key)

        tk.Label(self.setup_frame, text="YOUTUBE HANDLE / CHANNEL",
                 fg=C_DIM, bg="#080a12", font=font_body(12)).pack(pady=(10, 4))

        self.youtube_handle_entry = tk.Entry(
            self.setup_frame, width=60,
            fg=C_TEXT, bg="#0c1018", insertbackground=C_TEXT,
            borderwidth=0, font=font_body(14))
        self.youtube_handle_entry.pack(pady=(0, 8), ipady=5)
        current_handle = str(config.get("youtube_channel_handle", "") or "")
        if current_handle:
            self.youtube_handle_entry.insert(0, current_handle)

        tk.Label(self.setup_frame, text="GORUNEN ADINIZ (opsiyonel, bos birakilabilir)",
                 fg=C_DIM, bg="#080a12", font=font_body(12)).pack(pady=(10, 4))
        self.owner_name_entry = tk.Entry(
            self.setup_frame, width=60,
            fg=C_TEXT, bg="#0c1018", insertbackground=C_TEXT,
            borderwidth=0, font=font_body(14))
        self.owner_name_entry.pack(pady=(0, 6), ipady=4)
        owner_name = str(config.get("owner_display_name", "") or "").strip()
        if owner_name:
            self.owner_name_entry.insert(0, owner_name)

        tk.Label(self.setup_frame, text="INSTAGRAM URL (opsiyonel)",
                 fg=C_DIM, bg="#080a12", font=font_body(12)).pack(pady=(6, 4))
        self.owner_instagram_entry = tk.Entry(
            self.setup_frame, width=60,
            fg=C_TEXT, bg="#0c1018", insertbackground=C_TEXT,
            borderwidth=0, font=font_body(14))
        self.owner_instagram_entry.pack(pady=(0, 6), ipady=4)
        ig_url = str(config.get("owner_instagram_url", "") or "")
        if ig_url:
            self.owner_instagram_entry.insert(0, ig_url)

        tk.Label(self.setup_frame, text="YOUTUBE URL (opsiyonel)",
                 fg=C_DIM, bg="#080a12", font=font_body(12)).pack(pady=(6, 4))
        self.owner_youtube_entry = tk.Entry(
            self.setup_frame, width=60,
            fg=C_TEXT, bg="#0c1018", insertbackground=C_TEXT,
            borderwidth=0, font=font_body(14))
        self.owner_youtube_entry.pack(pady=(0, 6), ipady=4)
        yt_url = str(config.get("owner_youtube_url", "") or "")
        if yt_url:
            self.owner_youtube_entry.insert(0, yt_url)

        buttons = tk.Frame(self.setup_frame, bg="#080a12")
        buttons.pack(pady=14)

        tk.Button(buttons, text="▸ KAYDET",
                  command=self._save_api_key, bg=C_BG, fg=C_PRI,
                  activebackground="#003344", font=font_body_bold(13),
                  borderwidth=0, padx=24, pady=10).pack(side="left", padx=8)

        if edit_mode:
            tk.Button(buttons, text="KAPAT",
                      command=self._close_setup_ui, bg="#08111a", fg=C_DIM,
                      activebackground="#10202b", font=font_body_bold(13),
                      borderwidth=0, padx=24, pady=10).pack(side="left", padx=8)

    def _save_api_key(self):
        was_ready = self._api_key_ready
        key = self.api_entry.get().strip() if self.api_entry else ""
        if not key:
            return
        youtube_key = self.youtube_api_entry.get().strip() if self.youtube_api_entry else ""
        youtube_handle = self.youtube_handle_entry.get().strip() if self.youtube_handle_entry else ""
        assistant_name = self.assistant_name_entry.get().strip() if getattr(self, "assistant_name_entry", None) else ""
        owner_name = self.owner_name_entry.get().strip() if self.owner_name_entry else ""
        owner_instagram = self.owner_instagram_entry.get().strip() if self.owner_instagram_entry else ""
        owner_youtube = self.owner_youtube_entry.get().strip() if self.owner_youtube_entry else ""
        updates = {
                "gemini_api_key": key,
                "youtube_api_key": youtube_key,
                "youtube_channel_handle": youtube_handle,
                "voice": self._current_voice,
                "owner_display_name": owner_name,
                "owner_instagram_url": owner_instagram,
                "owner_youtube_url": owner_youtube,
                "show_social_bar": True,
            }
        if assistant_name:
            ok, err = try_set_assistant_name(assistant_name)
            if not ok:
                self.write_log(f"ERR: Asistan adi — {err}")
                return
        save_app_config(updates)
        if assistant_name:
            self.root.title(get_assistant_display_name())
            if self.on_assistant_rename:
                threading.Thread(target=self.on_assistant_rename, daemon=True).start()
        self._close_setup_ui()
        self._api_key_ready = True
        self._refresh_settings_status()
        self._rebuild_social_bar()
        if was_ready:
            self.write_log("SYS: API ayarlari guncellendi.")
        else:
            self.set_state("LISTENING")
            self.write_log(f"SYS: {get_assistant_display_name()} hazir. Dinliyorum...")


    def _prewarm_camera_and_hand(self):
        """Arka planda el modeli + kamera — acilis gecikmesini azaltir."""
        if self._camera_prewarm_started:
            return
        self._camera_prewarm_started = True

        def _work():
            try:
                from services.hand_control import ensure_hand_model
                ensure_hand_model()
            except Exception:
                import traceback
                traceback.print_exc()
            if self._camera and self._camera.is_running():
                return
            try:
                from services.mira_camera import MiraCamera
                cam = MiraCamera(device_index=self._camera_device, auto_probe=True)
                ok, err = cam.start()
                if ok:
                    self._camera = cam
                    self.write_log("SYS: Kamera on-isitildi (hazir).")
                elif err:
                    self.write_log(f"SYS: Kamera on-isitme — {err}")
            except Exception as exc:
                self.write_log(f"SYS: Kamera on-isitme — {exc}")

        threading.Thread(target=_work, daemon=True, name="mira-prewarm",).start()

    def _begin_camera_session(self) -> bool:
        """Kamera zaten aciksa aninda hazir."""
        if self._camera and self._camera.is_running():
            self._camera_loading = False
            self._camera_active = True
            return True
        return False

    # ── Kamera (HUD arkaplan overlay) ──────────────────────────────────────────
    def _update_camera_frame(self):
        if not (self._camera_active or self._camera_loading or self._desktop_hud_active):
            return
        if not self._camera:
            return
        try:
            hc = self._hand_controller if self._desktop_hud_active else self._preview_hand
            preview_bgr = hc.get_preview_bgr() if hc and hc.is_running() else None
            if preview_bgr is None:
                preview_bgr = self._camera.get_bgr_frame(mirror=True)

            if self._desktop_hud_active:
                pip = self._bgr_to_pip_photo(preview_bgr)
                if pip is not None and self._pip_label:
                    self._pip_label.configure(image=pip)
                    self._pip_label.image = pip
                if self._camera_loading and not self._camera_active:
                    self._camera_loading = False
                    self._camera_active = True
                    self.root.after(100, self._start_hand_control_if_ready)
                return

            pip = self._bgr_to_pip_photo(preview_bgr) if preview_bgr is not None else None
            if pip is not None:
                photo = pip
            else:
                pil = self._camera.get_pil_frame(mirror=True, max_size=1080)
                if pil is None:
                    return
                photo = self._build_camera_fullscreen_photo(pil)
            if photo is not None:
                self._camera_photo = photo
                if self._camera_loading and not self._camera_active:
                    self._camera_loading = False
                    self._camera_active = True
                    self.root.after(100, self._start_preview_hand_if_ready)
        except Exception:
            import traceback
            traceback.print_exc()

    def open_desktop_hud(self) -> str:
        """Tam ekran seffaf HUD + el ile masaustu kontrolu."""
        from services.hand_control import HandController, hand_control_available, missing_deps_message

        if self._desktop_hud_active:
            return "Masaustu modu zaten acik."
        if not hand_control_available():
            return missing_deps_message()

        self._hide_chat_panel()
        self._desktop_saved = {
            "fullscreen": self._fullscreen,
            "geometry": self._window_geometry,
            "withdrawn": True,
        }
        self._hide_hud_widgets()
        self._desktop_hud_active = True
        self._create_desktop_windows()
        self.root.withdraw()

        from services.hand_control import hand_controller_from_config
        self._hand_controller = hand_controller_from_config(
            self.root.winfo_screenwidth(),
            self.root.winfo_screenheight(),
            enable_mouse=True,
        )

        if self._begin_camera_session():
            self.root.after(80, self._start_hand_control_if_ready)
        else:
            self._camera_loading = True
            self._camera_active = False
            self._camera_load_t0 = time.time()
            self._pip_photo = None

            def _bg_cam():
                from services.mira_camera import MiraCamera
                try:
                    cam = MiraCamera(device_index=self._camera_device, auto_probe=True)
                    ok, err = cam.start()
                    if not ok:
                        self._camera_loading = False
                        self.write_log(f"SYS: Kamera — {err or 'acilamadi'}")
                        return
                    self._camera = cam
                except Exception as exc:
                    self._camera_loading = False
                    self.write_log(f"SYS: Kamera — {exc}")
                    import traceback
                    traceback.print_exc()

            threading.Thread(target=_bg_cam, daemon=True, name="mira-desktop-cam").start()

        self.write_log("SYS: Masaustu modu — tam ekran masaustu + PIP kamera.")
        return (
            "Masaustu modu acildi. Tam masaustunu gorursunuz; sag altta kameraniz, "
            "solda jest rehberi. Isaret parmagi=kursor, pinch=surukle. ESC veya F7: kapat."
        )

    def close_desktop_hud(self) -> str:
        if not self._desktop_hud_active:
            return "Masaustu modu zaten kapali."

        self._desktop_hud_active = False
        if self._hand_controller:
            self._hand_controller.stop()
            self._hand_controller = None
        self._stop_preview_hand()

        self._destroy_desktop_windows()
        self._pip_photo = None

        if self._camera_active or self._camera_loading:
            self.close_camera()

        saved = self._desktop_saved or {}
        self.root.deiconify()
        self.root.configure(bg=C_BG)
        self.bg.configure(bg=C_BG)

        self._fullscreen = bool(saved.get("fullscreen", False))
        if self._fullscreen:
            self._enter_fullscreen()
        else:
            self.root.attributes("-fullscreen", False)
            geo = saved.get("geometry") or self._window_geometry
            self.root.geometry(geo)
            self._resize_surface(*self._normal_size)

        self._show_chat_panel()
        self._place_layout_widgets()
        if hasattr(self, "_social_bar"):
            self._social_bar.place(x=14, y=self.H - FOOTER_H - 52)
        self.root.attributes("-topmost", False)
        self._desktop_saved = {}
        self.write_log("SYS: Masaustu modu kapatildi.")
        return "Masaustu modu kapatildi."

    def toggle_desktop_hud(self) -> str:
        if self._desktop_hud_active:
            return self.close_desktop_hud()
        return self.open_desktop_hud()

    def open_camera(self) -> str:
        from services.mira_camera import MiraCamera, camera_available

        if not camera_available():
            return "Kamera icin: pip install opencv-python"
        if self._camera_active and self._camera and self._camera.is_running():
            return "Kamera zaten acik."
        if self._camera:
            try:
                self._camera.stop()
            except Exception:
                pass

        self._hide_chat_panel()
        self._camera_photo = None
        if self._begin_camera_session():
            self.root.after(80, self._start_preview_hand_if_ready)
            return "Kamera hazir."

        self._camera_loading = True
        self._camera_active = False
        self._camera_load_t0 = time.time()

        def _bg_start():
            try:
                from services.mira_camera import MiraCamera
                cam = MiraCamera(device_index=self._camera_device, auto_probe=True)
                ok, err = cam.start()
                if not ok:
                    self._camera_loading = False
                    self.write_log(f"SYS: Kamera acilamadi — {err or 'bilinmeyen hata'}")
                    return
                self._camera = cam
            except Exception as exc:
                self._camera_loading = False
                self.write_log(f"SYS: Kamera hatasi — {exc}")
                import traceback
                traceback.print_exc()

        threading.Thread(target=_bg_start, daemon=True, name="mira-open-cam").start()
        return "Kamera aciliyor."

    def close_camera(self) -> str:
        if not self._camera_active and not self._camera_loading:
            return "Kamera zaten kapali."
        self._stop_preview_hand()
        self._camera_active = False
        self._camera_loading = False
        if self._camera:
            self._camera.stop()
        self._camera_photo = None
        if not self._desktop_hud_active:
            self._show_chat_panel()
        return "Kamera kapatildi."

    def toggle_camera(self) -> str:
        if self._camera_active:
            return self.close_camera()
        return self.open_camera()


JarvisUI = MiraUI
