"""
Tek PyAudio instance — mikrofon + hoparlor catismasini azaltir.
"""

from __future__ import annotations

import threading

_lock = threading.Lock()
_pya = None


def get_pyaudio():
    global _pya
    with _lock:
        if _pya is None:
            import pyaudio  # type: ignore[reportMissingModuleSource]
            _pya = pyaudio.PyAudio()
        return _pya
