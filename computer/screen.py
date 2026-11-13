"""Screen capture and on-screen text location.

OCR runs on the Windows OCR engine through winsdk, which is already a
dependency. That choice is deliberate: it is offline, costs nothing per call,
and returns word-level bounding boxes — so text can be *clicked*, not just
read. Sending screenshots to a vision model would be slower, metered, and
would leak whatever is on screen.

Coordinates returned here are physical screen pixels and are only correct
because computer.desktop.ensure_dpi_awareness() has run.
"""

from __future__ import annotations

import asyncio
import io
import threading
from dataclasses import dataclass

from PIL import Image

from computer import desktop

_thread_local = threading.local()
_ocr_engine = None
_ocr_checked = False


def _grabber():
    """mss instances are not thread-safe, so keep one per thread."""
    grabber = getattr(_thread_local, "mss", None)
    if grabber is None:
        import mss

        grabber = mss.mss()
        _thread_local.mss = grabber
    return grabber


# ── Capture ──────────────────────────────────────────────────────────────────

def capture(region: tuple[int, int, int, int] | None = None) -> Image.Image | None:
    """Screenshot of a region (left, top, width, height), or the whole desktop."""
    try:
        if region is None:
            left, top, width, height = desktop.get_virtual_screen()
        else:
            left, top, width, height = region
        if width <= 0 or height <= 0:
            return None
        raw = _grabber().grab({"left": int(left), "top": int(top),
                               "width": int(width), "height": int(height)})
        return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
    except Exception as exc:
        print(f"[screen] capture failed: {exc}")
        return None


def _looks_empty(image: Image.Image, width: int, height: int) -> bool:
    """Did PrintWindow give us a frame with no real content?

    Hardware-composited windows (Chromium, Electron, WebView2 — so WhatsApp and
    Discord) frequently return just the title bar and chrome. Detect that by
    how few distinct colours the interior has.
    """
    try:
        interior = image.crop((
            int(width * 0.08), int(height * 0.15),
            int(width * 0.92), int(height * 0.9),
        ))
        colors = interior.getcolors(maxcolors=64)
        # getcolors returns None when there are more colours than maxcolors,
        # which is exactly what a real, populated window looks like.
        return colors is not None and len(colors) <= 8
    except Exception:
        return False


def capture_window(hwnd: int, *, allow_occluded: bool = True,
                   focus_if_needed: bool = False
                   ) -> tuple[Image.Image | None, tuple[int, int]]:
    """Screenshot of a window's own content, plus its (left, top) origin.

    Uses PrintWindow rather than grabbing the screen region, because a region
    grab returns whatever is *on top* at those coordinates. Reading a window
    that sits behind another one silently produced the wrong text — which is
    how "message sent" verification ended up inspecting an unrelated app.

    The origin is returned so callers can translate in-image coordinates back
    to screen coordinates for clicking.
    """
    if not desktop.window_exists(hwnd):
        return None, (0, 0)
    left, top, right, bottom = desktop._window_rect(hwnd)
    width, height = right - left, bottom - top
    if width <= 0 or height <= 0:
        return None, (left, top)

    if allow_occluded:
        image = _print_window(hwnd, width, height)
        if image is not None and not _looks_empty(image, width, height):
            return image, (left, top)

    if focus_if_needed:
        # The only reliable read for a composited window is the screen itself,
        # which means the window has to actually be on top. Acceptable here:
        # the assistant is operating that application on the user's behalf.
        import time

        desktop.restore_window(hwnd)
        time.sleep(0.35)
        left, top, right, bottom = desktop._window_rect(hwnd)
        width, height = right - left, bottom - top

    return capture((left, top, width, height)), (left, top)


