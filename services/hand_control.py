"""MediaPipe el takibi → masaustu fare (Tasks API 0.10+ + legacy fallback)."""

from __future__ import annotations

import logging
import math
import threading
import time
import traceback
import urllib.request
from dataclasses import dataclass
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

try:
    import pyautogui

    pyautogui.FAILSAFE = False
    pyautogui.PAUSE = 0
    HAS_PYAUTO = True
except ImportError:
    HAS_PYAUTO = False
    pyautogui = None  # type: ignore

MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/"
    "hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task"
)
MODEL_DIR = Path(__file__).resolve().parent / "models"
MODEL_PATH = MODEL_DIR / "hand_landmarker.task"

# 21-el baglantilari (MediaPipe Hands)
_HAND_CONNECTIONS = [
    (0, 1), (1, 2), (2, 3), (3, 4),
    (0, 5), (5, 6), (6, 7), (7, 8),
    (0, 9), (9, 10), (10, 11), (11, 12),
    (0, 13), (13, 14), (14, 15), (15, 16),
    (0, 17), (17, 18), (18, 19), (19, 20),
    (5, 9), (9, 13), (13, 17),
]


@dataclass
class HandControlStatus:
    active: bool = False
    hand_seen: bool = False
    pinching: bool = False
    cursor_x: int = 0
    cursor_y: int = 0
    message: str = ""
    failure_reason: str = ""


@dataclass
class HandDebugInfo:
    mp_initialized: bool = False
    mp_init_error: str = ""
    mp_backend: str = ""
    pyautogui_ok: bool = False
    pyautogui_error: str = ""
    thread_alive: bool = False
    fps: float = 0.0
    frames_processed: int = 0
    frames_none: int = 0
    frames_black: int = 0
    last_frame_age_ms: float = -1.0
    pinch_distance: float = 1.0
    hand_landmarks_count: int = 0
    last_exception: str = ""
    failure_reason: str = ""
    hand_detected: bool = False


def hand_control_available() -> bool:
    return HAS_CV2 and HAS_MP and HAS_PYAUTO


def hand_preview_available() -> bool:
    """Landmark onizleme (fare olmadan)."""
    return HAS_CV2 and HAS_MP


def hand_controller_from_config(
    screen_w: int,
    screen_h: int,
    *,
    enable_mouse: bool = True,
) -> HandController:
    """config/api_keys.json ayarlarindan HandController olusturur."""
    try:
        from app_config import get_app_config_value
    except ImportError:
        get_app_config_value = lambda k, d=None: d  # type: ignore

    def _f(key: str, default: float) -> float:
        return float(get_app_config_value(key, default) or default)

    def _b(key: str, default: bool) -> bool:
        v = get_app_config_value(key, default)
        if v in (False, "false", "0", 0):
            return False
        if v in (True, "true", "1", 1):
            return True
        return bool(default)

    def _i(key: str, default: int) -> int:
        return int(get_app_config_value(key, default) or default)

    return HandController(
        screen_w=screen_w,
        screen_h=screen_h,
        smoothing=_f("hand_control_smoothing", 0.38),
        cursor_sensitivity=_f("hand_cursor_sensitivity", 1.0),
        edge_margin=_f("hand_edge_margin", 0.03),
        lost_hold_ms=_i("hand_lost_hold_ms", 500),
        pinch_on=_f("hand_pinch_on", 0.06),
        pinch_off=_f("hand_pinch_off", 0.085),
        mirror_cursor=_b("hand_mirror_cursor", False),
        enable_mouse=enable_mouse,
    )


def missing_deps_message() -> str:
    parts = []
    if not HAS_CV2:
        parts.append("opencv-python")
    if not HAS_MP:
        parts.append("mediapipe")
    if not HAS_PYAUTO:
        parts.append("pyautogui")
    return "Kurulum: pip install " + " ".join(parts) if parts else ""


def ensure_hand_model() -> Path:
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    if MODEL_PATH.exists() and MODEL_PATH.stat().st_size > 1000:
        return MODEL_PATH
    print(f"[MIRA/hand] Model indiriliyor: {MODEL_PATH}")
    urllib.request.urlretrieve(MODEL_URL, MODEL_PATH)
    print("[MIRA/hand] Model indirildi.")
    return MODEL_PATH


def _test_pyautogui() -> tuple[bool, str]:
    if not HAS_PYAUTO:
        return False, "pyautogui yok"
    try:
        pos = pyautogui.position()
        pyautogui.moveTo(pos.x, pos.y, _pause=False)
        return True, ""
    except Exception as exc:
        return False, str(exc)


