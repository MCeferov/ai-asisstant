"""
Gemini Live PCM ciktisini yumusak calar — underrun / qirilma azaltir.
"""

from __future__ import annotations

# 24 kHz, mono, int16 -> 48000 byte/s
_BYTES_PER_SEC = 48000
_BLOCK_MS = 40
_BLOCK_BYTES = int(_BYTES_PER_SEC * _BLOCK_MS / 1000)  # 1920 byte
_PREBUFFER_MS = 120
_PREBUFFER_BYTES = int(_BYTES_PER_SEC * _PREBUFFER_MS / 1000)


class PcmPlaybackWriter:
    """Kucuk parcalari birlestirip sabit boyutta hoparlor bufferina yazar."""

    def __init__(self, stream):
        self._stream = stream
        self._buf = bytearray()
        self._primed = False

    def feed(self, chunk: bytes) -> None:
        if not chunk:
            return
        self._buf.extend(chunk)
        if not self._primed:
            if len(self._buf) < _PREBUFFER_BYTES:
                return
            self._primed = True
        while len(self._buf) >= _BLOCK_BYTES:
            block = bytes(self._buf[:_BLOCK_BYTES])
            del self._buf[:_BLOCK_BYTES]
            self._stream.write(block)

    def end_turn(self) -> None:
        """Turn bitince kalan sesi cal ve sonraki turn icin sifirla."""
        while len(self._buf) >= _BLOCK_BYTES:
            block = bytes(self._buf[:_BLOCK_BYTES])
            del self._buf[:_BLOCK_BYTES]
            self._stream.write(block)
        if self._buf:
            rem = bytes(self._buf)
            self._buf.clear()
            if len(rem) % 2:
                rem += b"\x00"
            self._stream.write(rem)
        self._primed = False

    def clear(self) -> None:
        self._buf.clear()
        self._primed = False