def _gdi():
    """Private user32/gdi32 bindings with explicit 64-bit-safe signatures.

    ctypes.windll is shared process-wide, and other libraries (mss among them)
    set restype/argtypes on the same function objects. Depending on import
    order a handle came back as a 64-bit value that the untyped call then could
    not pass on — "OverflowError: int too long to convert" broke every WhatsApp
    tool in a live session. Own WinDLL instances cannot be changed by others.
    """
    global _GDI
    if _GDI is None:
        import ctypes
        from ctypes import wintypes as w

        user32, gdi32 = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
        sigs = (
            (user32.GetWindowDC, [w.HWND], w.HDC),
            (user32.ReleaseDC, [w.HWND, w.HDC], ctypes.c_int),
            (user32.PrintWindow, [w.HWND, w.HDC, w.UINT], w.BOOL),
            (gdi32.CreateCompatibleDC, [w.HDC], w.HDC),
            (gdi32.CreateCompatibleBitmap, [w.HDC, ctypes.c_int, ctypes.c_int], w.HBITMAP),
            (gdi32.SelectObject, [w.HDC, w.HGDIOBJ], w.HGDIOBJ),
            (gdi32.GetDIBits, [w.HDC, w.HBITMAP, w.UINT, w.UINT, ctypes.c_void_p,
                               ctypes.c_void_p, w.UINT], ctypes.c_int),
            (gdi32.DeleteObject, [w.HGDIOBJ], w.BOOL),
            (gdi32.DeleteDC, [w.HDC], w.BOOL),
        )
        for fn, args, res in sigs:
            fn.argtypes, fn.restype = args, res
        _GDI = (user32, gdi32)
    return _GDI


_GDI = None


def _print_window(hwnd: int, width: int, height: int) -> Image.Image | None:
    """Ask a window to render itself into a bitmap, occluded or not."""
    import ctypes

    user32, gdi32 = _gdi()

    window_dc = mem_dc = bitmap = None
    try:
        window_dc = user32.GetWindowDC(hwnd)
        if not window_dc:
            return None
        mem_dc = gdi32.CreateCompatibleDC(window_dc)
        bitmap = gdi32.CreateCompatibleBitmap(window_dc, width, height)
        if not mem_dc or not bitmap:
            return None
        gdi32.SelectObject(mem_dc, bitmap)

        # PW_RENDERFULLCONTENT (2) is what makes this work for Chromium and
        # other hardware-composited windows; without it they come back blank.
        if not user32.PrintWindow(hwnd, mem_dc, 2):
            if not user32.PrintWindow(hwnd, mem_dc, 0):
                return None

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32),
                ("biHeight", ctypes.c_int32), ("biPlanes", ctypes.c_uint16),
                ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
                ("biSizeImage", ctypes.c_uint32), ("biXPelsPerMeter", ctypes.c_int32),
                ("biYPelsPerMeter", ctypes.c_int32), ("biClrUsed", ctypes.c_uint32),
                ("biClrImportant", ctypes.c_uint32),
            ]

        header = BITMAPINFOHEADER()
        header.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        header.biWidth = width
        header.biHeight = -height          # negative = top-down rows
        header.biPlanes = 1
        header.biBitCount = 32
        header.biCompression = 0           # BI_RGB

        buffer = ctypes.create_string_buffer(width * height * 4)
        if not gdi32.GetDIBits(mem_dc, bitmap, 0, height, buffer,
                               ctypes.byref(header), 0):
            return None

        image = Image.frombuffer("RGB", (width, height), buffer,
                                 "raw", "BGRX", 0, 1)
        # A window that never rendered comes back solid black; treat that as a
        # failure so the caller can fall back to a screen grab.
        if image.getbbox() is None:
            return None
        return image
    except Exception as exc:
        print(f"[screen] PrintWindow failed: {exc}")
        return None
    finally:
        if bitmap:
            gdi32.DeleteObject(bitmap)
        if mem_dc:
            gdi32.DeleteDC(mem_dc)
        if window_dc:
            user32.ReleaseDC(hwnd, window_dc)


# ── OCR ──────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class TextMatch:
    text: str
    left: int
    top: int
    width: int
    height: int

    @property
    def center(self) -> tuple[int, int]:
        return (self.left + self.width // 2, self.top + self.height // 2)


def _get_ocr_engine():
    global _ocr_engine, _ocr_checked
    if _ocr_checked:
        return _ocr_engine
    _ocr_checked = True
    try:
        from winsdk.windows.media.ocr import OcrEngine

        engine = OcrEngine.try_create_from_user_profile_languages()
        if engine is None:
            # No OCR language pack for the user's profile languages; English is
            # present on virtually every Windows install.
            from winsdk.windows.globalization import Language

            engine = OcrEngine.try_create_from_language(Language("en-US"))
        _ocr_engine = engine
    except Exception as exc:
        print(f"[screen] Windows OCR unavailable: {exc}")
        _ocr_engine = None
    return _ocr_engine


def ocr_available() -> bool:
    return _get_ocr_engine() is not None


async def _recognize(image: Image.Image):
    from winsdk.windows.graphics.imaging import BitmapDecoder
    from winsdk.windows.storage.streams import DataWriter, InMemoryRandomAccessStream

    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="PNG")
    payload = buffer.getvalue()

    stream = InMemoryRandomAccessStream()
    writer = DataWriter(stream.get_output_stream_at(0))
    writer.write_bytes(payload)
    await writer.store_async()
    await writer.flush_async()
    stream.seek(0)

    decoder = await BitmapDecoder.create_async(stream)
    bitmap = await decoder.get_software_bitmap_async()
    engine = _get_ocr_engine()
    return await engine.recognize_async(bitmap)


