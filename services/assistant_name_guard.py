"""Asistan adi icin yerel icerik filtresi (kufur, hakaret, 18+)."""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path

MIN_LEN = 2
MAX_LEN = 24

_LEET = str.maketrans({
    "@": "a", "4": "a", "3": "e", "1": "i", "0": "o", "!": "i",
    "$": "s", "5": "s", "7": "t", "8": "b", "9": "g",
})

_BUILTIN_BLOCKED: tuple[str, ...] = (
    "amk", "amq", "aq", "oç", "oc", "orospu", "orosp", "piç", "pic",
    "sik", "siktir", "sikerim", "sikim", "yarrak", "yarak", "göt", "got",
    "saksocu", "ibne", "kahpe", "pezevenk", "dalyarak", "dallama",
    "gerizekali", "gerizekalı", "anan", "anani", "bacini", "bacını",
    "serefsiz", "şerefsiz",
    "fuck", "fuk", "fck", "shit", "bitch", "bastard", "cunt", "dick",
    "cock", "pussy", "penis", "vagina", "porn", "porno", "xxx",
    "nigger", "nigga", "faggot", "retard", "whore", "slut", "rape",
    "nazi", "hitler",
)

_NAME_ALLOWED = re.compile(r"^[\w\s\-']+$", re.UNICODE)


def _normalize_token(s: str) -> str:
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.translate(_LEET).casefold()
    return re.sub(r"[^a-z0-9\u00c0-\u024f]", "", s)


def _load_extra_blocklist() -> frozenset[str]:
    path = Path(__file__).resolve().parent.parent / "config" / "name_blocklist.txt"
    extra: set[str] = set()
    try:
        if path.is_file():
            for line in path.read_text(encoding="utf-8").splitlines():
                token = line.strip()
                if token and not token.startswith("#"):
                    extra.add(_normalize_token(token))
    except Exception:
        pass
    return frozenset(extra)


_BLOCKED: frozenset[str] = frozenset(
    _normalize_token(t) for t in _BUILTIN_BLOCKED if _normalize_token(t)
) | _load_extra_blocklist()

# 4+ harf: birlesik yazimda da yakala; 2-3 harf: yalnizca tam kelime
_SHORT_TOKEN_MAX = 3


def _collapsed(name: str) -> str:
    s = unicodedata.normalize("NFKD", name.strip())
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.translate(_LEET).casefold()
    return re.sub(r"[^a-z0-9\u00c0-\u024f]", "", s)


def _word_tokens(name: str) -> list[str]:
    parts = re.split(r"[\s\-']+", name.strip())
    return [_collapsed(p) for p in parts if p.strip()]


def _has_blocked(collapsed: str, words: list[str]) -> bool:
    for token in _BLOCKED:
        if len(token) <= 1:
            continue
        if len(token) <= _SHORT_TOKEN_MAX:
            if token in words:
                return True
        elif token in collapsed:
            return True
    return False


def validate_assistant_name(name: str) -> tuple[bool, str]:
    """(ok, error_message) — error_message bos ise gecerli."""
    raw = (name or "").strip()
    if len(raw) < MIN_LEN:
        return False, f"Ad en az {MIN_LEN} karakter olmali."
    if len(raw) > MAX_LEN:
        return False, f"Ad en fazla {MAX_LEN} karakter olabilir."

    if not _NAME_ALLOWED.match(raw):
        return False, "Yalnizca harf, rakam, bosluk, tire ve kesme isareti kullanin."

    if re.search(r"(.)\1{4,}", raw, re.IGNORECASE):
        return False, "Cok fazla tekrarlayan harf var."

    if re.search(r"https?://|www\.|@", raw, re.IGNORECASE):
        return False, "Link veya e-posta kullanilamaz."

    collapsed = _collapsed(raw)
    if not collapsed:
        return False, "Gecerli bir ad girin."

    words = _word_tokens(raw)
    if _has_blocked(collapsed, words):
        return False, "Bu ad uygun degil. Lutfen saygili bir ad secin."

    return True, ""


def sanitize_assistant_name(name: str) -> str:
    return re.sub(r"\s+", " ", (name or "").strip())
