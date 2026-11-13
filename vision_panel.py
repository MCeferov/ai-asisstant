"""Vision panel — the camera as a calm, docked card, plus a floating mini view.

States:
* docked   — a card on the right of the main window (normal or expanded);
* collapsed — just a status chip in the main header, no video rendered;
* floating — a small always-on-top window, used when MIRA is minimised so
  hand control can drive other apps while the feed stays visible.

The picture is clean: no tint, scanlines or overlays besides the hand
reticle. Frames are resized and corner-rounded on the hand-tracking thread
(VisionRenderer); the Tk side only pastes them into one reused PhotoImage.
"""

from __future__ import annotations

import tkinter as tk

import numpy as np
from PIL import Image, ImageDraw, ImageTk

import ui_assets as A
from ui import ACCENT, AMBER, GREEN, IC, RED, TEXT, TEXT_FAINT, TEXT_MUTED, f, fd, fi

REFRESH_MS = 40
KEY = "#010203"                      # transparent colour of the floating window

GESTURES = (
    ("move", "Açıq ovuc", "Kursor"),
    ("pinch", "Baş + şəhadət, qısa", "Klik"),
    ("drag", "Sıxıb saxla", "Sürüklə"),
    ("rpinch", "Baş + orta barmaq", "Sağ klik"),
    ("scroll", "İki barmaq yuxarı", "Sürüşdür"),
    ("pause", "Yumruq", "Pauza"),
)

STATUS = {
    "none": ("Əl axtarılır", TEXT_MUTED), "lost": ("Əl görünmür", TEXT_MUTED),
    "move": ("Əl izlənir", GREEN), "pinch": ("Klik", AMBER), "rpinch": ("Sağ klik", AMBER),
    "drag": ("Sürükləmə", AMBER), "scroll": ("Sürüşdürmə", GREEN), "pause": ("Pauza", ACCENT),
}