class _HandBackend:
    backend_name: str = ""

    def process(self, rgb):
        raise NotImplementedError

    def close(self) -> None:
        pass


class _TasksHandBackend(_HandBackend):
    backend_name = "tasks"

    def __init__(self):
        self._landmarker = None
        self._ts_ms = 0

    def _init(self) -> None:
        model_path = str(ensure_hand_model())
        base_options = mp.tasks.BaseOptions(model_asset_path=model_path)
        options = mp.tasks.vision.HandLandmarkerOptions(
            base_options=base_options,
            running_mode=mp.tasks.vision.RunningMode.VIDEO,
            num_hands=1,
            min_hand_detection_confidence=0.4,
            min_hand_presence_confidence=0.4,
            min_tracking_confidence=0.4,
        )
        self._landmarker = mp.tasks.vision.HandLandmarker.create_from_options(options)
        logger.info("HandLandmarker Tasks API baslatildi.")

    def process(self, rgb):
        if self._landmarker is None:
            self._init()
        self._ts_ms += 33
        mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
        return self._landmarker.detect_for_video(mp_image, self._ts_ms)

    def close(self) -> None:
        if self._landmarker is not None:
            try:
                self._landmarker.close()
            except Exception:
                traceback.print_exc()
            self._landmarker = None


class _LegacyHandBackend(_HandBackend):
    backend_name = "solutions"

    def __init__(self):
        self._hands = None

    def _init(self) -> None:
        self._hands = mp.solutions.hands.Hands(
            static_image_mode=False,
            max_num_hands=1,
            model_complexity=1,
            min_detection_confidence=0.4,
            min_tracking_confidence=0.4,
        )

    def process(self, rgb):
        if self._hands is None:
            self._init()
        return self._hands.process(rgb)

    def close(self) -> None:
        if self._hands is not None:
            try:
                self._hands.close()
            except Exception:
                traceback.print_exc()
            self._hands = None


def create_hand_backend() -> _HandBackend:
    """MediaPipe 0.10+ Tasks API; yoksa legacy solutions."""
    if not HAS_MP:
        raise RuntimeError("mediapipe yok")
    if hasattr(mp, "tasks"):
        try:
            backend = _TasksHandBackend()
            backend._init()
            return backend
        except Exception as exc:
            logger.warning("Tasks API basarisiz, legacy deneniyor: %s", exc)
            traceback.print_exc()
    if hasattr(mp, "solutions"):
        backend = _LegacyHandBackend()
        backend._init()
        return backend
    raise RuntimeError(
        "Bu mediapipe surumu desteklenmiyor. pip install -U mediapipe"
    )


def log_startup_diagnostics() -> None:
    print("[MIRA/hand] === Hand tracking diagnostik ===")
    print(f"[MIRA/hand] opencv-python : {'OK' if HAS_CV2 else 'EKSIK'}")
    print(f"[MIRA/hand] mediapipe     : {'OK' if HAS_MP else 'EKSIK'}")
    print(f"[MIRA/hand] pyautogui     : {'OK' if HAS_PYAUTO else 'EKSIK'}")
    if HAS_MP:
        ver = getattr(mp, "__version__", "?")
        print(f"[MIRA/hand] mediapipe version: {ver}")
        try:
            backend = create_hand_backend()
            print(f"[MIRA/hand] Hand backend: {backend.backend_name} OK")
            backend.close()
        except Exception as exc:
            print(f"[MIRA/hand] Hand backend FAIL: {exc}")
            traceback.print_exc()
    if HAS_PYAUTO:
        ok, err = _test_pyautogui()
        print(f"[MIRA/hand] pyautogui moveTo: {'OK' if ok else 'FAIL — ' + err}")
    print("[MIRA/hand] =================================")


def _extract_landmarks(result):
    """Tasks veya legacy sonuctan (ix,iy,tx,ty) ve cizim listesi."""
    if result is None:
        return None
    # Legacy
    if hasattr(result, "multi_hand_landmarks") and result.multi_hand_landmarks:
        lm = result.multi_hand_landmarks[0].landmark
        pts = [(p.x, p.y) for p in lm]
        return pts, lm[8].x, lm[8].y, lm[4].x, lm[4].y
    # Tasks API
    if hasattr(result, "hand_landmarks") and result.hand_landmarks:
        hand = result.hand_landmarks[0]
        pts = [(p.x, p.y) for p in hand]
        return pts, hand[8].x, hand[8].y, hand[4].x, hand[4].y
    return None


