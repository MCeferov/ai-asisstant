"""Webcam hand tracking → desktop mouse.

Two parts, split so the part that decides things can be tested without a
camera:

* ``GestureEngine`` — a pure function of (hand landmarks, time) → cursor
  position + mouse events. No camera, no OS calls.
* ``HandController`` — the worker thread: takes each *new* camera frame, runs
  MediaPipe on it, feeds the engine and applies the result through
  ``computer.input`` (the same SendInput layer the agent uses, so cursor
  coordinates are DPI-consistent with everything else).

Gestures (mirrored selfie view):

* open hand            → cursor follows the knuckles
* thumb + index pinch  → short: left click · hold ≥0.35 s: drag
* thumb + middle pinch → right click
* index + middle up (✌) → scroll: move the hand up/down
* fist                 → pause: the cursor stays where it is

Why the knuckles and not the index fingertip: pinching moves the fingertip
toward the thumb, so a fingertip-driven cursor jumps away from the target at
the exact moment of the click. The knuckles barely move during a pinch.
"""

from __future__ import annotations

import logging
import math
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger("mira.hand")

try:
    import cv2  # type: ignore[reportMissingImports]
    HAS_CV2 = True
except ImportError:
    HAS_CV2 = False
    cv2 = None  # type: ignore

try:
    import mediapipe as mp  # type: ignore[reportMissingImports]
    HAS_MP = True
except ImportError:
    HAS_MP = False
    mp = None  # type: ignore

MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/"
    "hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task"
)
MODEL_PATH = Path(__file__).resolve().parent / "models" / "hand_landmarker.task"

# MediaPipe hand landmark indices.
WRIST = 0
THUMB_TIP = 4
INDEX_MCP, INDEX_PIP, INDEX_TIP = 5, 6, 8
MIDDLE_MCP, MIDDLE_PIP, MIDDLE_TIP = 9, 10, 12
RING_PIP, RING_TIP = 14, 16
PINKY_PIP, PINKY_TIP = 18, 20


# Hand-landmark inference does not get better above this width (the model
# resizes internally); downscaling first halves the per-frame colour work.
PROCESS_WIDTH = 640
# Preview delivered to the UI, already RGB and resized, so the Tk thread only
# wraps bytes into an image.
PREVIEW_SIZE = (440, 330)
# With no hand in view MediaPipe runs its full-frame palm detector on every
# frame: ~75 % of a core at 30 FPS (measured). Searching 8× a second costs a
# fraction of that and adds at most 125 ms before a raised hand is picked up.
SEARCH_INTERVAL_SEC = 0.125
SEARCH_AFTER_LOST_SEC = 1.0

Point = tuple[float, float]


def hand_control_available() -> bool:
    return HAS_CV2 and HAS_MP


def missing_deps_message() -> str:
    parts = [name for name, ok in (("opencv-python", HAS_CV2), ("mediapipe", HAS_MP)) if not ok]
    return "Quraşdırın: pip install " + " ".join(parts) if parts else ""


def ensure_hand_model() -> Path:
    if MODEL_PATH.exists() and MODEL_PATH.stat().st_size > 1000:
        return MODEL_PATH
    MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
    logger.info("Hand model downloading: %s", MODEL_PATH)
    urllib.request.urlretrieve(MODEL_URL, MODEL_PATH)
    return MODEL_PATH


# ── Filtering ────────────────────────────────────────────────────────────────

class OneEuroFilter:
    """Adaptive low-pass filter (Casiez et al., CHI 2012).

    A fixed exponential average forces a choice between jitter (when the hand
    is still) and lag (when it moves). One Euro raises its cutoff with speed:
    heavy smoothing while aiming, almost none while sweeping across the screen.
    """

    def __init__(self, min_cutoff: float = 1.0, beta: float = 0.01, d_cutoff: float = 1.0):
        self.min_cutoff = min_cutoff
        self.beta = beta
        self.d_cutoff = d_cutoff
        self._x: float | None = None
        self._dx = 0.0
        self._t = 0.0

    @staticmethod
    def _alpha(cutoff: float, dt: float) -> float:
        tau = 1.0 / (2.0 * math.pi * cutoff)
        return 1.0 / (1.0 + tau / dt)

    def reset(self) -> None:
        self._x = None

    def __call__(self, x: float, t: float) -> float:
        if self._x is None:
            self._x, self._dx, self._t = x, 0.0, t
            return x
        dt = max(1e-3, t - self._t)
        self._t = t
        dx = (x - self._x) / dt
        a_d = self._alpha(self.d_cutoff, dt)
        self._dx = a_d * dx + (1 - a_d) * self._dx
        cutoff = self.min_cutoff + self.beta * abs(self._dx)
        a = self._alpha(cutoff, dt)
        self._x = a * x + (1 - a) * self._x
        return self._x