class VisionRenderer:
    """Resize + round corners, on the tracking thread. Target can change live."""

    def __init__(self):
        self._spec: tuple | None = None          # (w, h, bg_rgb, mask) swapped atomically

    def set_target(self, w: int, h: int, bg: tuple, radius: int = 16) -> None:
        mask = Image.new("L", (w * 3, h * 3), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, w * 3 - 1, h * 3 - 1), radius * 3, fill=255)
        alpha = np.asarray(mask.resize((w, h), Image.LANCZOS), np.float32)[..., None] / 255.0
        self._spec = (w, h, np.array(bg, np.float32), alpha)

    @property
    def size(self) -> tuple[int, int] | None:
        spec = self._spec
        return (spec[0], spec[1]) if spec else None

    def __call__(self, rgb: np.ndarray, mode: str, fps: float, error: str = ""):
        import cv2

        spec = self._spec
        if spec is None:
            return None
        w, h, bg, alpha = spec
        src_h, src_w = rgb.shape[:2]
        # Fill the target (cover), cropping the overflow — no letterbox bars.
        scale = max(w / src_w, h / src_h)
        nw, nh = int(src_w * scale + 0.5), int(src_h * scale + 0.5)
        frame = cv2.resize(rgb, (nw, nh), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
        x0, y0 = (nw - w) // 2, (nh - h) // 2
        frame = frame[y0:y0 + h, x0:x0 + w].astype(np.float32)
        # Only a gentle lift for a dark room; otherwise the image is untouched.
        mean = float(frame.mean())
        if 0 < mean < 70:
            frame *= min(1.6, 80.0 / mean)
        out = frame * alpha + bg * (1 - alpha)
        return Image.fromarray(np.clip(out, 0, 255).astype(np.uint8), "RGB")


class VisionPanel:
    NORMAL_W, EXPANDED_W = 500, 720

    def __init__(self, ui, on_close):
        self.ui = ui
        self.c = ui.c
        self._on_close = on_close
        self._hand = None
        self._error = ""
        self._mode_shown = None
        self._expanded = False
        self._collapsed = False
        self._floating: FloatingVision | None = None
        self._last_seq = -1
        self._photo = None
        self._video_item = None
        self._box = None
        self.renderer = VisionRenderer()

    # ── Geometry ─────────────────────────────────────────────────────────────
    def dock_width(self) -> int:
        if self._collapsed or self._floating is not None:
            return 0
        return self.EXPANDED_W if self._expanded else self.NORMAL_W

    def layout(self, box) -> None:
        """Redraw for a new docked box, or as a header chip when box is None."""
        c = self.c
        c.delete("vision")
        self._video_item = None
        self._mode_shown = None
        self._box = box
        if box is None:
            if self._floating is None:
                self._draw_chip()
            return
        x0, y0, x1, y1 = box
        w = x1 - x0

        title = c.create_text(x0 + 26, y0 + 34, text="Görmə", anchor="w", font=fd(15, "bold"),
                              fill=TEXT, tags=("vision",))
        sx = c.bbox(title)[2] + 14
        c.create_oval(sx, y0 + 30, sx + 8, y0 + 38, fill=TEXT_FAINT, outline="",
                      tags=("vision", "vision_dot"))
        c.create_text(sx + 16, y0 + 34, text="Kamera açılır…", anchor="w", font=f(9),
                      fill=TEXT_MUTED, tags=("vision", "vision_status"))
        self._icon("v_min", x1 - 64, y0 + 34, IC["minimize"], self.collapse)
        self._icon("v_close", x1 - 32, y0 + 34, IC["close"], self._on_close)

        vx0, vy0 = x0 + 18, y0 + 62
        vw = w - 36
        vh = max(160, min(int(vw * 3 / 4), (y1 - y0) - 62 - 330))
        self.renderer.set_target(vw, vh, A.CARD, radius=16)
        blank = Image.new("RGB", (vw, vh), A.CARD)
        ImageDraw.Draw(blank).rounded_rectangle((0, 0, vw - 1, vh - 1), 16, fill=(18, 28, 48))
        self._photo = ImageTk.PhotoImage(blank)
        self._last_seq = -1
        self._video_item = c.create_image(vx0, vy0, image=self._photo, anchor="nw", tags=("vision",))
        c.create_text(vx0 + vw // 2, vy0 + vh // 2, text="Kamera hazırlanır…", font=f(10),
                      fill=TEXT_FAINT, tags=("vision", "vision_wait"))

        # Controls under the video.
        by = vy0 + vh + 30
        bx = vx0
        bx += self._button("v_look", bx, by, IC["eye"], "Mənə bax",
                           lambda: self.ui._send_text("Mənə bax, nə görürsən?"), primary=True) + 8
        bx += self._button("v_size", bx, by, IC["collapse"] if self._expanded else IC["expand"],
                           "Kiçilt" if self._expanded else "Böyüt", self.toggle_expand) + 8
        self._button("v_float", bx, by, IC["popout"], "Ayrı pəncərə", self.float_out)

        # Gesture guide: what each hand pose does; the active one lights up.
        gy = by + 42
        c.create_text(vx0, gy, text="ƏL JESTLƏRİ", anchor="w", font=f(8, "bold"), fill=TEXT_FAINT,
                      tags=("vision",))
        col_w = vw // 2
        for i, (mode, pose, action) in enumerate(GESTURES):
            gx = vx0 + (i % 2) * col_w
            gyy = gy + 26 + (i // 2) * 26
            c.create_oval(gx, gyy - 3, gx + 6, gyy + 3, fill=TEXT_FAINT, outline="",
                          tags=("vision", f"g_dot_{mode}"))
            c.create_text(gx + 14, gyy, text=action, anchor="w", font=f(9, "bold"), fill=TEXT_MUTED,
                          tags=("vision", f"g_act_{mode}"))
            c.create_text(gx + 100, gyy, text=pose, anchor="w", font=f(9), fill=TEXT_FAINT,
                          tags=("vision", f"g_pose_{mode}"))
        card_bottom = gy + 26 + 2 * 26 + 24
        self.ui._draw_card("vision", (x0, y0, x1, card_bottom), radius=24, tags=("vision", "v_card"))

        # Sensor facts, in their own small card: the space below is used, not empty.
        sy0 = card_bottom + 16
        if y1 - sy0 > 120:
            rows = [("Kamera", "sensor_cam", "—"), ("Əl izləmə", "sensor_hand", "Gözləyir"),
                    ("AI görmə", "sensor_ai", "„Mənə bax“ deyin — kadr yalnız o zaman göndərilir")]
            sy1 = sy0 + 34 + len(rows) * 30
            c.create_text(x0 + 26, sy0 + 26, text="SENSOR", anchor="w", font=f(8, "bold"),
                          fill=TEXT_FAINT, tags=("vision",))
            for k, (label, tag, value) in enumerate(rows):
                ry = sy0 + 56 + k * 30
                c.create_text(x0 + 26, ry, text=label, anchor="w", font=f(9), fill=TEXT_MUTED,
                              tags=("vision",))
                c.create_text(x0 + 130, ry, text=value, anchor="w", font=f(9), fill=TEXT,
                              width=w - 156, tags=("vision", tag))
            self.ui._draw_card("vision_sensor", (x0, sy0, x1, sy1 + 10), radius=20,
                               tags=("vision", "v_card"))
        # Card surfaces go just above the window background, under their content.
        c.tag_raise("vision")
        c.tag_lower("v_card")
        c.tag_raise("v_card", "bg")
        if self._hand is not None:
            self._hand.renderer = self.renderer
        self._update_sensor()

    def _update_sensor(self) -> None:
        cam = self.ui._camera
        hand = self._hand
        if cam is not None and cam.resolution[0]:
            fps = f" · {hand.get_status().fps:.0f} FPS" if hand is not None else ""
            self.c.itemconfig("sensor_cam", text=f"{cam.resolution[0]}×{cam.resolution[1]}{fps}")
        self.c.itemconfig("sensor_hand", text="Aktiv — siçanı idarə edir" if hand is not None
                          else "Başladılır…")

    def _draw_chip(self) -> None:
        """Collapsed: a status chip in the main card; click to expand."""
        c = self.c
        x0, y0, x1, _ = self.ui._main
        x, y = x1 - 26 - 220, y0 + 80
        c.create_image(x, y, image=self.ui._img("v_chip", A.pill(220, 34, (255, 255, 255, 14),
                                                                  (255, 255, 255, 30))),
                       anchor="w", tags=("vision", "v_chip"))
        c.create_text(x + 18, y, text=IC["camera"], font=fi(11), fill=ACCENT, tags=("vision", "v_chip"))
        c.create_oval(x + 38, y - 4, x + 46, y + 4, fill=TEXT_FAINT, outline="",
                      tags=("vision", "v_chip", "vision_dot"))
        label = c.create_text(x + 54, y, text="Görmə", anchor="w", font=f(9, "bold"), fill=TEXT,
                              tags=("vision", "v_chip"))
        c.create_text(c.bbox(label)[2] + 8, y, text="", anchor="w", font=f(9), fill=TEXT_MUTED,
                      tags=("vision", "v_chip", "vision_status"))
        c.tag_bind("v_chip", "<Button-1>", lambda _e: self.expand_from_chip())
        c.tag_bind("v_chip", "<Enter>", lambda _e: c.config(cursor="hand2"))
        c.tag_bind("v_chip", "<Leave>", lambda _e: c.config(cursor=""))
        c.tag_raise("vision")
        if self._hand is not None:
            self._hand.renderer = None               # nothing to show → nothing to render

    def _button(self, tag, x, y, glyph, label, command, primary=False) -> int:
        c = self.c
        tid = c.create_text(x + 38, y, text=label, anchor="w", font=f(9, "bold"),
                            fill="#ffffff" if primary else TEXT_MUTED, tags=("vision", tag))
        x0, _, x1, _ = c.bbox(tid)
        w = int(x1 - x0 + 58)
        if primary:
            normal, hover = A.pill(w, 36, (76, 141, 255, 255)), A.pill(w, 36, (106, 162, 255, 255))
        else:
            normal = A.pill(w, 36, (255, 255, 255, 12), (255, 255, 255, 30))
            hover = A.pill(w, 36, (95, 212, 255, 30), (95, 212, 255, 90))
        n, h = self.ui._img(f"{tag}_n", normal), self.ui._img(f"{tag}_h", hover)
        bg = c.create_image(x, y, image=n, anchor="w", tags=("vision", tag))
        c.create_text(x + 20, y, text=glyph, font=fi(11), fill="#ffffff" if primary else TEXT_MUTED,
                      tags=("vision", tag))
        c.tag_lower(bg, tid)
        c.tag_bind(tag, "<Enter>", lambda _e: (c.itemconfig(bg, image=h), c.config(cursor="hand2")))
        c.tag_bind(tag, "<Leave>", lambda _e: (c.itemconfig(bg, image=n), c.config(cursor="")))
        c.tag_bind(tag, "<Button-1>", lambda _e: command())
        return w

    def _icon(self, tag, cx, cy, glyph, command) -> None:
        c = self.c
        c.create_text(cx, cy, text=glyph, font=fi(11), fill=TEXT_MUTED, tags=("vision", tag))
        c.tag_bind(tag, "<Enter>", lambda _e: (c.itemconfig(tag, fill=TEXT), c.config(cursor="hand2")))
        c.tag_bind(tag, "<Leave>", lambda _e: (c.itemconfig(tag, fill=TEXT_MUTED), c.config(cursor="")))
        c.tag_bind(tag, "<Button-1>", lambda _e: command())

    # ── Modes ────────────────────────────────────────────────────────────────
    def toggle_expand(self) -> None:
        self._expanded = not self._expanded
        self.ui._layout()

    def collapse(self) -> None:
        self._collapsed = True
        self.ui._layout()

    def expand_from_chip(self) -> None:
        self._collapsed = False
        self.ui._layout()

    def float_out(self) -> None:
        if self._floating is not None:
            return
        self._floating = FloatingVision(self.ui.root, self.renderer, on_dock=self.dock_back,
                                        on_close=self._on_close)
        # Collapsed mode switched rendering off; the floating view needs it.
        if self._hand is not None:
            self._hand.renderer = self.renderer
        self.ui._layout()

    def dock_back(self) -> None:
        if self._floating is None:
            return
        self._floating.destroy()
        self._floating = None
        self.ui._layout()

    # ── Live updates ─────────────────────────────────────────────────────────
    def attach(self, hand) -> None:
        self._hand = hand
        if self._box is not None or self._floating is not None:
            hand.renderer = self.renderer
        self._refresh()

    def show_error(self, text: str) -> None:
        self._error = text
        self.c.itemconfig("vision_status", text=f"Xəta: {text}"[:60], fill=RED)
        self.c.itemconfig("vision_dot", fill=RED)

    def destroy(self) -> None:
        if self._hand is not None:
            self._hand.renderer = None
        self._hand = None
        if self._floating is not None:
            self._floating.destroy()
            self._floating = None
        self.c.delete("vision")

    def _refresh(self) -> None:
        hand = self._hand
        if hand is None:
            return
        st = hand.get_status()
        if st.mode != self._mode_shown:
            self._mode_shown = st.mode
            label, colour = STATUS.get(st.mode, (st.mode, TEXT_MUTED))
            c = self.c
            c.itemconfig("vision_status", text=label, fill=colour)
            c.itemconfig("vision_dot", fill=colour)
            for mode, *_ in GESTURES:
                on = mode == st.mode
                c.itemconfig(f"g_dot_{mode}", fill=colour if on else TEXT_FAINT)
                c.itemconfig(f"g_act_{mode}", fill=TEXT if on else TEXT_MUTED)
                c.itemconfig(f"g_pose_{mode}", fill=TEXT_MUTED if on else TEXT_FAINT)
            if self._floating is not None:
                self._floating.set_status(label, colour)
        self._tick = getattr(self, "_tick", 0) + 1
        if self._tick % 25 == 0:
            self._update_sensor()
        seq, picture = hand.get_preview_rgb()
        if isinstance(picture, Image.Image) and seq != self._last_seq:
            target = self._floating.photo if self._floating is not None else self._photo
            if target is not None and (target.width(), target.height()) == picture.size:
                target.paste(picture)
                self._last_seq = seq
                self.c.delete("vision_wait")
        self.ui.root.after(REFRESH_MS, self._refresh)


class FloatingVision:
    """Small always-on-top view with rounded corners (transparent key colour)."""

    W, H, HEAD = 384, 288, 46

    def __init__(self, root: tk.Tk, renderer: VisionRenderer, on_dock, on_close):
        self._renderer = renderer
        win = tk.Toplevel(root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg=KEY)
        try:
            win.attributes("-transparentcolor", KEY)
        except tk.TclError:
            pass
        self.win = win
        total_w, total_h = self.W + 16, self.H + self.HEAD + 12
        c = tk.Canvas(win, width=total_w, height=total_h, bg=KEY, highlightthickness=0, bd=0)
        c.pack()
        self.c = c
        bg = Image.new("RGB", (total_w, total_h), A.hex_rgb(KEY))
        surface = A.card(total_w, total_h, radius=20, shadow=False)
        bg.paste(surface, (0, 0), surface)
        self._bg = ImageTk.PhotoImage(bg)
        c.create_image(0, 0, image=self._bg, anchor="nw")
        c.create_oval(18, 19, 26, 27, fill=TEXT_FAINT, outline="", tags=("dot",))
        title = c.create_text(34, 23, text="Görmə", anchor="w", font=f(10, "bold"), fill=TEXT)
        c.create_text(c.bbox(title)[2] + 10, 23, text="", anchor="w", font=f(9), fill=TEXT_MUTED,
                      tags=("status",))
        for tag, x, glyph, cmd in (("dock", total_w - 52, IC["popout"], on_dock),
                                   ("close", total_w - 22, IC["close"], on_close)):
            c.create_text(x, 23, text=glyph, font=fi(10), fill=TEXT_MUTED, tags=(tag,))
            c.tag_bind(tag, "<Button-1>", lambda _e, fn=cmd: fn())
            c.tag_bind(tag, "<Enter>", lambda _e, t=tag: c.itemconfig(t, fill=TEXT))
            c.tag_bind(tag, "<Leave>", lambda _e, t=tag: c.itemconfig(t, fill=TEXT_MUTED))
        renderer.set_target(self.W, self.H, A.CARD, radius=14)
        self.photo = ImageTk.PhotoImage(Image.new("RGB", (self.W, self.H), A.CARD))
        c.create_image(8, self.HEAD, image=self.photo, anchor="nw")
        self._drag = (0, 0)
        c.bind("<ButtonPress-1>", lambda e: setattr(self, "_drag", (e.x, e.y)))
        c.bind("<B1-Motion>", self._move)
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        win.geometry(f"{total_w}x{total_h}+{sw - total_w - 20}+{sh - total_h - 70}")

    def _move(self, e) -> None:
        dx, dy = self._drag
        self.win.geometry(f"+{self.win.winfo_x() + e.x - dx}+{self.win.winfo_y() + e.y - dy}")

    def set_status(self, text: str, colour: str) -> None:
        self.c.itemconfig("status", text=text, fill=colour)
        self.c.itemconfig("dot", fill=colour)

    def destroy(self) -> None:
        self.win.destroy()