def _cursor_from_landmarks(points: list[tuple[float, float]]) -> tuple[float, float, float, float]:
    """Bilek + isaret ucu — parmak cerceveden ciksa bile kursor kaybolmasin."""
    wx, wy = points[0]
    ix, iy = points[8]
    tx, ty = points[4]
    cx = 0.35 * wx + 0.65 * ix
    cy = 0.35 * wy + 0.65 * iy
    return cx, cy, tx, ty


def _draw_hand_skeleton(bgr, points: list[tuple[float, float]], *, edge_margin: float = 0.03) -> None:
    h, w = bgr.shape[:2]
    px = [(int(x * w), int(y * h)) for x, y in points]
    m = max(0.01, min(0.15, edge_margin))
    x1, y1 = int(m * w), int(m * h)
    x2, y2 = int((1 - m) * w), int((1 - m) * h)
    cv2.rectangle(bgr, (x1, y1), (x2, y2), (40, 120, 90), 1, cv2.LINE_AA)
    for i, j in _HAND_CONNECTIONS:
        if i < len(px) and j < len(px):
            cv2.line(bgr, px[i], px[j], (255, 180, 60), 2, cv2.LINE_AA)
    for i, (x, y) in enumerate(px):
        r = 5 if i in (4, 8) else 3
        col = (60, 60, 255) if i == 4 else (80, 220, 255) if i == 8 else (0, 200, 255)
        cv2.circle(bgr, (x, y), r, col, -1, cv2.LINE_AA)
    cx, cy, _, _ = _cursor_from_landmarks(points)
    cv2.circle(bgr, (int(cx * w), int(cy * h)), 7, (80, 255, 120), 2, cv2.LINE_AA)


