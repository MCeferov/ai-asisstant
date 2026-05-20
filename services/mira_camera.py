"""MIRA webcam — OpenCV capture, diagnostik, cihaz tarama."""

from __future__ import annotations

import logging
import threading
import time
import traceback

logger = logging.getLogger("mira.camera")

try:
    import cv2  # type: ignore[reportMissingImports]
    import numpy as np  # type: ignore[reportMissingImports]
    HAS_CV2 = True
except ImportError:
    HAS_CV2 = False
    cv2 = None  # type: ignore
    np = None  # type: ignore

try:
    from PIL import Image
except ImportError:
    Image = None  # type: ignore

# Genis aci / el takibi icin yuksek cozunurluk dene (desteklenmeyenlerde duser)
_RESOLUTION_PRESETS: tuple[tuple[int, int], ...] = (
    (1280, 720),
    (960, 540),
    (800, 600),
    (640, 480),
)


def _preferred_resolution() -> tuple[int, int]:
    try:
        from app_config import get_app_config_value
    except ImportError:
        get_app_config_value = lambda _k, d=None: d  # type: ignore

    w = int(get_app_config_value("camera_capture_width", 1280) or 1280)
    h = int(get_app_config_value("camera_capture_height", 720) or 720)
    if w >= 640 and h >= 480:
        return w, h
    return 1280, 720


def _resolution_try_order() -> list[tuple[int, int]]:
    pref = _preferred_resolution()
    order: list[tuple[int, int]] = [pref]
    for res in _RESOLUTION_PRESETS:
        if res not in order:
            order.append(res)
    return order


def _is_black_frame(bgr, threshold: float = 12.0) -> bool:
    if bgr is None or bgr.size == 0:
        return True
    return float(bgr.mean()) < threshold


def _open_capture(index: int):
    if not HAS_CV2:
        return None
    cap = cv2.VideoCapture(index, cv2.CAP_DSHOW)
    if not cap.isOpened():
        cap.release()
        cap = cv2.VideoCapture(index)
    return cap if cap.isOpened() else None


def _configure_capture(cap, width: int, height: int) -> tuple[int, int]:
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
    cap.set(cv2.CAP_PROP_FPS, 30)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    try:
        cap.set(cv2.CAP_PROP_AUTOFOCUS, 1)
    except Exception:
        pass
    aw = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or width)
    ah = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or height)
    return aw, ah


def _read_valid_frame(cap, *, max_tries: int = 12, sleep_s: float = 0.025):
    for _ in range(max_tries):
        ok, frame = cap.read()
        if ok and frame is not None and not _is_black_frame(frame):
            return frame
        time.sleep(sleep_s)
    return None


def probe_webcam_indices(max_index: int = 5, warmup_reads: int = 6) -> list[int]:
    """Calisan webcam indekslerini tara."""
    if not HAS_CV2:
        return []
    working: list[int] = []
    print("[MIRA/camera] Webcam taramasi basliyor...")
    for idx in range(max_index):
        cap = None
        try:
            cap = _open_capture(idx)
            if cap is None:
                print(f"[MIRA/camera]   index {idx}: acilamadi")
                continue
            w, h = _resolution_try_order()[0]
            _configure_capture(cap, w, h)
            frame = _read_valid_frame(cap, max_tries=warmup_reads)
            if frame is not None:
                fh, fw = frame.shape[:2]
                print(f"[MIRA/camera]   index {idx}: OK ({fw}x{fh})")
                working.append(idx)
            else:
                print(f"[MIRA/camera]   index {idx}: siyah/bos kare")
        except Exception as exc:
            print(f"[MIRA/camera]   index {idx}: hata — {exc}")
        finally:
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass
    print(f"[MIRA/camera] Bulunan indeksler: {working or 'yok'}")
    return working


def find_best_device(preferred: int = 0, max_index: int = 5) -> int:
    found = probe_webcam_indices(max_index=max_index)
    if preferred in found:
        return preferred
    if found:
        return found[0]
    return preferred