# ── Gesture engine (pure) ────────────────────────────────────────────────────

@dataclass(frozen=True)
class GestureConfig:
    screen_w: int
    screen_h: int
    # Fraction of the camera frame ignored on each side. The remaining centre
    # box maps to the whole screen, so the corners are reachable without
    # pushing the hand out of the frame, where tracking is lost.
    frame_margin: float = 0.18
    mirror: bool = False
    # Pinch thresholds as a fraction of palm size (wrist → middle knuckle),
    # so they hold at any distance from the camera.
    pinch_on: float = 0.30
    pinch_off: float = 0.45
    drag_hold_sec: float = 0.35
    # Cursor stays put this long after a click so releasing the pinch does not
    # drag the pointer off the target.
    settle_sec: float = 0.15
    lost_release_sec: float = 0.5
    min_cutoff: float = 1.0
    beta: float = 0.007
    scroll_deadzone: float = 0.035
    scroll_speed: float = 45.0  # notches per second per unit of displacement


@dataclass
class GestureOutput:
    cursor: tuple[int, int] | None = None
    events: list[tuple[str, ...]] = field(default_factory=list)
    mode: str = "none"   # none | move | pinch | rpinch | drag | scroll | pause | lost
    pinch: float = 1.0   # thumb–index distance / palm size


def _dist(a: Point, b: Point, aspect: float) -> float:
    return math.hypot((a[0] - b[0]) * aspect, a[1] - b[1])