class HandController:
    def __init__(
        self,
        *,
        screen_w: int,
        screen_h: int,
        smoothing: float = 0.38,
        cursor_sensitivity: float = 1.0,
        pinch_on: float = 0.06,
        pinch_off: float = 0.085,
        edge_margin: float = 0.03,
        lost_hold_ms: int = 500,
        mirror_cursor: bool = False,
        enable_mouse: bool = True,
        drag_hold_sec: float = 0.14,
        click_max_move_px: int = 28,
        click_max_duration_sec: float = 0.38,
    ):
        self.screen_w = max(1, int(screen_w))
        self.screen_h = max(1, int(screen_h))
        self.smoothing = max(0.05, min(0.95, float(smoothing)))
        self.cursor_sensitivity = max(0.5, min(1.5, float(cursor_sensitivity)))
        self.pinch_on = pinch_on
        self.pinch_off = pinch_off
        self.edge_margin = max(0.01, min(0.12, float(edge_margin)))
        self.lost_hold_sec = max(0.1, min(2.0, lost_hold_ms / 1000.0))
        self.mirror_cursor = mirror_cursor
        self.enable_mouse = enable_mouse
        self.drag_hold_sec = drag_hold_sec
        self.click_max_move_px = click_max_move_px
        self.click_max_duration_sec = click_max_duration_sec

        self._smooth_nx = 0.5
        self._smooth_ny = 0.5
        self._last_hand_time = 0.0
        self._pinching = False
        self._dragging = False
        self._pinch_t0 = 0.0
        self._pinch_sx = 0
        self._pinch_sy = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._preview_lock = threading.Lock()
        self.status = HandControlStatus()
        self.debug = HandDebugInfo()
        self._backend: _HandBackend | None = None
        self._annotated_bgr = None
        self._fps_times: list[float] = []
        self._frame_provider = None

    def _init_backend(self) -> bool:
        try:
            self._backend = create_hand_backend()
            self.debug.mp_initialized = True
            self.debug.mp_backend = self._backend.backend_name
            self.debug.mp_init_error = ""
            return True
        except Exception as exc:
            self.debug.mp_initialized = False
            self.debug.mp_init_error = str(exc)
            self.debug.failure_reason = str(exc)
            traceback.print_exc()
            return False

    def start(self, frame_provider) -> tuple[bool, str]:
        if not HAS_CV2:
            return False, "opencv-python eksik"
        if not HAS_MP:
            return False, "mediapipe eksik"
        if not self._init_backend():
            return False, self.debug.mp_init_error or "MediaPipe baslatilamadi"

        if self.enable_mouse:
            if not HAS_PYAUTO:
                return False, "pyautogui eksik"
            ok, err = _test_pyautogui()
            self.debug.pyautogui_ok = ok
            self.debug.pyautogui_error = err
            if not ok:
                return False, f"pyautogui: {err}"

        if self._thread and self._thread.is_alive():
            return True, ""

        self._frame_provider = frame_provider
        self._stop.clear()
        with self._lock:
            self.status = HandControlStatus(active=True, message="El kontrolu basliyor...")
            self.debug.thread_alive = True
            self.debug.failure_reason = ""

        self._thread = threading.Thread(
            target=self._loop, daemon=True, name="mira-hand-control",
        )
        self._thread.start()
        print(f"[MIRA/hand] Thread basladi (backend={self.debug.mp_backend})")
        return True, ""

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.5)
        self._thread = None
        self._frame_provider = None

        if (self._pinching or self._dragging) and HAS_PYAUTO and self.enable_mouse:
            try:
                pyautogui.mouseUp()
            except Exception:
                traceback.print_exc()
        self._pinching = False
        self._dragging = False

        if self._backend is not None:
            self._backend.close()
            self._backend = None

        with self._preview_lock:
            self._annotated_bgr = None
        with self._lock:
            self.status = HandControlStatus(active=False, message="Kapali")
            self.debug.thread_alive = False
            self.debug.hand_detected = False

    def is_running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def get_preview_bgr(self):
        with self._preview_lock:
            if self._annotated_bgr is None:
                return None
            return self._annotated_bgr.copy()

    def _loop(self) -> None:
        while not self._stop.is_set():
            t0 = time.perf_counter()
            try:
                frame = self._frame_provider() if self._frame_provider else None
                if frame is None:
                    with self._lock:
                        self.debug.frames_none += 1
                        if self.debug.frames_none in (1, 2, 3):
                            logger.debug("frame_provider None (n=%d)", self.debug.frames_none)
                    time.sleep(0.02)
                    continue
                if _is_black_frame(frame):
                    with self._lock:
                        self.debug.frames_black += 1
                        self.status.failure_reason = "Kamera siyah/bos"
                    time.sleep(0.02)
                    continue
                self._process_bgr(frame)
                with self._lock:
                    self.debug.frames_processed += 1
            except Exception as exc:
                with self._lock:
                    self.debug.last_exception = f"{type(exc).__name__}: {exc}"
                    self.status.failure_reason = str(exc)
                traceback.print_exc()
            elapsed = time.perf_counter() - t0
            self._update_fps(elapsed)
            time.sleep(max(0.001, 0.016 - elapsed))

    def _update_fps(self, frame_time: float) -> None:
        self._fps_times.append(frame_time)
        if len(self._fps_times) > 30:
            self._fps_times.pop(0)
        avg = sum(self._fps_times) / len(self._fps_times)
        with self._lock:
            self.debug.fps = 1.0 / avg if avg > 0 else 0.0

    def _process_bgr(self, bgr) -> None:
        annotated = bgr.copy()
        if self._backend is None:
            return

        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        if not rgb.flags["C_CONTIGUOUS"]:
            rgb = rgb.copy()
        rgb.flags.writeable = False

        result = self._backend.process(rgb)
        extracted = _extract_landmarks(result)

        if extracted is None:
            hold = (time.time() - self._last_hand_time) < self.lost_hold_sec
            label = "EL KAYIP — kursor sabit" if hold else "EL YOK"
            cv2.putText(
                annotated, label, (12, 28),
                cv2.FONT_HERSHEY_SIMPLEX, 0.65, (80, 180, 255), 2, cv2.LINE_AA,
            )
            with self._preview_lock:
                self._annotated_bgr = annotated
            with self._lock:
                if hold:
                    self.status.hand_seen = True
                    self.debug.hand_detected = False
                    self.status.message = "El gecici kayip — kursor bekliyor"
                else:
                    self.status.hand_seen = False
                    self.debug.hand_detected = False
                    self.status.message = "El algilanmadi"
            if hold and HAS_PYAUTO and self.enable_mouse:
                sx = int(self._smooth_nx * self.screen_w)
                sy = int(self._smooth_ny * self.screen_h)
                pyautogui.moveTo(sx, sy, _pause=False)
            return

        points, _ix, _iy, tx, ty = extracted
        ix, iy, tx, ty = _cursor_from_landmarks(points)
        self._last_hand_time = time.time()
        _draw_hand_skeleton(annotated, points, edge_margin=self.edge_margin)

        pinch_dist = math.hypot(ix - tx, iy - ty)

        nx, ny = self._map_hand_to_normalized(ix, iy)
        a = self.smoothing
        self._smooth_nx = self._smooth_nx * (1 - a) + nx * a
        self._smooth_ny = self._smooth_ny * (1 - a) + ny * a
        sx = int(self._smooth_nx * self.screen_w)
        sy = int(self._smooth_ny * self.screen_h)

        if HAS_PYAUTO and self.enable_mouse:
            pyautogui.moveTo(sx, sy, _pause=False)

        now = time.time()
        if not self._pinching and pinch_dist < self.pinch_on:
            self._pinching = True
            self._dragging = False
            self._pinch_t0 = now
            self._pinch_sx = sx
            self._pinch_sy = sy
        elif self._pinching:
            moved = math.hypot(sx - self._pinch_sx, sy - self._pinch_sy)
            if (
                not self._dragging
                and HAS_PYAUTO
                and self.enable_mouse
                and (now - self._pinch_t0 >= self.drag_hold_sec or moved >= self.click_max_move_px)
            ):
                pyautogui.mouseDown()
                self._dragging = True

            if pinch_dist > self.pinch_off:
                duration = now - self._pinch_t0
                if HAS_PYAUTO and self.enable_mouse:
                    if self._dragging:
                        pyautogui.mouseUp()
                    elif duration <= self.click_max_duration_sec and moved < self.click_max_move_px:
                        pyautogui.click(x=sx, y=sy)
                self._pinching = False
                self._dragging = False

        cv2.putText(annotated, "HAND DETECTED", (12, 28),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (80, 255, 120), 2, cv2.LINE_AA)
        cv2.putText(
            annotated,
            f"pinch={pinch_dist:.3f}  FPS={self.debug.fps:.0f}",
            (12, 52), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (200, 220, 255), 1, cv2.LINE_AA,
        )

        with self._preview_lock:
            self._annotated_bgr = annotated
        with self._lock:
            self.status.hand_seen = True
            self.debug.hand_detected = True
            self.debug.hand_landmarks_count = len(points)
            self.debug.pinch_distance = pinch_dist
            self.status.pinching = self._pinching
            self.status.cursor_x = sx
            self.status.cursor_y = sy
            self.status.failure_reason = ""
            if self._dragging:
                self.status.message = "PINCH — surukle"
            elif self._pinching:
                self.status.message = "Pinch — tiklamak icin birak"
            else:
                self.status.message = "Kursor aktif"

    def _map_hand_to_normalized(self, ix: float, iy: float) -> tuple[float, float]:
        """Kamera kenarlarindaki el pozisyonunu tam ekrana yay."""
        raw_x = (1.0 - ix) if self.mirror_cursor else ix
        raw_y = iy
        m = self.edge_margin
        span = max(0.35, 1.0 - 2.0 * m)
        nx = (raw_x - m) / span
        ny = (raw_y - m) / span
        nx = max(0.0, min(1.0, nx))
        ny = max(0.0, min(1.0, ny))
        gain = self.cursor_sensitivity
        if abs(gain - 1.0) > 0.02:
            nx = 0.5 + (nx - 0.5) * gain
            ny = 0.5 + (ny - 0.5) * gain
            nx = max(0.0, min(1.0, nx))
            ny = max(0.0, min(1.0, ny))
        return nx, ny

    def get_status(self) -> HandControlStatus:
        with self._lock:
            return HandControlStatus(
                active=self.status.active,
                hand_seen=self.status.hand_seen,
                pinching=self.status.pinching,
                cursor_x=self.status.cursor_x,
                cursor_y=self.status.cursor_y,
                message=self.status.message,
                failure_reason=self.status.failure_reason,
            )

    def get_debug(self) -> HandDebugInfo:
        with self._lock:
            return HandDebugInfo(
                mp_initialized=self.debug.mp_initialized,
                mp_init_error=self.debug.mp_init_error,
                mp_backend=self.debug.mp_backend,
                pyautogui_ok=self.debug.pyautogui_ok,
                pyautogui_error=self.debug.pyautogui_error,
                thread_alive=self.debug.thread_alive,
                fps=self.debug.fps,
                frames_processed=self.debug.frames_processed,
                frames_none=self.debug.frames_none,
                frames_black=self.debug.frames_black,
                pinch_distance=self.debug.pinch_distance,
                hand_landmarks_count=self.debug.hand_landmarks_count,
                last_exception=self.debug.last_exception,
                failure_reason=self.debug.failure_reason,
                hand_detected=self.debug.hand_detected,
            )


def _is_black_frame(bgr, threshold: float = 12.0) -> bool:
    if not HAS_CV2 or bgr is None or bgr.size == 0:
        return True
    return float(bgr.mean()) < threshold
