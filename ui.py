"""MIRA — desktop interface.

Design: a calm, premium assistant rather than a sci-fi HUD. Graphite-navy
field, one main card that holds presence (the orb), conversation and the
command input; system facts as quiet chips; vision as a docked card that
never covers the conversation.

How it is built on Tk: one Canvas. Backgrounds, cards, buttons and the orb are
images rendered by ui_assets (PIL/numpy) — Tk itself cannot draw rounded
corners, gradients or soft light. Text widgets sit only on flat card colour.
Nothing is redrawn per frame: the orb cycles through pre-rendered frames,
everything else changes only when state or window size changes.

Public API used by main.py / tools is unchanged (set_state, set_task,
write_log, set_confirmation, open_camera, call_on_ui_thread, …).
"""

from __future__ import annotations

import os
import threading
import time
import tkinter as tk
from collections import deque
from pathlib import Path

import psutil
from PIL import ImageTk

import ui_assets as A
from app_config import (
    get_app_config_value,
    get_assistant_display_name,
    has_gemini_api_key,
    load_app_config,
    needs_assistant_onboarding,
    save_app_config,
    try_set_assistant_name,
)

BASE_DIR = Path(__file__).resolve().parent

# ── Tokens ───────────────────────────────────────────────────────────────────
BG = "#070c16"
CARD = A.rgb_hex(A.CARD)
CARD_RAISED = A.rgb_hex(A.CARD_RAISED)
BORDER = "#1c2a42"
ACCENT = "#5fd4ff"          # soft cyan
BLUE = "#4c8dff"            # muted blue
TEXT = "#e8eef7"
TEXT_MUTED = "#8a97ad"
TEXT_FAINT = "#56637a"
GREEN = "#4ade9b"
AMBER = "#f5b453"
RED = "#ff6b7a"
USER_TEXT = "#bcd5ff"

# Names other modules import.
BG_PANEL, BG_RAISED, BG_INPUT = CARD, CARD_RAISED, CARD_RAISED
TEXT_DIM, ACCENT_DIM, GOLD, ORANGE = TEXT_MUTED, "#2a5a80", AMBER, AMBER

# UI state → (orb look, label, colour)
STATE_STYLE = {
    "LISTENING":    ("LISTENING", "Dinləyirəm", ACCENT),
    "SPEAKING":     ("SPEAKING", "Danışıram", "#3fe0c5"),
    "THINKING":     ("THINKING", "Düşünürəm", "#9b8cff"),
    "PROCESSING":   ("THINKING", "İcra edirəm", "#9b8cff"),
    "INITIALISING": ("IDLE", "Qoşulur", TEXT_MUTED),
    "ERROR":        ("ERROR", "Xəta baş verdi", RED),
    "PAUSED":       ("PAUSED", "Dayandırılıb", TEXT_MUTED),
    "MUTED":        ("IDLE", "Mikrofon bağlıdır", TEXT_MUTED),
}
ORB_SPEED = {"IDLE": 0.5, "LISTENING": 1.0, "THINKING": 1.6, "SPEAKING": 1.4,
             "ERROR": 0.6, "PAUSED": 0.25}

VOICES = ["Aoede", "Kore", "Leda", "Zephyr", "Puck", "Charon", "Fenrir", "Orus"]
VOICE_HINTS = {
    "Aoede": "Qadın · yumşaq (default)", "Kore": "Qadın · ciddi",
    "Leda": "Qadın · gənc", "Zephyr": "Qadın · enerjili",
    "Puck": "Neytral", "Charon": "Kişi · dərin",
    "Fenrir": "Kişi · güclü", "Orus": "Kişi · sakit",
}

SUGGESTIONS = ("Hava necədir?", "Kimdən mesaj gəlib?", "Mənə bax", "Sistem vəziyyəti")

# Segoe Fluent Icons code points.
IC = {
    "mic": "", "pause": "", "play": "", "camera": "",
    "settings": "", "power": "", "send": "", "cpu": "",
    "ram": "", "battery": "", "plug": "", "clock": "",
    "close": "", "stop": "", "eye": "", "expand": "",
    "collapse": "", "popout": "", "minimize": "",
}

_DISPLAY = "{Segoe UI Variable Display}"
_TEXT = "{Segoe UI Variable Text}"
_ICONS = "{Segoe Fluent Icons}"


def f(size: int, weight: str = "normal") -> tuple:
    return (_TEXT, size, weight)


def fd(size: int, weight: str = "normal") -> tuple:
    return (_DISPLAY, size, weight)


def fi(size: int) -> tuple:
    return (_ICONS, size)


def fm(size: int) -> tuple:
    return ("{Cascadia Mono,Consolas}", size)


hud = fd                      # kept for modules that imported it


def blend(color: str, other: str, t: float) -> str:
    a, b = A.hex_rgb(color), A.hex_rgb(other)
    return A.rgb_hex(tuple(x + (y - x) * max(0.0, min(1.0, t)) for x, y in zip(a, b)))


class SoundManager:
    """Optional UI sounds. Silently inert when the SFX folder is absent."""

    def __init__(self):
        self._dir = BASE_DIR / "SFX"
        self._enabled = True
        self._voice_active = False

    def _play(self, filename: str) -> None:
        path = self._dir / filename
        if not self._enabled or self._voice_active or not path.is_file():
            return
        try:
            import winsound

            winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC)
        except RuntimeError:
            pass

    def set_voice_active(self, active: bool) -> None:
        self._voice_active = bool(active)

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)

    def play_success(self) -> None:
        self._play("Done.wav")

    def play_error(self) -> None:
        self._play("Error.wav")

    def stop_all(self) -> None:
        self._enabled = False