class GestureEngine:
    """Turns successive hand poses into cursor positions and mouse events.

    Events are tuples: ("down", button) ("up", button) ("click", button)
    ("scroll", notches). The engine never touches the OS.
    """

    # Consecutive frames a pinch must be seen (or released) before it counts,
    # so a single noisy frame cannot click or drop a drag.
    CONFIRM_FRAMES = 2

    def __init__(self, config: GestureConfig):
        self.cfg = config
        self._fx = OneEuroFilter(config.min_cutoff, config.beta)
        self._fy = OneEuroFilter(config.min_cutoff, config.beta)
        self._cursor: tuple[int, int] | None = None
        self._state = "idle"          # idle | press_left | press_right | drag
        self._press_t0 = 0.0
        self._press_frames = 0
        self._release_frames = 0
        self._settle_until = 0.0
        self._last_seen = 0.0
        self._scroll_ref: float | None = None
        self._scroll_acc = 0.0
        self._last_t = 0.0

    @property
    def dragging(self) -> bool:
        return self._state == "drag"

    # -- geometry --
    def _to_screen(self, x: float, y: float) -> tuple[float, float]:
        m = self.cfg.frame_margin
        span = max(0.2, 1.0 - 2.0 * m)
        if self.cfg.mirror:
            x = 1.0 - x
        nx = min(1.0, max(0.0, (x - m) / span))
        ny = min(1.0, max(0.0, (y - m) / span))
        return nx * (self.cfg.screen_w - 1), ny * (self.cfg.screen_h - 1)

    @staticmethod
    def _anchor(p: list[Point]) -> Point:
        return ((p[INDEX_MCP][0] + p[MIDDLE_MCP][0]) / 2,
                (p[INDEX_MCP][1] + p[MIDDLE_MCP][1]) / 2)

    @staticmethod
    def _finger_ratio(p: list[Point], tip: int, pip: int, aspect: float) -> float:
        """Tip-to-wrist over pip-to-wrist: >1.15 extended, <0.9 curled."""
        return _dist(p[WRIST], p[tip], aspect) / max(1e-6, _dist(p[WRIST], p[pip], aspect))

    # -- main entry points --
    def lost(self, t: float) -> GestureOutput:
        out = GestureOutput(cursor=self._cursor, mode="lost")
        self._press_frames = 0
        self._scroll_ref = None
        if self._state in ("press_left", "press_right"):
            self._state = "idle"            # an unfinished pinch is not a click
        elif self._state == "drag" and t - self._last_seen > self.cfg.lost_release_sec:
            # Never leave the button held down because the hand left the frame.
            out.events.append(("up", "left"))
            self._state = "idle"
        if t - self._last_seen > self.cfg.lost_release_sec:
            self._fx.reset()
            self._fy.reset()
        return out

    def update(self, points: list[Point], t: float, aspect: float = 4 / 3) -> GestureOutput:
        cfg = self.cfg
        self._last_seen = t
        dt = max(1e-3, t - self._last_t) if self._last_t else 1 / 30
        self._last_t = t

        palm = max(1e-6, _dist(points[WRIST], points[MIDDLE_MCP], aspect))
        pinch_l = _dist(points[THUMB_TIP], points[INDEX_TIP], aspect) / palm
        pinch_r = _dist(points[THUMB_TIP], points[MIDDLE_TIP], aspect) / palm
        index = self._finger_ratio(points, INDEX_TIP, INDEX_PIP, aspect)
        middle = self._finger_ratio(points, MIDDLE_TIP, MIDDLE_PIP, aspect)
        ring = self._finger_ratio(points, RING_TIP, RING_PIP, aspect)
        pinky = self._finger_ratio(points, PINKY_TIP, PINKY_PIP, aspect)

        fist = max(index, middle, ring, pinky) < 0.9
        two_up = index > 1.15 and middle > 1.15 and ring < 0.9 and pinky < 0.9

        ax, ay = self._anchor(points)
        sx, sy = self._to_screen(ax, ay)
        out = GestureOutput(pinch=pinch_l)

        # -- pinch state machine (takes priority over poses while engaged) --
        if self._state == "idle" and not fist:
            # Touching the middle fingertip brings the index tip close too, so
            # the decision is "which fingertip is the thumb on", not two
            # independent thresholds.
            if min(pinch_l, pinch_r) < cfg.pinch_on:
                self._press_frames += 1
                if self._press_frames >= self.CONFIRM_FRAMES:
                    self._state = "press_left" if pinch_l <= pinch_r else "press_right"
                    self._press_t0 = t
            else:
                self._press_frames = 0
            self._release_frames = 0

        elif self._state in ("press_left", "drag"):
            if pinch_l > cfg.pinch_off:
                self._release_frames += 1
            else:
                self._release_frames = 0
            released = self._release_frames >= self.CONFIRM_FRAMES
            if self._state == "press_left":
                if released:
                    out.events.append(("click", "left"))
                    self._finish_press(t)
                elif t - self._press_t0 >= cfg.drag_hold_sec:
                    out.events.append(("down", "left"))
                    self._state = "drag"
            elif released:
                out.events.append(("up", "left"))
                self._finish_press(t)

        elif self._state == "press_right":
            if pinch_r > cfg.pinch_off:
                self._release_frames += 1
                if self._release_frames >= self.CONFIRM_FRAMES:
                    out.events.append(("click", "right"))
                    self._finish_press(t)
            else:
                self._release_frames = 0

        # -- cursor / mode --
        if self._state in ("press_left", "press_right"):
            # Frozen on the target while the click is decided.
            out.mode = "pinch" if self._state == "press_left" else "rpinch"
        elif self._state == "drag":
            out.mode = "drag"
            self._cursor = (int(self._fx(sx, t)), int(self._fy(sy, t)))
        elif fist:
            out.mode = "pause"
            self._scroll_ref = None
        elif two_up:
            out.mode = "scroll"
            out.events.extend(self._scroll(ay, dt))
        else:
            self._scroll_ref = None
            out.mode = "move"
            fx, fy = self._fx(sx, t), self._fy(sy, t)
            if t >= self._settle_until:
                self._cursor = (int(fx), int(fy))
        if out.mode != "scroll":
            self._scroll_ref = None
        out.cursor = self._cursor
        return out

    def _finish_press(self, t: float) -> None:
        self._state = "idle"
        self._press_frames = 0
        self._release_frames = 0
        self._settle_until = t + self.cfg.settle_sec

    def _scroll(self, y: float, dt: float) -> list[tuple[str, ...]]:
        """Joystick-style: distance from where the pose started sets the speed."""
        if self._scroll_ref is None:
            self._scroll_ref, self._scroll_acc = y, 0.0
            return []
        offset = self._scroll_ref - y           # hand moved up → positive → scroll up
        dead = self.cfg.scroll_deadzone
        if abs(offset) <= dead:
            return []
        speed = (abs(offset) - dead) * self.cfg.scroll_speed
        self._scroll_acc += math.copysign(speed * dt, offset)
        notches = int(self._scroll_acc)
        if notches == 0:
            return []
        self._scroll_acc -= notches
        return [("scroll", notches)]