def read_text_boxes(
    region: tuple[int, int, int, int] | None = None,
    *,
    image: Image.Image | None = None,
    origin: tuple[int, int] = (0, 0),
) -> list[TextMatch]:
    """OCR a region and return each word with its screen-space box."""
    if not ocr_available():
        return []
    if image is None:
        image = capture(region)
        if region is not None:
            origin = (region[0], region[1])
        else:
            vs = desktop.get_virtual_screen()
            origin = (vs[0], vs[1])
    if image is None:
        return []

    try:
        result = asyncio.run(_recognize(image))
    except RuntimeError:
        # Called from a thread that already owns a running loop.
        loop = asyncio.new_event_loop()
        try:
            result = loop.run_until_complete(_recognize(image))
        finally:
            loop.close()
    except Exception as exc:
        print(f"[screen] OCR failed: {exc}")
        return []

    ox, oy = origin
    matches: list[TextMatch] = []
    for line in result.lines:
        for word in line.words:
            rect = word.bounding_rect
            matches.append(TextMatch(
                text=word.text,
                left=int(ox + rect.x), top=int(oy + rect.y),
                width=int(rect.width), height=int(rect.height),
            ))
    return matches


def read_text(region: tuple[int, int, int, int] | None = None,
              *, image: Image.Image | None = None, hwnd: int | None = None) -> str:
    """Full recognised text of a window or region, line by line.

    Pass hwnd whenever the target is a specific application: it reads that
    window's own pixels, so a window behind another still reads correctly.
    """
    if not ocr_available():
        return ""
    if image is None and hwnd is not None:
        image, _ = capture_window(hwnd, focus_if_needed=True)
    if image is None:
        image = capture(region)
    if image is None:
        return ""
    try:
        result = asyncio.run(_recognize(image))
    except Exception as exc:
        print(f"[screen] OCR failed: {exc}")
        return ""
    return "\n".join(line.text for line in result.lines)


def find_text(
    needle: str,
    region: tuple[int, int, int, int] | None = None,
    *,
    hwnd: int | None = None,
) -> TextMatch | None:
    """Locate text on screen and return a clickable box.

    Multi-word needles are matched against consecutive OCR words, since the
    engine splits on whitespace. Matching is case-insensitive and ignores
    surrounding punctuation, which OCR attaches inconsistently.
    """
    target = " ".join((needle or "").split()).casefold()
    if not target:
        return None

    origin = (0, 0)
    image = None
    if hwnd is not None:
        image, origin = capture_window(hwnd)
        if image is None:
            return None

    words = read_text_boxes(region, image=image, origin=origin) if image is not None \
        else read_text_boxes(region)
    if not words:
        return None

    parts = target.split()
    n = len(parts)
    for i in range(len(words) - n + 1):
        window = words[i:i + n]
        joined = " ".join(w.text.strip(".,:;!?()[]\"'").casefold() for w in window)
        if joined == target:
            left = min(w.left for w in window)
            top = min(w.top for w in window)
            right = max(w.left + w.width for w in window)
            bottom = max(w.top + w.height for w in window)
            return TextMatch(needle, left, top, right - left, bottom - top)

    # Fall back to a substring hit on a single word (handles OCR joining).
    for word in words:
        if target in word.text.casefold():
            return word
    return None


def wait_for_text(
    needle: str,
    *,
    hwnd: int | None = None,
    region: tuple[int, int, int, int] | None = None,
    timeout: float = 8.0,
    poll: float = 0.4,
) -> TextMatch | None:
    """Poll until text appears on screen. The core of visual verification."""
    import time

    deadline = time.monotonic() + max(0.1, timeout)
    while time.monotonic() < deadline:
        match = find_text(needle, region, hwnd=hwnd)
        if match is not None:
            return match
        time.sleep(poll)
    return None
