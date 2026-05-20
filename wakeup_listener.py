"""
Çift alkış tetikleyici.
2 saniye içinde 2 alkış → on_wake() çağırır.
"""

import math
import struct
import threading
import time
from typing import Callable

from services.pyaudio_shared import get_pyaudio

SAMPLE_RATE    = 16000
CHUNK          = 1024       # ~64 ms/kare
CLAP_THRESHOLD = 3200       # Int16 RMS eşiği — daha katı
CLAP_MIN_GAP   = 0.18       # Aynı alkışın çerçevelere yayılmasını önler
CLAP_WINDOW    = 1.4        # İki alkış bu kadar saniye içinde olmalı
WAKE_COOLDOWN  = 5.0        # Tetiklendikten sonra bu kadar bekle


def _rms(data: bytes) -> float:
    count = len(data) // 2
    if count == 0:
        return 0.0
    shorts = struct.unpack(f"{count}h", data)
    return math.sqrt(sum(s * s for s in shorts) / count)


class WakeGestureListener:
    def __init__(self, on_wake: Callable[[], None]):
        self._on_wake = on_wake
        self._running = False

    def start(self):
        self._running = True
        threading.Thread(target=self._loop, daemon=True, name="WakeClap").start()

    def stop(self):
        self._running = False

    def _loop(self):
        pa = get_pyaudio()
        import pyaudio
        stream = pa.open(
            format=pyaudio.paInt16,
            channels=1,
            rate=SAMPLE_RATE,
            input=True,
            frames_per_buffer=CHUNK,
        )
        clap_times: list[float] = []
        last_wake = 0.0
        try:
            while self._running:
                data = stream.read(CHUNK, exception_on_overflow=False)
                rms  = _rms(data)
                now  = time.monotonic()

                # Wake cooldown'da hicbir sey yapma
                if now - last_wake < WAKE_COOLDOWN:
                    continue

                # Pencere dışı eski alkışları temizle
                clap_times = [t for t in clap_times if now - t < CLAP_WINDOW]

                if rms > CLAP_THRESHOLD:
                    if not clap_times or (now - clap_times[-1]) > CLAP_MIN_GAP:
                        clap_times.append(now)
                        print(f"[Wake] 👏 Alkış #{len(clap_times)}")

                        if len(clap_times) >= 2:
                            clap_times = []
                            last_wake = now
                            print("[Wake] ✅ Çift alkış — ekrana geçiliyor")
                            try:
                                self._on_wake()
                            except Exception as exc:
                                print(f"[Wake] on_wake hata: {exc}")
        finally:
            stream.stop_stream()
            stream.close()