def gesture_config_from_app_config(screen_w: int, screen_h: int) -> GestureConfig:
    try:
        from app_config import get_app_config_value
    except ImportError:  # pragma: no cover — only when used outside the app
        def get_app_config_value(_key, default=None):
            return default

    def num(key: str, default: float) -> float:
        try:
            return float(get_app_config_value(key, default))
        except (TypeError, ValueError):
            logger.warning("config %s is not a number, using %s", key, default)
            return default

    return GestureConfig(
        screen_w=screen_w,
        screen_h=screen_h,
        frame_margin=min(0.3, max(0.0, num("hand_frame_margin", 0.18))),
        mirror=bool(get_app_config_value("hand_mirror_cursor", False)),
        pinch_on=num("hand_pinch_on_ratio", 0.30),
        pinch_off=num("hand_pinch_off_ratio", 0.45),
        min_cutoff=num("hand_filter_min_cutoff", 1.0),
        beta=num("hand_filter_beta", 0.007),
    )


# ── Controller (camera + MediaPipe + OS) ─────────────────────────────────────

MODE_TEXT = {
    "none": "Əl axtarılır…",
    "lost": "Əl görünmür",
    "move": "Kursor",
    "pinch": "Klik…",
    "rpinch": "Sağ klik…",
    "drag": "Sürükləmə",
    "scroll": "Sürüşdürmə",
    "pause": "Pauza (yumruq)",
}


@dataclass
class HandStatus:
    active: bool = False
    mode: str = "none"
    fps: float = 0.0
    error: str = ""
    # 0 = fingers apart … 1 = at the click threshold; drives the UI meter.
    pinch_level: float = 0.0
    preview_seq: int = 0

    @property
    def text(self) -> str:
        if self.error:
            return f"Xəta: {self.error}"
        if not self.active:
            return "Əl idarəsi bağlıdır"
        return f"{MODE_TEXT.get(self.mode, self.mode)} · {self.fps:.0f} FPS"


def _extract_points(result) -> list[Point] | None:
    if result is None or not getattr(result, "hand_landmarks", None):
        return None
    return [(p.x, p.y) for p in result.hand_landmarks[0]]


def draw_overlay(bgr, points: list[Point] | None, out: GestureOutput, margin: float,
                 pinch_level: float = 0.0) -> None:
    """A small, quiet reticle on the tracked point; nothing else is drawn over
    the image. The ring around it fills as thumb and index close in."""
    if not points:
        return
    h, w = bgr.shape[:2]
    ax = int((points[INDEX_MCP][0] + points[MIDDLE_MCP][0]) / 2 * w)
    ay = int((points[INDEX_MCP][1] + points[MIDDLE_MCP][1]) / 2 * h)
    pressing = out.mode in ("pinch", "rpinch", "drag")
    colour = (83, 180, 245) if pressing else (255, 212, 95)          # BGR: amber / soft cyan
    cv2.circle(bgr, (ax, ay), 11, (255, 255, 255), 1, cv2.LINE_AA)
    cv2.circle(bgr, (ax, ay), 3, colour, -1, cv2.LINE_AA)
    if pinch_level > 0.05:
        cv2.ellipse(bgr, (ax, ay), (15, 15), -90, 0, int(360 * pinch_level),
                    (155, 222, 74) if pinch_level >= 0.999 else colour, 2, cv2.LINE_AA)


