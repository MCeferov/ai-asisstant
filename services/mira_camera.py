"""Webcam capture on a background thread.

Two measured problems shaped this module:

* Probing every device index on start took ~15 s (each missing index costs
  seconds in DirectShow + the MSMF fallback). The configured index is now
  opened directly; other indices are probed only if it fails.
* Many webcams deliver 1280×720 at 1–10 FPS over DirectShow but 640×480 at a
  steady 30 FPS. Hand tracking needs frame *rate*, not resolution (the model
  downscales anyway), so 640×480 is the default and is opened first.
"""

from __future__ import annotations

import logging
import threading
import time

logger = logging.getLogger("mira.camera")

try:
    import cv2  # type: ignore[reportMissingImports]
    HAS_CV2 = True
except ImportError:
    HAS_CV2 = False
    cv2 = None  # type: ignore

_FALLBACK_RESOLUTIONS: tuple[tuple[int, int], ...] = ((640, 480), (960, 540), (1280, 720))


def camera_available() -> bool:
    return HAS_CV2


def _is_black(frame, threshold: float = 12.0) -> bool:
    return frame is None or frame.size == 0 or float(frame.mean()) < threshold


def _open(index: int):
    cap = cv2.VideoCapture(index, cv2.CAP_DSHOW)
    if cap.isOpened():
        return cap
    cap.release()
    cap = cv2.VideoCapture(index)
    if cap.isOpened():
        return cap
    cap.release()
    return None


def _measure(cap, width: int, height: int, frames: int = 8) -> tuple[float, object]:
    """Apply a resolution and return (fps, last good frame).

    Every cap.set() rebuilds the DirectShow graph (~1.5 s each, measured), so
    only the size is touched, and only when it differs. FOURCC/FPS/buffer
    settings were dropped: they cost seconds and changed nothing measurable.
    """
    if (int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))) \
            != (width, height):
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
    good = None
    for _ in range(3):                      # first frames after a mode switch are stale
        cap.read()
    t0 = time.perf_counter()
    count = 0
    for _ in range(frames):
        ok, frame = cap.read()
        if ok and not _is_black(frame):
            good = frame
            count += 1
        if time.perf_counter() - t0 > 0.8:   # a 1 FPS mode is already disqualified
            break
    elapsed = time.perf_counter() - t0
    return (count / elapsed if elapsed > 0 else 0.0), good


def probe_webcam_indices(max_index: int = 4) -> list[int]:
    """Indices that open and deliver a non-black frame. Slow — diagnostics only."""
    found = []
    for idx in range(max_index):
        cap = _open(idx)
        if cap is None:
            continue
        try:
            ok, frame = cap.read()
            if ok and not _is_black(frame):
                found.append(idx)
        finally:
            cap.release()
    return found


class MiraCamera:
    def __init__(self, device_index: int = 0):
        self._requested_index = device_index
        self.device_index = device_index
        self._cap = None
        self._thread: threading.Thread | None = None
        self._running = threading.Event()
        self._lock = threading.Lock()
        self._frame = None
        self._seq = 0
        self.resolution = (0, 0)
        self.last_error = ""

    def is_running(self) -> bool:
        return self._running.is_set()

    def start(self) -> tuple[bool, str]:
        """Blocking (≈0.5–2 s). Call it off the UI thread."""
        if not HAS_CV2:
            self.last_error = "opencv-python quraşdırılmayıb"
            return False, self.last_error
        if self.is_running():
            return True, ""

        cap = _open(self._requested_index)
        index = self._requested_index
        if cap is None:
            others = [i for i in probe_webcam_indices() if i != self._requested_index]
            if others:
                index, cap = others[0], _open(others[0])
        if cap is None:
            self.last_error = "Kamera açılmadı — başqa proqram istifadə edə bilər."
            return False, self.last_error

        # First size that delivers frames wins. Hunting for a faster size cost
        # 10–20 s in a dim room (measured): exposure, not size, limits the
        # frame rate there, and larger sizes are never faster.
        best = (0.0, None, (0, 0))
        for width, height in self._resolution_order():
            fps, frame = _measure(cap, width, height)
            if frame is not None:
                best = (fps, frame, (frame.shape[1], frame.shape[0]))
                break

        fps, frame, size = best
        if frame is None:
            cap.release()
            self.last_error = "Kamera açıldı, amma görüntü gəlmir (qara kadr)."
            return False, self.last_error

        logger.info("camera index=%d %dx%d ~%.0f FPS", index, size[0], size[1], fps)
        self.device_index, self.resolution, self._cap = index, size, cap
        with self._lock:
            self._frame, self._seq = frame, 1
        self._running.set()
        self._thread = threading.Thread(target=self._capture_loop, daemon=True,
                                        name="mira-camera")
        self._thread.start()
        self.last_error = ""
        return True, ""

    def _resolution_order(self) -> list[tuple[int, int]]:
        from app_config import get_app_config_value

        try:
            pref = (int(get_app_config_value("camera_capture_width", 640)),
                    int(get_app_config_value("camera_capture_height", 480)))
        except (TypeError, ValueError):
            pref = (640, 480)
        return [pref] + [r for r in _FALLBACK_RESOLUTIONS if r != pref]

    def stop(self) -> None:
        self._running.clear()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None
        if self._cap is not None:
            self._cap.release()
            self._cap = None
        with self._lock:
            self._frame = None

    def latest_frame(self, *, mirror: bool = True) -> tuple[int, object]:
        """(sequence number, BGR frame). The sequence lets consumers skip frames
        they have already processed. The returned array is always a new copy."""
        with self._lock:
            seq, frame = self._seq, self._frame
        if frame is None:
            return seq, None
        return seq, (cv2.flip(frame, 1) if mirror else frame.copy())

    def _capture_loop(self) -> None:
        failures = 0
        while self._running.is_set():
            ok, frame = self._cap.read()       # blocks until the next frame
            if not ok or frame is None:
                failures += 1
                if failures % 30 == 1:
                    logger.warning("camera read failed (%d)", failures)
                time.sleep(0.01)
                continue
            with self._lock:
                self._frame = frame
                self._seq += 1


def grab_jpeg_frames(camera: "MiraCamera | None", count: int = 3, gap: float = 0.3,
                     max_side: int = 768) -> list[bytes]:
    """A few recent frames as JPEG, for the model to look at.

    Uses the open camera if there is one, otherwise opens one just for this.
    Frames are NOT mirrored: a mirrored shirt reads "SADIDA".
    """
    own = camera is None or not camera.is_running()
    if own:
        from app_config import get_app_config_value

        camera = MiraCamera(int(get_app_config_value("camera_device_index", 0) or 0))
        ok, _err = camera.start()
        if not ok:
            return []
    frames: list[bytes] = []
    last_seq = -1
    try:
        deadline = time.monotonic() + count * gap + 2.0
        while len(frames) < count and time.monotonic() < deadline:
            seq, frame = camera.latest_frame(mirror=False)
            if frame is None or seq == last_seq or _is_black(frame):
                time.sleep(0.03)
                continue
            last_seq = seq
            h, w = frame.shape[:2]
            scale = max_side / max(h, w)
            if scale < 1:
                frame = cv2.resize(frame, (int(w * scale), int(h * scale)),
                                   interpolation=cv2.INTER_AREA)
            ok, jpeg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
            if ok:
                frames.append(jpeg.tobytes())
            time.sleep(gap)
    finally:
        if own:
            camera.stop()
    return frames


def log_camera_startup() -> None:
    logger.info("camera: opencv=%s, working indices=%s", HAS_CV2,
                probe_webcam_indices() if HAS_CV2 else [])