class MiraUI:
    ORB = 190
    RAIL_W = 68
    MARGIN = 18
    INPUT_H = 92
    TASK_H = 58

    def __init__(self):
        self.root = tk.Tk()
        self.root.title(get_assistant_display_name())
        self.root.configure(bg=BG)
        self.root.minsize(1100, 720)
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        w, h = min(1600, int(sw * 0.88)), min(940, int(sh * 0.84))
        self.root.geometry(f"{w}x{h}+{(sw - w) // 2}+{max(0, (sh - h) // 2 - 30)}")

        # The process is per-monitor DPI aware for automation accuracy, which
        # means Tk gets physical pixels and must be told the scale itself.
        try:
            from computer.desktop import get_scale_factor

            scale = get_scale_factor()
            if scale > 1.01:
                self.root.tk.call("tk", "scaling", scale * 1.33)
        except (ImportError, OSError, tk.TclError):
            pass

        # ── Public callback slots (assigned by main.py) ──────────────────────
        self.on_text_command = None
        self.on_pause_toggle = None
        self.on_stop_command = None
        self.on_voice_change = None
        self.on_assistant_rename = None
        self.on_effects_state_change = None
        self.on_confirm_response = None
        self.on_cancel_task = None
        self.on_interrupt = None

        # ── State ───────────────────────────────────────────────────────────
        self.muted = False
        self.paused = False
        self._state = "INITIALISING"
        self._user_active_until = 0.0
        self._task = None
        self._confirmation = None
        self._api_key_ready = has_gemini_api_key()
        self._api_ready_event = threading.Event()
        if self._api_key_ready:
            self._api_ready_event.set()
        self._debug = deque(maxlen=200)
        self._started = time.time()
        self._settings_win = None
        self._camera = None
        self._hand = None
        self._camera_active = False
        self._camera_gen = 0               # guards against overlapping open/close
        self._vision = None
        self._images: dict[str, ImageTk.PhotoImage] = {}   # keep references alive
        self._orb_frames: dict[str, list[ImageTk.PhotoImage]] = {}
        self._orb_pending: set[str] = set()
        self._orb_phase = 0.0
        self._sys = {"CPU": "--", "RAM": "--", "BAT": "--"}
        self._layout_job = None

        self.sound = SoundManager()

        self.c = tk.Canvas(self.root, bg=BG, highlightthickness=0, bd=0)
        self.c.pack(fill="both", expand=True)
        self._build_widgets()
        self.c.bind("<Configure>", self._on_resize)
        self._bind_keys()
        self.root.bind("<Unmap>", self._on_minimize)
        self.root.bind("<Map>", self._on_restore)

        self._mini_orb = ImageTk.PhotoImage(A.orb_frame(18, "LISTENING", 0.1))
        self._logo_orb = ImageTk.PhotoImage(A.orb_frame(44, "LISTENING", 0.1))
        self._ensure_orb("IDLE")
        self._ensure_orb("LISTENING")

        if needs_assistant_onboarding():
            self.root.after(200, self._show_onboarding)
        elif not self._api_key_ready:
            self.root.after(200, self._show_settings)

        self.root.protocol("WM_DELETE_WINDOW", self._shutdown)
        self.root.after(10, self._dark_title_bar)
        self.root.after(30, self._layout)
        self._animate()
        self._poll_system()
        self._tick_clock()

    def _dark_title_bar(self) -> None:
        """Windows 11: dark caption in the app's colour instead of a white bar."""
        try:
            import ctypes

            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id())
            dwm = ctypes.WinDLL("dwmapi")
            dark = ctypes.c_int(1)
            dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))
            r, g, b = A.hex_rgb(BG)
            colour = ctypes.c_int(r | (g << 8) | (b << 16))           # COLORREF
            dwm.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(colour), ctypes.sizeof(colour))
            text = ctypes.c_int(0xC8C0B8)                             # soft grey caption text
            dwm.DwmSetWindowAttribute(hwnd, 36, ctypes.byref(text), ctypes.sizeof(text))
        except (OSError, AttributeError, tk.TclError):
            pass                                                     # older Windows: default bar

    # ── Widgets that live on the canvas ──────────────────────────────────────
    def _build_widgets(self) -> None:
        self.log_text = tk.Text(self.c, bg=CARD, fg=TEXT, bd=0, wrap="word", font=f(11),
                                padx=6, pady=6, insertbackground=ACCENT, spacing1=1, spacing3=3,
                                state="disabled", highlightthickness=0, cursor="arrow",
                                selectbackground="#24406b")
        t = self.log_text
        t.tag_config("ai_head", foreground=ACCENT, font=f(9, "bold"), spacing1=16)
        t.tag_config("ai", foreground=TEXT, font=f(11), lmargin1=24, lmargin2=24,
                     rmargin=110, spacing1=3)
        t.tag_config("user_head", foreground=TEXT_MUTED, font=f(9, "bold"), spacing1=16,
                     justify="right")
        t.tag_config("user", foreground=USER_TEXT, font=f(11), justify="right",
                     lmargin1=140, lmargin2=140, rmargin=2, spacing1=3)
        t.tag_config("sys", foreground=TEXT_FAINT, font=f(9), justify="center", spacing1=8)
        t.tag_config("err", foreground=RED, font=f(10), justify="center", spacing1=10)
        t.tag_config("stamp", foreground=TEXT_FAINT, font=f(8))
        t.tag_config("old", foreground=TEXT_MUTED)              # previous session, dimmed
        self._log_window = self.c.create_window(0, 0, window=t, anchor="nw")

        self._input_var = tk.StringVar()
        self._entry = tk.Entry(self.c, textvariable=self._input_var, bg=CARD_RAISED, fg=TEXT,
                               insertbackground=ACCENT, bd=0, font=f(12), highlightthickness=0,
                               disabledbackground=CARD_RAISED)
        self._entry.bind("<Return>", self._submit)
        self._entry_window = self.c.create_window(0, 0, window=self._entry, anchor="nw")
        self._placeholder = f"{get_assistant_display_name()}-ya yazın və ya sadəcə danışın…"
        self._entry.bind("<FocusIn>", lambda _e: self._placeholder_off())
        self._entry.bind("<FocusOut>", lambda _e: self._placeholder_on())
        self._placeholder_on()

    def _placeholder_on(self) -> None:
        if not self._input_var.get():
            self._entry.config(fg=TEXT_FAINT)
            self._input_var.set(self._placeholder)
            self._showing_placeholder = True

    def _placeholder_off(self) -> None:
        if getattr(self, "_showing_placeholder", False):
            self._input_var.set("")
            self._entry.config(fg=TEXT)
            self._showing_placeholder = False

    def _img(self, key: str, pil_image) -> ImageTk.PhotoImage:
        photo = ImageTk.PhotoImage(pil_image)
        self._images[key] = photo
        return photo

    # ── Layout (runs on start and on resize, never per frame) ────────────────
    def _on_resize(self, _event=None) -> None:
        if self._layout_job is not None:
            self.root.after_cancel(self._layout_job)
        self._layout_job = self.root.after(90, self._layout)

    def _layout(self) -> None:
        self._layout_job = None
        c = self.c
        W, H = c.winfo_width(), c.winfo_height()
        if W < 200 or H < 200:
            return
        M = self.MARGIN
        c.delete("static")
        c.create_image(0, 0, image=self._img("bg", A.background(W, H)), anchor="nw",
                       tags=("static", "bg"))
        c.tag_lower("bg")

        # Rail.
        rail = (M, M, M + self.RAIL_W, H - M)
        self._draw_card("rail", rail, radius=20)
        self._draw_rail(rail)

        # Vision card on the right, when docked and expanded.
        vision_w = self._vision.dock_width() if self._vision is not None else 0
        right = W - M - (vision_w + 16 if vision_w else 0)
        main = (rail[2] + 16, M, right, H - M)
        self._main = main
        self._draw_card("main", main, radius=26, glow=320)
        self._draw_main(main)
        if self._vision is not None:
            self._vision.layout((right + 16, M, W - M, H - M) if vision_w else None)
        if self._confirmation is not None:
            self._render_confirmation(self._confirmation)     # re-centre on resize
        self._raise_dynamic()

    def _draw_card(self, key: str, box, radius: int = 22, glow: int = 0, fill=A.CARD,
                   tags: tuple = ("static",)) -> None:
        x0, y0, x1, y1 = box
        image = A.card(int(x1 - x0), int(y1 - y0), radius=radius, fill=fill, top_glow=glow)
        pad = (image.size[0] - (x1 - x0)) // 2
        self.c.create_image(x0 - pad, y0 - pad, image=self._img(f"card_{key}", image),
                            anchor="nw", tags=tags)

    def _draw_rail(self, rail) -> None:
        c = self.c
        x0, y0, x1, y1 = rail
        cx = (x0 + x1) // 2
        c.create_image(cx, y0 + 38, image=self._logo_orb, tags=("static",))
        buttons = [
            ("mic", IC["mic"], "Mikrofon (F4)", self._toggle_mute),
            ("pause", IC["pause"], "Dayandır / davam (F5)", self._toggle_pause),
            ("camera", IC["camera"], "Görmə və əl idarəsi (F7)",
             self._toggle_camera_from_ui),
        ]
        for i, spec in enumerate(buttons):
            self._rail_button(cx, y0 + 110 + i * 62, *spec)
        self._rail_button(cx, y1 - 96, "settings", IC["settings"], "Tənzimləmələr", self._show_settings)
        self._rail_button(cx, y1 - 36, "power", IC["power"], "Çıxış", self._shutdown, danger=True)
        self._refresh_rail()

    def _rail_button(self, cx, cy, key, glyph, tip, command, danger=False) -> None:
        c = self.c
        normal = self._img(f"btn_{key}", A.circle_button(44, (22, 34, 58), (15, 24, 42), (255, 255, 255, 22)))
        hover = self._img(f"btnh_{key}", A.circle_button(44, (34, 58, 98), (22, 38, 66), (95, 212, 255, 90)))
        tag = f"rail_{key}"
        c.create_image(cx, cy, image=normal, tags=("static", tag, f"{tag}_bg"))
        c.create_text(cx, cy, text=glyph, font=fi(14), fill=RED if danger else TEXT_MUTED,
                      tags=("static", tag, f"{tag}_icon"))

        def enter(_e):
            c.itemconfig(f"{tag}_bg", image=hover)
            self._show_tip(cx + 34, cy, tip)

        def leave(_e):
            c.itemconfig(f"{tag}_bg", image=normal)
            c.delete("tip")

        c.tag_bind(tag, "<Enter>", enter)
        c.tag_bind(tag, "<Leave>", leave)
        c.tag_bind(tag, "<Button-1>", lambda _e: command())
        c.tag_bind(tag, "<Enter>", lambda _e: c.config(cursor="hand2"), add="+")
        c.tag_bind(tag, "<Leave>", lambda _e: c.config(cursor=""), add="+")

    def _show_tip(self, x, y, text) -> None:
        c = self.c
        c.delete("tip")
        tid = c.create_text(x + 14, y, text=text, anchor="w", font=f(9), fill=TEXT, tags=("tip",))
        x0, y0, x1, y1 = c.bbox(tid)
        bg = self._img("tip", A.pill(int(x1 - x0 + 24), 28, (24, 38, 64, 245), (255, 255, 255, 30)))
        c.create_image(x0 - 12, y - 14, image=bg, anchor="nw", tags=("tip",))
        c.tag_raise(tid)

    def _refresh_rail(self) -> None:
        c = self.c
        c.itemconfig("rail_mic_icon", fill=RED if self.muted else TEXT_MUTED)
        c.itemconfig("rail_pause_icon", text=IC["play"] if self.paused else IC["pause"],
                     fill=AMBER if self.paused else TEXT_MUTED)
        c.itemconfig("rail_camera_icon", fill=ACCENT if self._camera_active else TEXT_MUTED)

    def _draw_main(self, main) -> None:
        c = self.c
        x0, y0, x1, y1 = main
        cx = (x0 + x1) // 2
        width = x1 - x0

        # Header: identity + status on the left, system chips on the right.
        name = get_assistant_display_name()
        c.create_text(x0 + 30, y0 + 34, text=name, anchor="w", font=fd(16, "bold"), fill=TEXT,
                      tags=("static",))
        nx = c.bbox(c.find_withtag("static")[-1])[2] + 14
        c.create_image(nx, y0 + 34, image=self._img("status_pill", A.pill(118, 26, (255, 255, 255, 14))),
                       anchor="w", tags=("static",))
        c.create_oval(nx + 13, y0 + 30, nx + 21, y0 + 38, fill=TEXT_FAINT, outline="",
                      tags=("static", "online_dot"))
        c.create_text(nx + 28, y0 + 34, text="Qoşulur", anchor="w", font=f(9), fill=TEXT_MUTED,
                      tags=("static", "online_text"))
        self._draw_chips(x1 - 26, y0 + 34)

        # Orb + state.
        self._orb_center = (cx, y0 + 70 + self.ORB // 2)
        c.create_image(*self._orb_center, tags=("static", "orb"))
        c.tag_bind("orb", "<Button-1>", lambda _e: self._toggle_pause())
        c.tag_bind("orb", "<Enter>", lambda _e: c.config(cursor="hand2"))
        c.tag_bind("orb", "<Leave>", lambda _e: c.config(cursor=""))
        oy = y0 + 70 + self.ORB + 10
        c.create_text(cx, oy, text="", font=fd(15, "bold"), fill=ACCENT, tags=("static", "state_label"))
        c.create_text(cx, oy + 24, text="", font=f(9), fill=TEXT_FAINT, tags=("static", "state_hint"))

        # Conversation column.
        col = min(880, width - 80)
        self._col = (cx - col // 2, cx + col // 2)
        top = oy + 50
        chips_y = y1 - 30
        input_y1 = chips_y - 26
        input_y0 = input_y1 - self.INPUT_H
        task_h = self.TASK_H + 10 if self._task_visible() else 0
        log_y1 = input_y0 - 12 - task_h
        c.coords(self._log_window, self._col[0], top)
        c.itemconfig(self._log_window, width=col, height=max(60, log_y1 - top))
        self._task_box = (self._col[0], input_y0 - task_h, self._col[1], input_y0 - 10)

        # Command input.
        ix0, ix1 = self._col
        self._draw_card("input", (ix0, input_y0, ix1, input_y1), radius=22, fill=A.CARD_RAISED)
        c.coords(self._entry_window, ix0 + 22, input_y0 + 16)
        c.itemconfig(self._entry_window, width=ix1 - ix0 - 44, height=30)
        c.create_text(ix0 + 24, input_y1 - 24, text="Enter — göndər   ·   Esc — ləğv et",
                      anchor="w", font=f(8), fill=TEXT_FAINT, tags=("static",))
        self._icon_button("input_mic", ix1 - 74, input_y1 - 28, IC["mic"], self._toggle_mute,
                          filled=False)
        self._icon_button("send", ix1 - 30, input_y1 - 28, IC["send"], self._submit, filled=True)

        # Suggestion chips.
        x = ix0
        for i, text in enumerate(SUGGESTIONS):
            x += self._suggestion(f"sug{i}", x, chips_y, text) + 10

        self._render_task_strip()
        self._apply_state()

    def _draw_chips(self, right: int, y: int) -> None:
        """System chips, right-aligned. Each is sized for its widest possible
        text (measured, not guessed), so value updates never reflow or overlap."""
        import tkinter.font as tkfont

        c = self.c
        font = tkfont.Font(root=self.root, font=f(9))
        widest = {"clock": "00:00", "BAT": "100%", "RAM": "RAM 100%", "CPU": "CPU 100%",
                  "mic": "Mikrofon"}
        specs = [("clock", IC["clock"]), ("BAT", IC["battery"]), ("RAM", IC["ram"]),
                 ("CPU", IC["cpu"]), ("mic", IC["mic"])]
        x = right
        for key, glyph in specs:
            w = 30 + font.measure(widest[key]) + 14
            x -= w + 8
            c.create_image(x, y, image=self._img(f"chip_{key}", A.pill(w, 28, (255, 255, 255, 12))),
                           anchor="w", tags=("static", f"chip_{key}"))
            c.create_text(x + 16, y, text=glyph, font=fi(10), fill=TEXT_MUTED, anchor="center",
                          tags=("static", f"chip_{key}", f"chip_{key}_icon"))
            c.create_text(x + 30, y, text="", font=f(9), fill=TEXT_MUTED, anchor="w",
                          tags=("static", f"chip_{key}", f"chip_{key}_text"))
        c.tag_bind("chip_mic", "<Button-1>", lambda _e: self._toggle_mute())
        self._refresh_chips()

    def _refresh_chips(self) -> None:
        c = self.c
        c.itemconfig("chip_clock_text", text=time.strftime("%H:%M"))
        for key in ("CPU", "RAM", "BAT"):
            c.itemconfig(f"chip_{key}_text", text=f"{key if key != 'BAT' else ''} {self._sys[key]}".strip())
        c.itemconfig("chip_mic_text", text="Səssiz" if self.muted else "Mikrofon",
                     fill=RED if self.muted else TEXT_MUTED)
        c.itemconfig("chip_mic_icon", fill=RED if self.muted else GREEN)

    def _icon_button(self, key, cx, cy, glyph, command, filled: bool) -> None:
        c = self.c
        if filled:
            normal = A.circle_button(40, (95, 160, 255), (52, 104, 230))
            hover = A.circle_button(40, (125, 185, 255), (70, 125, 245))
        else:
            normal = A.circle_button(40, (26, 40, 66), (19, 31, 54), (255, 255, 255, 30))
            hover = A.circle_button(40, (36, 56, 92), (26, 42, 72), (95, 212, 255, 90))
        n, h = self._img(f"ib_{key}", normal), self._img(f"ibh_{key}", hover)
        tag = f"ib_{key}"
        c.create_image(cx, cy, image=n, tags=("static", tag, f"{tag}_bg"))
        c.create_text(cx, cy, text=glyph, font=fi(13), fill="#ffffff" if filled else TEXT_MUTED,
                      tags=("static", tag, f"{tag}_icon"))
        c.tag_bind(tag, "<Enter>", lambda _e: (c.itemconfig(f"{tag}_bg", image=h), c.config(cursor="hand2")))
        c.tag_bind(tag, "<Leave>", lambda _e: (c.itemconfig(f"{tag}_bg", image=n), c.config(cursor="")))
        c.tag_bind(tag, "<Button-1>", lambda _e: command())

    def _suggestion(self, key, x, y, text) -> int:
        c = self.c
        tid = c.create_text(x + 16, y, text=text, anchor="w", font=f(9), fill=TEXT_MUTED,
                            tags=("static", key))
        x0, _, x1, _ = c.bbox(tid)
        w = int(x1 - x0 + 32)
        normal = self._img(f"sg_{key}", A.pill(w, 32, (255, 255, 255, 10), (255, 255, 255, 26)))
        hover = self._img(f"sgh_{key}", A.pill(w, 32, (95, 212, 255, 30), (95, 212, 255, 90)))
        bg = c.create_image(x, y, image=normal, anchor="w", tags=("static", key))
        c.tag_lower(bg, tid)
        c.tag_bind(key, "<Enter>", lambda _e: (c.itemconfig(bg, image=hover), c.itemconfig(tid, fill=TEXT),
                                                c.config(cursor="hand2")))
        c.tag_bind(key, "<Leave>", lambda _e: (c.itemconfig(bg, image=normal), c.itemconfig(tid, fill=TEXT_MUTED),
                                                c.config(cursor="")))
        c.tag_bind(key, "<Button-1>", lambda _e: self._send_text(text))
        return w

    def _raise_dynamic(self) -> None:
        for tag in ("task", "vision", "confirm", "tip"):
            self.c.tag_raise(tag)

    # ── Orb ──────────────────────────────────────────────────────────────────
    def _ensure_orb(self, look: str) -> None:
        """Render a state's frames once, off the Tk thread."""
        if look in self._orb_frames or look in self._orb_pending:
            return
        self._orb_pending.add(look)

        def work():
            frames = A.orb_frames(self.ORB, look)
            self.root.after(0, lambda: self._store_orb(look, frames))

        threading.Thread(target=work, daemon=True, name=f"orb-{look}").start()

    def _store_orb(self, look: str, frames) -> None:
        self._orb_frames[look] = [ImageTk.PhotoImage(fr) for fr in frames]
        self._orb_pending.discard(look)

    def _shown_state(self) -> str:
        if self.paused:
            return "PAUSED"
        if self.muted:
            return "MUTED"
        if self._state == "THINKING" and self._task is not None \
                and self._task.status.value == "running":
            return "PROCESSING"
        return self._state

    def _animate(self) -> None:
        look = STATE_STYLE.get(self._shown_state(), STATE_STYLE["LISTENING"])[0]
        frames = self._orb_frames.get(look)
        if frames is None:
            self._ensure_orb(look)
            frames = self._orb_frames.get("LISTENING") or self._orb_frames.get("IDLE")
        if frames:
            boost = 1.6 if time.time() < self._user_active_until else 1.0
            self._orb_phase = (self._orb_phase + ORB_SPEED.get(look, 1.0) * boost * 0.5) % len(frames)
            self.c.itemconfig("orb", image=frames[int(self._orb_phase)])
        # Pre-rendered frames: a frame costs one image swap.
        self.root.after(40, self._animate)

    def _apply_state(self) -> None:
        shown = self._shown_state()
        look, label, colour = STATE_STYLE.get(shown, STATE_STYLE["LISTENING"])
        self._ensure_orb(look)
        c = self.c
        c.itemconfig("state_label", text=label, fill=colour)
        hints = {"LISTENING": "Danışın və ya aşağıda yazın", "SPEAKING": "Sözümü kəsmək üçün Esc",
                 "PAUSED": "Davam etmək üçün orba klikləyin", "MUTED": "F4 — mikrofonu aç",
                 "INITIALISING": "Gemini Live ilə əlaqə qurulur", "ERROR": "Ətraflı məlumat söhbətdədir"}
        c.itemconfig("state_hint", text=hints.get(shown, ""))
        online = {"INITIALISING": ("Qoşulur", AMBER), "ERROR": ("Xəta", RED)}.get(
            self._state, ("Onlayn", GREEN))
        c.itemconfig("online_text", text=online[0])
        c.itemconfig("online_dot", fill=online[1])
        self._refresh_rail()
        self._refresh_chips()

    # ── System info ──────────────────────────────────────────────────────────
    def _poll_system(self) -> None:
        try:
            self._sys["CPU"] = f"{psutil.cpu_percent():.0f}%"
            self._sys["RAM"] = f"{psutil.virtual_memory().percent:.0f}%"
            battery = psutil.sensors_battery()
            self._sys["BAT"] = f"{battery.percent:.0f}%" if battery else "—"
            if battery is not None:
                self.c.itemconfig("chip_BAT_icon", text=IC["plug"] if battery.power_plugged else IC["battery"])
            self._refresh_chips()
        except (psutil.Error, OSError, tk.TclError):
            pass
        self.root.after(3000, self._poll_system)

    def _tick_clock(self) -> None:
        self.c.itemconfig("chip_clock_text", text=time.strftime("%H:%M"))
        self.root.after(15000, self._tick_clock)

    # ── Task strip ───────────────────────────────────────────────────────────
    def _task_visible(self) -> bool:
        return self._task is not None

    def _render_task_strip(self) -> None:
        c = self.c
        c.delete("task")
        s = self._task
        if s is None or not hasattr(self, "_task_box"):
            return
        x0, y0, x1, y1 = self._task_box
        if y1 - y0 < 30:
            return
        image = A.card(int(x1 - x0), int(y1 - y0), radius=16, fill=A.CARD_RAISED, shadow=False)
        c.create_image(x0, y0, image=self._img("task_bg", image), anchor="nw", tags=("task",))
        status = s.status.value
        colour = {"done": GREEN, "failed": RED, "cancelled": TEXT_MUTED}.get(status, ACCENT)
        done, total = s.progress
        active = next((st.label for st in s.steps if st.status.value == "active"), "")
        word = {"running": active or "İcra olunur", "awaiting_confirmation": "Təsdiq gözlənilir",
                "done": "Tamamlandı", "failed": s.error or "Alınmadı",
                "cancelled": "Ləğv edildi"}.get(status, status)
        c.create_text(x0 + 18, y0 + 18, text=s.title, anchor="w", font=f(10, "bold"), fill=TEXT,
                      tags=("task",))
        c.create_text(x0 + 18, y1 - 16, text=f"{word}" + (f"   ·   {done}/{total}" if total else ""),
                      anchor="w", font=f(9), fill=colour, tags=("task",))
        bar_x0, bar_x1 = x0 + (x1 - x0) * 0.45, x1 - 120
        c.create_rectangle(bar_x0, y0 + 26, bar_x1, y0 + 30, fill="#22314c", outline="", tags=("task",))
        frac = done / total if total else (1.0 if status == "done" else 0.0)
        c.create_rectangle(bar_x0, y0 + 26, bar_x0 + (bar_x1 - bar_x0) * frac, y0 + 30, fill=colour,
                           outline="", tags=("task",))
        if status in ("running", "awaiting_confirmation"):
            mid = (y0 + y1) // 2
            c.create_text(x1 - 20, mid, text="Dayandır", anchor="e", font=f(9, "bold"),
                          fill=RED, tags=("task", "task_stop"))
            c.create_text(x1 - 88, mid, text=IC["stop"], anchor="e", font=fi(9),
                          fill=RED, tags=("task", "task_stop"))
            c.tag_bind("task_stop", "<Button-1>", lambda _e: self._cancel_task())
            c.tag_bind("task_stop", "<Enter>", lambda _e: c.config(cursor="hand2"))
            c.tag_bind("task_stop", "<Leave>", lambda _e: c.config(cursor=""))

    # ── Public API (called from other threads) ───────────────────────────────
    def set_state(self, state: str) -> None:
        def apply():
            self._state = state
            self._apply_state()
            if state == "ERROR":
                self.sound.play_error()

        self.root.after(0, apply)

    def set_task(self, snapshot) -> None:
        """Render a task's progress. Snapshot is immutable, so this is thread-safe."""
        self.root.after(0, self._render_task, snapshot)

    def _render_task(self, snapshot) -> None:
        was_visible = self._task_visible()
        self._task = snapshot
        if was_visible != self._task_visible():
            self._layout()                      # the conversation gives the strip room
        else:
            self._render_task_strip()
        self._apply_state()
        if snapshot is not None and snapshot.status.value in ("done", "cancelled", "failed"):
            self.root.after(3500, lambda s=snapshot: self._expire_task(s))

    def _expire_task(self, snapshot) -> None:
        if self._task is snapshot:
            self._render_task(None)

    def set_confirmation(self, confirmation) -> None:
        self.root.after(0, self._render_confirmation, confirmation)

    def _render_confirmation(self, confirmation) -> None:
        c = self.c
        c.delete("confirm")
        self._confirmation = confirmation
        if confirmation is None:
            return
        destructive = confirmation.permission.value == "destructive"
        accent = RED if destructive else ACCENT
        W, H = c.winfo_width(), c.winfo_height()
        w, h = 560, 250
        x0, y0 = (W - w) // 2, (H - h) // 2
        image = A.card(w, h, radius=24, fill=(18, 29, 50), border=A.hex_rgb(accent) + (120,))
        pad = (image.size[0] - w) // 2
        c.create_image(x0 - pad, y0 - pad, image=self._img("confirm", image), anchor="nw", tags=("confirm",))
        c.create_text(x0 + 32, y0 + 38, anchor="w", font=fd(14, "bold"), fill=accent, tags=("confirm",),
                      text="Geri qaytarılmaz əməliyyat" if destructive else "Təsdiq lazımdır")
        c.create_text(x0 + 32, y0 + 70, anchor="nw", font=f(11), fill=TEXT, width=w - 64,
                      text=confirmation.summary, tags=("confirm",))
        self._confirm_button("confirm_no", x0 + w - 300, y0 + h - 42, 120, "Ləğv et", False,
                             (255, 255, 255, 16), TEXT_MUTED)
        self._confirm_button("confirm_yes", x0 + w - 166, y0 + h - 42, 134,
                             "Sil" if destructive else "Təsdiqlə", True,
                             A.hex_rgb(accent) + (255,), "#071019")
        c.tag_raise("confirm")

    def _confirm_button(self, tag, x, y, w, text, approve, fill, ink) -> None:
        c = self.c
        c.create_image(x, y, image=self._img(tag, A.pill(w, 38, fill)), anchor="w", tags=("confirm", tag))
        c.create_text(x + w // 2, y, text=text, font=f(10, "bold"), fill=ink, tags=("confirm", tag))
        c.tag_bind(tag, "<Button-1>", lambda _e: self._answer_confirm(approve))
        c.tag_bind(tag, "<Enter>", lambda _e: c.config(cursor="hand2"))
        c.tag_bind(tag, "<Leave>", lambda _e: c.config(cursor=""))

    def _answer_confirm(self, approved: bool) -> None:
        self.c.delete("confirm")
        self._confirmation = None
        if self.on_confirm_response:
            threading.Thread(target=self.on_confirm_response, args=(approved,),
                             daemon=True).start()

    def write_log(self, text: str) -> None:
        self.root.after(0, self._append_log, text)

    def _append_log(self, text: str) -> None:
        raw = (text or "").strip()
        if not raw:
            return
        low = raw.lower()
        stamp = time.strftime("%H:%M")
        t = self.log_text
        t.configure(state="normal")
        if low.startswith(("siz:", "you:")):
            t.insert("end", "Siz  ", "user_head")
            t.insert("end", stamp + "\n", ("user_head", "stamp"))
            t.insert("end", raw.split(":", 1)[1].strip() + "\n", "user")
        elif low.startswith("err:"):
            t.insert("end", raw.split(":", 1)[1].strip() + "\n", "err")
        elif low.startswith("sys:"):
            t.insert("end", raw.split(":", 1)[1].strip() + "\n", "sys")
        else:
            label, _, body = raw.partition(":")
            t.insert("end", " ", "ai_head")
            t.image_create("end", image=self._mini_orb, padx=2)
            t.insert("end", f"  {label.strip().title()}  ", "ai_head")
            t.insert("end", stamp + "\n", ("ai_head", "stamp"))
            t.insert("end", (body.strip() or raw) + "\n", "ai")
        t.see("end")
        t.configure(state="disabled")

    def show_history(self, entries) -> None:
        """Previous conversation, shown once at start-up above the new one."""
        if not entries:
            return

        def render():
            t = self.log_text
            t.configure(state="normal")
            day = time.strftime("%d.%m", time.localtime(entries[0].at))
            t.insert("end", f"Əvvəlki söhbət · {day}\n", "sys")
            name = get_assistant_display_name()
            for e in entries:
                stamp = time.strftime("%H:%M", time.localtime(e.at))
                if e.role == "user":
                    t.insert("end", "Siz  ", "user_head")
                    t.insert("end", stamp + "\n", ("user_head", "stamp"))
                    t.insert("end", e.text + "\n", ("user", "old"))
                else:
                    t.insert("end", " ", "ai_head")
                    t.image_create("end", image=self._mini_orb, padx=2)
                    t.insert("end", f"  {name.title()}  ", "ai_head")
                    t.insert("end", stamp + "\n", ("ai_head", "stamp"))
                    t.insert("end", e.text + "\n", ("ai", "old"))
            t.insert("end", "Yeni sessiya\n", "sys")
            t.see("end")
            t.configure(state="disabled")

        self.root.after(0, render)

    def write_debug(self, text: str, level: str = "INFO") -> None:
        clean = " ".join(str(text or "").split())
        if clean:
            self._debug.append(f"[{time.strftime('%H:%M:%S')}] {level}: {clean}")

    def mark_user_activity(self, active: bool = True) -> None:
        self._user_active_until = time.time() + (1.0 if active else 0.0)

    def set_user_speaking(self, value: bool) -> None:
        self.mark_user_activity(value)

    def play_success_sfx(self) -> None:
        self.root.after(0, self.sound.play_success)

    def play_error_sfx(self) -> None:
        self.root.after(0, self.sound.play_error)

    def announce_whatsapp_incoming(self, sender: str, preview: str = "") -> None:
        sender = " ".join(str(sender or "").split()) or "Naməlum"
        preview = " ".join(str(preview or "").split())
        self.write_log(f"SYS: WhatsApp · {sender}" + (f": {preview}" if preview else " mesaj göndərdi"))

    def announce_notification(self, app: str, title: str, body: str = "") -> None:
        parts = [p for p in (str(app or "").strip(), str(title or "").strip(),
                             str(body or "").strip()) if p]
        self.write_log("SYS: " + " · ".join(parts))

    def bring_to_front(self) -> None:
        def show():
            self.root.deiconify()
            self.root.attributes("-topmost", True)
            self.root.lift()
            self.root.focus_force()
            self.root.after(2500, lambda: self.root.attributes("-topmost", False))

        self.root.after(0, show)

    def wake_up(self) -> None:
        self.bring_to_front()
        self.write_log("SYS: Dinləyirəm.")

    def prompt_for_api_key(self) -> None:
        """Bring the settings dialog up because the current key was rejected."""
        def show():
            self._api_key_ready = False
            self._api_ready_event.clear()
            self._show_settings()

        self.root.after(0, show)

    def wait_for_api_key(self) -> None:
        """Block the caller until a key exists. Event-based, not a poll."""
        self._api_ready_event.wait()

    def call_on_ui_thread(self, fn, timeout: float = 12.0) -> str:
        """Run a Tk operation on the main thread and wait for its result.

        Tools run on worker threads and Tk is not thread-safe.
        """
        if threading.current_thread() is threading.main_thread():
            return fn()
        done = threading.Event()
        holder: list[str] = [""]

        def work():
            try:
                holder[0] = fn()
            except Exception as exc:
                import logging

                logging.getLogger("mira.ui").exception("UI operation failed")
                holder[0] = f"Xəta: {exc}"
            finally:
                done.set()

        self.root.after(0, work)
        if not done.wait(timeout):
            return "UI əməliyyatı vaxt aşımına uğradı."
        return holder[0]
    # Note: a str result (timeout/exception) is a failure for callers that
    # expect (ok, message) tuples — see agent.tools._ui_call.

    # ── Vision (camera + hand control) ───────────────────────────────────────
    # Camera operations return (ok, message) so the tools can report failure
    # honestly; they used to wrap any returned string — errors included — as
    # success.
    def open_camera(self) -> tuple[bool, str]:
        from services.hand_control import hand_control_available, missing_deps_message
        from vision_panel import VisionPanel

        if not hand_control_available():
            return False, missing_deps_message()
        if self._camera_active:
            return True, "Kamera artıq açıqdır."
        self._camera_active = True
        self._camera_gen += 1
        self._vision = VisionPanel(self, on_close=self.close_camera)
        self._layout()
        self._refresh_rail()
        # Opening a webcam blocks for a second or more; doing it here froze the
        # whole window and overran the tool's UI timeout.
        threading.Thread(target=self._start_camera_worker, args=(self._camera_gen,),
                         daemon=True, name="mira-camera-open").start()
        return True, "Kamera açılır. Əl idarəsi bir neçə saniyəyə aktiv olacaq."

    def _start_camera_worker(self, gen: int) -> None:
        from computer.desktop import get_screen_size
        from services.hand_control import HandController, gesture_config_from_app_config
        from services.mira_camera import MiraCamera

        cam = MiraCamera(int(get_app_config_value("camera_device_index", 0) or 0))
        ok, err = cam.start()
        hand = None
        if ok:
            hand = HandController(gesture_config_from_app_config(*get_screen_size()))
            ok, err = hand.start(cam)
        if not ok:
            cam.stop()
            self.write_log(f"SYS: Kamera başlamadı — {err}")
            self.root.after(0, lambda: self._camera_gen == gen and self._vision
                            and self._vision.show_error(err))
            # Only close *this* attempt: the user may have reopened meanwhile.
            self.root.after(3500, lambda: self._camera_gen == gen and self.close_camera())
            return
        if gen != self._camera_gen or not self._camera_active:
            # Closed (or closed and reopened) while this worker was starting:
            # installing it would leave an untracked second hand controller.
            hand.stop()
            cam.stop()
            return
        self._camera, self._hand = cam, hand
        w, h = cam.resolution
        self.write_log(f"SYS: Kamera aktivdir ({w}×{h}) · əl idarəsi açıq")
        self.root.after(0, lambda: self._vision and self._vision.attach(hand))

    def close_camera(self) -> tuple[bool, str]:
        if not self._camera_active:
            return True, "Kamera onsuz da bağlıdır."
        self._camera_active = False
        self._camera_gen += 1
        hand, cam, vision = self._hand, self._camera, self._vision
        self._hand, self._camera, self._vision = None, None, None
        if vision is not None:
            vision.destroy()
        if hand:
            hand.stop()
        if cam:
            cam.stop()
        self._layout()
        self._refresh_rail()
        return True, "Kamera bağlandı, əl idarəsi dayandırıldı."

    def toggle_camera(self) -> tuple[bool, str]:
        return self.close_camera() if self._camera_active else self.open_camera()

    def _toggle_camera_from_ui(self) -> None:
        self.write_log(f"SYS: {self.toggle_camera()[1]}")

    def _on_minimize(self, event) -> None:
        # Hand control is for driving *other* windows; when MIRA is minimised
        # the feed moves to a small floating window instead of disappearing.
        if event.widget is self.root and self._vision is not None:
            self.root.after(50, self._vision.float_out)

    def _on_restore(self, event) -> None:
        if event.widget is self.root and self._vision is not None:
            self._vision.dock_back()

    # ── Interaction ──────────────────────────────────────────────────────────
    def _send_text(self, text: str) -> None:
        if self.on_text_command and text:
            threading.Thread(target=self.on_text_command, args=(text,), daemon=True).start()

    def _submit(self, _event=None) -> None:
        if getattr(self, "_showing_placeholder", False):
            return
        text = self._input_var.get().strip()
        if not text:
            return
        self._input_var.set("")
        if self._confirmation is not None:
            from agent.language import confirmation_answer

            answer = confirmation_answer(text)
            if answer is not None:
                self._answer_confirm(answer)
                return
        self._send_text(text)

    def _cancel_task(self) -> None:
        if self.on_cancel_task:
            threading.Thread(target=self.on_cancel_task, daemon=True).start()

    def _toggle_mute(self) -> None:
        self.muted = not self.muted
        self.write_log(f"SYS: Mikrofon {'bağlandı' if self.muted else 'açıldı'}.")
        self._apply_state()

    def _toggle_pause(self) -> None:
        self.paused = not self.paused
        self.set_state("PAUSED" if self.paused else "LISTENING")
        self.write_log(f"SYS: {'Dayandırıldı' if self.paused else 'Davam edir'}.")
        if self.on_pause_toggle:
            threading.Thread(target=self.on_pause_toggle, args=(self.paused,),
                             daemon=True).start()

    def _toggle_fullscreen(self) -> None:
        self.root.attributes("-fullscreen", not self.root.attributes("-fullscreen"))

    def _bind_keys(self) -> None:
        self.root.bind("<F4>", lambda _e: self._toggle_mute())
        self.root.bind("<F5>", lambda _e: self._toggle_pause())
        self.root.bind("<F11>", lambda _e: self._toggle_fullscreen())
        self.root.bind("<F7>", lambda _e: self._toggle_camera_from_ui())
        self.root.bind("<Escape>", self._on_escape)

    def _on_escape(self, _event=None) -> None:
        """Esc in the input clears what was typed; anywhere else it interrupts:
        stops the running task and cuts MIRA's reply short."""
        if self.root.focus_get() is self._entry and not getattr(self, "_showing_placeholder", False) \
                and self._input_var.get():
            self._input_var.set("")
            return
        if self.on_interrupt:
            threading.Thread(target=self.on_interrupt, daemon=True).start()
        else:
            self._cancel_task()

    def _shutdown(self) -> None:
        self.sound.stop_all()
        if self._camera_active:
            self.close_camera()
        self.root.after(150, os._exit, 0)

    # ── Settings & onboarding ────────────────────────────────────────────────
    def _modal(self, title: str, w: int, h: int) -> tk.Toplevel:
        win = tk.Toplevel(self.root)
        win.title(title)
        win.configure(bg=CARD)
        win.transient(self.root)
        win.resizable(False, False)
        self.root.update_idletasks()
        x = self.root.winfo_rootx() + (self.root.winfo_width() - w) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - h) // 3
        win.geometry(f"{w}x{h}+{max(0, x)}+{max(0, y)}")
        return win

    @staticmethod
    def _entry_field(parent, value: str = "", *, secret: bool = False,
                     center: bool = False) -> tk.Entry:
        e = tk.Entry(parent, bg=CARD_RAISED, fg=TEXT, insertbackground=ACCENT, bd=0, font=f(11),
                     highlightthickness=1, highlightbackground=BORDER, highlightcolor=BLUE,
                     show="•" if secret else "", justify="center" if center else "left")
        if value:
            e.insert(0, value)
        return e

    @staticmethod
    def _primary_button(parent, text: str, command) -> tk.Label:
        b = tk.Label(parent, text=text, bg=BLUE, fg="#ffffff", font=f(10, "bold"),
                     padx=26, pady=9, cursor="hand2")
        b.bind("<Button-1>", lambda _e: command())
        b.bind("<Enter>", lambda _e: b.config(bg="#6aa2ff"))
        b.bind("<Leave>", lambda _e: b.config(bg=BLUE))
        return b

    def _show_onboarding(self) -> None:
        win = self._modal("Xoş gəldiniz", 460, 300)
        tk.Label(win, text="Asistanınızın adı", bg=CARD, fg=TEXT, font=fd(16, "bold")).pack(pady=(30, 6))
        tk.Label(win, text="Bu adla sizə müraciət edəcək.", bg=CARD, fg=TEXT_MUTED, font=f(10)).pack()
        entry = self._entry_field(win, "Mira", center=True)
        entry.pack(fill="x", padx=50, pady=18, ipady=8)
        entry.focus_set()
        error = tk.Label(win, text="", bg=CARD, fg=RED, font=f(9))
        error.pack()

        def save():
            ok, err = try_set_assistant_name(entry.get().strip())
            if not ok:
                error.config(text=err)
                return
            self.root.title(get_assistant_display_name())
            win.destroy()
            self._layout()
            if self.on_assistant_rename:
                threading.Thread(target=self.on_assistant_rename, daemon=True).start()
            if not self._api_key_ready:
                self.root.after(150, self._show_settings)

        self._primary_button(win, "Başla", save).pack(pady=14)
        entry.bind("<Return>", lambda _e: save())

    def _show_settings(self) -> None:
        if self._settings_win is not None and self._settings_win.winfo_exists():
            self._settings_win.lift()
            return
        win = self._modal("Tənzimləmələr", 520, 500)
        self._settings_win = win
        cfg = load_app_config()

        def field(label: str, value: str, secret: bool = False) -> tk.Entry:
            tk.Label(win, text=label, bg=CARD, fg=TEXT_MUTED, font=f(9, "bold")).pack(
                anchor="w", padx=32, pady=(14, 5))
            e = self._entry_field(win, value, secret=secret)
            e.pack(fill="x", padx=32, ipady=7)
            return e

        tk.Label(win, text="Tənzimləmələr", bg=CARD, fg=TEXT, font=fd(16, "bold")).pack(
            anchor="w", padx=32, pady=(22, 0))
        name_entry = field("Asistanın adı", str(cfg.get("assistant_name", "") or ""))
        key_entry = field("Gemini API açarı", str(cfg.get("gemini_api_key", "") or ""), True)

        env_key = os.environ.get("MIRA_GEMINI_API_KEY", "")
        tk.Label(win, bg=CARD, fg=TEXT_FAINT, font=f(8), justify="left",
                 text=("Açar .env faylından oxunur — burada dəyişmək lazım deyil."
                       if env_key else
                       "Daha təhlükəsiz: açarı .env faylında MIRA_GEMINI_API_KEY kimi saxlayın.")
                 ).pack(anchor="w", padx=32, pady=(5, 0))

        tk.Label(win, text="Səs", bg=CARD, fg=TEXT_MUTED, font=f(9, "bold")).pack(
            anchor="w", padx=32, pady=(16, 5))
        voice_var = tk.StringVar(value=str(cfg.get("voice", "Aoede") or "Aoede"))
        hint = tk.Label(win, text=VOICE_HINTS.get(voice_var.get(), ""), bg=CARD,
                        fg=TEXT_FAINT, font=f(9))
        menu = tk.OptionMenu(win, voice_var, *VOICES,
                             command=lambda v: hint.config(text=VOICE_HINTS.get(v, "")))
        menu.config(bg=CARD_RAISED, fg=TEXT, activebackground="#24406b", activeforeground=TEXT,
                    bd=0, highlightthickness=1, highlightbackground=BORDER, font=f(10), anchor="w")
        menu["menu"].config(bg=CARD_RAISED, fg=TEXT, activebackground="#24406b",
                            activeforeground=TEXT, font=f(10))
        menu.pack(fill="x", padx=32)
        hint.pack(anchor="w", padx=32, pady=(4, 0))

        confirm_var = tk.BooleanVar(value=bool(cfg.get("confirm_sensitive_actions", True)))
        tk.Checkbutton(
            win, text="Mesaj göndərmə kimi əməliyyatlardan əvvəl təsdiq istə",
            variable=confirm_var, bg=CARD, fg=TEXT_MUTED, selectcolor=CARD_RAISED,
            activebackground=CARD, activeforeground=TEXT, font=f(9), bd=0,
            highlightthickness=0, anchor="w"
        ).pack(anchor="w", padx=28, pady=(14, 0))

        status = tk.Label(win, text="", bg=CARD, fg=RED, font=f(9))
        status.pack(pady=(6, 0))

        old_voice = str(cfg.get("voice", "Aoede") or "Aoede")
        old_name = str(cfg.get("assistant_name", "") or "")

        def save():
            name = name_entry.get().strip()
            if name and name != old_name:
                ok, err = try_set_assistant_name(name)
                if not ok:
                    status.config(text=err)
                    return
            key = key_entry.get().strip()
            save_app_config({
                "gemini_api_key": key,
                "voice": voice_var.get(),
                "confirm_sensitive_actions": bool(confirm_var.get()),
            })
            self.root.title(get_assistant_display_name())
            if key or env_key:
                self._api_key_ready = True
                self._api_ready_event.set()
            win.destroy()
            self._settings_win = None
            self._layout()
            self.write_log("SYS: Tənzimləmələr yadda saxlanıldı.")
            # A new session (and a fresh greeting) only when the voice or the
            # name changed; saving anything else used to restart the chat.
            if voice_var.get() != old_voice and self.on_voice_change:
                threading.Thread(target=self.on_voice_change,
                                 args=(voice_var.get(),), daemon=True).start()
            elif name and name != old_name and self.on_assistant_rename:
                threading.Thread(target=self.on_assistant_rename, daemon=True).start()

        self._primary_button(win, "Yadda saxla", save).pack(pady=16)


# Backwards-compatible alias — some modules refer to the assistant by name.
JarvisUI = MiraUI