class HandController:
    """Worker thread: new camera frame → landmarks → GestureEngine → mouse."""

    def __init__(self, config: GestureConfig, *, enable_mouse: bool = True):
        self.config = config
        self.enable_mouse = enable_mouse
        self._engine = GestureEngine(config)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._preview = None
        self._status = HandStatus()
        # Optional callable(rgb, mode, fps, error) -> picture. Set by the UI so
        # the HUD is composited here, off the Tk thread; None = raw RGB preview.
        self.renderer = None

    def start(self, camera) -> tuple[bool, str]:
        """camera: a running MiraCamera (needs latest_frame())."""
        if not hand_control_available():
            return False, missing_deps_message()
        if self.is_running():
            return True, ""
        try:
            landmarker = self._create_landmarker()
        except Exception as exc:
            logger.exception("HandLandmarker init failed")
            return False, f"MediaPipe başlamadı: {exc}"
        self._engine = GestureEngine(self.config)
        self._stop.clear()
        with self._lock:
            self._status = HandStatus(active=True)
        self._thread = threading.Thread(target=self._loop, args=(camera, landmarker),
                                        daemon=True, name="mira-hand")
        self._thread.start()
        return True, ""

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None
        with self._lock:
            self._preview = None
            self._status = HandStatus(active=False)

    def is_running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def get_preview_rgb(self):
        """(sequence, preview) — the renderer's picture if one is set, else an
        RGB array of PREVIEW_SIZE; (seq, None) before the first frame."""
        with self._lock:
            return self._status.preview_seq, self._preview

    def get_status(self) -> HandStatus:
        with self._lock:
            st = self._status
            return HandStatus(st.active, st.mode, st.fps, st.error, st.pinch_level,
                              st.preview_seq)

    @staticmethod
    def _create_landmarker():
        options = mp.tasks.vision.HandLandmarkerOptions(
            base_options=mp.tasks.BaseOptions(model_asset_path=str(ensure_hand_model())),
            running_mode=mp.tasks.vision.RunningMode.VIDEO,
            num_hands=1,
            min_hand_detection_confidence=0.5,
            min_hand_presence_confidence=0.5,
            min_tracking_confidence=0.5,
        )
        return mp.tasks.vision.HandLandmarker.create_from_options(options)

    def _apply(self, out: GestureOutput) -> None:
        from computer import input as mouse

        if out.cursor is not None and out.mode in ("move", "drag"):
            mouse.move_to(*out.cursor, smooth=False)
        for event in out.events:
            kind = event[0]
            if kind == "click":
                mouse.click(button=event[1], move_first=False)
            elif kind == "down":
                mouse.mouse_down(event[1])
            elif kind == "up":
                mouse.mouse_up(event[1])
            elif kind == "scroll":
                mouse.scroll(int(event[1]))

    def _loop(self, camera, landmarker) -> None:
        last_seq, last_ts, last_run, last_hand = -1, 0, 0.0, 0.0
        frame_times: list[float] = []
        preview_seq = 0
        try:
            while not self._stop.is_set():
                seq, frame = camera.latest_frame()
                # Re-running the model on a frame it has already seen only
                # burns CPU and feeds MediaPipe a fake timeline.
                if frame is None or seq == last_seq:
                    self._stop.wait(0.004)
                    continue
                now = time.monotonic()
                searching = now - last_hand > SEARCH_AFTER_LOST_SEC
                if searching and now - last_run < SEARCH_INTERVAL_SEC:
                    self._stop.wait(0.01)
                    continue
                last_seq, last_run = seq, now

                h, w = frame.shape[:2]
                if w > PROCESS_WIDTH:
                    frame = cv2.resize(frame, (PROCESS_WIDTH, int(h * PROCESS_WIDTH / w)),
                                       interpolation=cv2.INTER_AREA)
                    h, w = frame.shape[:2]
                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                ts = max(last_ts + 1, int(now * 1000))   # must strictly increase
                last_ts = ts
                result = landmarker.detect_for_video(
                    mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb), ts)

                points = _extract_points(result)
                if points:
                    last_hand = now
                out = (self._engine.update(points, now, aspect=w / h)
                       if points else self._engine.lost(now))
                if self.enable_mouse:
                    self._apply(out)

                cfg = self.config
                pinch_level = (0.0 if not points else
                               min(1.0, max(0.0, (cfg.pinch_off * 2 - out.pinch)
                                            / (cfg.pinch_off * 2 - cfg.pinch_on))))
                draw_overlay(frame, points, out, cfg.frame_margin, pinch_level)
                renderer = self.renderer
                if renderer is not None:
                    # The renderer sizes the picture for its panel from the full
                    # frame, so an enlarged panel is not an upscaled thumbnail.
                    preview = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                else:
                    preview = cv2.cvtColor(cv2.resize(frame, PREVIEW_SIZE, interpolation=cv2.INTER_AREA),
                                           cv2.COLOR_BGR2RGB)
                frame_times.append(now)
                frame_times = frame_times[-30:]
                fps = ((len(frame_times) - 1) / (frame_times[-1] - frame_times[0])
                       if len(frame_times) > 1 and frame_times[-1] > frame_times[0] else 0.0)
                if renderer is not None:
                    mode = "none" if searching and not points else out.mode
                    preview = renderer(preview, mode, fps)
                preview_seq += 1
                with self._lock:
                    self._preview = preview
                    self._status.mode = "none" if searching and not points else out.mode
                    self._status.fps = fps
                    self._status.error = ""
                    self._status.pinch_level = pinch_level
                    self._status.preview_seq = preview_seq
        except Exception as exc:
            logger.exception("hand loop crashed")
            with self._lock:
                self._status.error = str(exc)
        finally:
            if self._engine.dragging and self.enable_mouse:
                from computer import input as mouse
                mouse.mouse_up("left")
            landmarker.close()


def log_startup_diagnostics() -> None:
    logger.info("hand tracking: opencv=%s mediapipe=%s (%s)", HAS_CV2, HAS_MP,
                getattr(mp, "__version__", "-") if HAS_MP else "-")
    if hand_control_available():
        try:
            HandController._create_landmarker().close()
            logger.info("hand tracking: HandLandmarker OK")
        except Exception:
            logger.exception("hand tracking: HandLandmarker FAILED")