class MiraCamera:
    """Arka planda kare yakalar."""

    def __init__(self, device_index: int = 0, *, auto_probe: bool = True):
        self._requested_index = device_index
        self._device_index = device_index
        self._auto_probe = auto_probe
        self._cap = None
        self._running = False
        self._lock = threading.Lock()
        self._latest_bgr = None
        self._thread: threading.Thread | None = None
        self._last_error = ""
        self._frames_read = 0
        self._frames_failed = 0
        self._black_frames = 0
        self._last_ok_time = 0.0
        self._actual_w = 0
        self._actual_h = 0
        self._warmup_ready = threading.Event()

    @property
    def last_error(self) -> str:
        return self._last_error

    @property
    def device_index(self) -> int:
        return self._device_index

    def is_running(self) -> bool:
        return self._running

    def is_ready(self) -> bool:
        return self._running and self._warmup_ready.is_set()

    def wait_ready(self, timeout: float = 8.0) -> bool:
        return self._warmup_ready.wait(timeout)

    def get_stats(self) -> dict:
        with self._lock:
            has_frame = self._latest_bgr is not None
            black = _is_black_frame(self._latest_bgr) if has_frame else True
        return {
            "running": self._running,
            "ready": self.is_ready(),
            "device_index": self._device_index,
            "requested_index": self._requested_index,
            "resolution": f"{self._actual_w}x{self._actual_h}",
            "frames_read": self._frames_read,
            "frames_failed": self._frames_failed,
            "black_frames": self._black_frames,
            "has_frame": has_frame,
            "is_black": black,
            "last_error": self._last_error,
            "last_ok_age_ms": (time.time() - self._last_ok_time) * 1000 if self._last_ok_time else -1,
        }

    def start(self) -> tuple[bool, str]:
        if not HAS_CV2:
            self._last_error = "opencv-python kurulu degil"
            return False, self._last_error
        if self._running:
            self._warmup_ready.set()
            return True, ""

        self._warmup_ready.clear()

        if self._auto_probe:
            self._device_index = find_best_device(self._requested_index)
        else:
            self._device_index = self._requested_index

        print(
            f"[MIRA/camera] Aciliyor: index={self._device_index} "
            f"(istenen={self._requested_index})"
        )

        cap = _open_capture(self._device_index)
        if cap is None:
            self._last_error = (
                f"Kamera acilamadi (index={self._device_index}). "
                "Baska uygulama kullaniyor olabilir."
            )
            print(f"[MIRA/camera] FAIL: {self._last_error}")
            return False, self._last_error

        best_frame = None
        best_wh = (0, 0)
        for w, h in _resolution_try_order():
            aw, ah = _configure_capture(cap, w, h)
            frame = _read_valid_frame(cap, max_tries=10)
            if frame is not None:
                best_frame = frame
                best_wh = (aw, ah)
                fh, fw = frame.shape[:2]
                if fw >= w * 0.85 and fh >= h * 0.85:
                    break

        if best_frame is None:
            self._last_error = "Kamera acildi ama goruntu gelmiyor (siyah/bos)."
            print(f"[MIRA/camera] WARN: {self._last_error}")
            cap.release()
            return False, self._last_error

        self._actual_w, self._actual_h = best_wh
        fh, fw = best_frame.shape[:2]
        print(f"[MIRA/camera] Cozunurluk: {fw}x{fh} (istenen {self._actual_w}x{self._actual_h})")

        with self._lock:
            self._latest_bgr = best_frame
        self._last_ok_time = time.time()
        self._warmup_ready.set()

        self._cap = cap
        self._running = True
        self._frames_read = 0
        self._frames_failed = 0
        self._black_frames = 0
        self._thread = threading.Thread(
            target=self._capture_loop,
            daemon=True,
            name="mira-camera-capture",
        )
        self._thread.start()
        self._last_error = ""
        print("[MIRA/camera] Capture thread basladi.")
        return True, ""

    def stop(self) -> None:
        print("[MIRA/camera] Durduruluyor...")
        self._running = False
        self._warmup_ready.clear()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None
        if self._cap is not None:
            try:
                self._cap.release()
            except Exception:
                traceback.print_exc()
            self._cap = None
        with self._lock:
            self._latest_bgr = None
        print("[MIRA/camera] Durduruldu.")

    def get_bgr_frame(self, *, mirror: bool = True):
        if not self._running:
            return None
        with self._lock:
            frame = self._latest_bgr
        if frame is None:
            return None
        if mirror:
            frame = cv2.flip(frame, 1)
        return frame.copy()

    def get_pil_frame(
        self,
        *,
        mirror: bool = True,
        max_size: int = 720,
        fit_scale: float = 1.0,
        bgr_source=None,
    ):
        if Image is None:
            return None
        if bgr_source is not None:
            frame = bgr_source
        else:
            if not self._running:
                return None
            with self._lock:
                frame = self._latest_bgr
            if frame is None:
                return None
            if mirror:
                frame = cv2.flip(frame, 1)

        h, w = frame.shape[:2]
        fit_scale = max(0.5, min(1.0, float(fit_scale)))
        target_max = max(160, int(max_size * fit_scale))
        if max(h, w) > target_max:
            scale = target_max / max(h, w)
            frame = cv2.resize(
                frame,
                (int(w * scale), int(h * scale)),
                interpolation=cv2.INTER_AREA,
            )
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        return Image.fromarray(rgb)

    def _capture_loop(self) -> None:
        while self._running and self._cap is not None:
            try:
                ok, frame = self._cap.read()
                if not ok or frame is None:
                    self._frames_failed += 1
                    if self._frames_failed % 50 == 1:
                        logger.warning("Kamera read basarisiz (toplam=%d)", self._frames_failed)
                    continue
                self._frames_read += 1
                if _is_black_frame(frame):
                    self._black_frames += 1
                with self._lock:
                    self._latest_bgr = frame
                self._last_ok_time = time.time()
            except Exception:
                logger.error("Capture loop hatasi:")
                traceback.print_exc()
            time.sleep(0.001)


def camera_available() -> bool:
    return HAS_CV2 and Image is not None


def log_camera_startup() -> None:
    print("[MIRA/camera] opencv:", "OK" if HAS_CV2 else "EKSIK")
    print("[MIRA/camera] Pillow:", "OK" if Image else "EKSIK")
    if HAS_CV2:
        probe_webcam_indices(max_index=4)
