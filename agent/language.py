"""Azerbaijani text handling: wake phrases, cancel phrases, entity normalisation.

Intent and argument extraction is Gemini's job — this module deliberately does
not parse commands. What it does is the narrow mechanical part the model
cannot do for us: matching a *stored* name ("Elvin", "WhatsApp") against the
*inflected* form the user actually said ("Elvinə", "WhatsApp-ı").

Azerbaijani is agglutinative, so suffixes stack onto the stem. Stripping them
by rule is small and reliable; the alternative — asking the model to also
return the nominative form — is one more thing it can get wrong.

Wake and cancel phrases live here and nowhere else.
"""

from __future__ import annotations

import re
import unicodedata

# ── Wake phrases ─────────────────────────────────────────────────────────────
# All of these resolve to a single WAKE intent.
WAKE_PHRASES: tuple[str, ...] = (
    "mira",
    "hey mira",
    "mira uyan",
    "uyan mira",
    "uyan",
    "oyan",
    "oyan mira",
    "wake up",
    "wake up mira",
    "get up",
    "hey jarvis",
    "jarvis",
)

# ── Cancel phrases ───────────────────────────────────────────────────────────
CANCEL_PHRASES: tuple[str, ...] = (
    "dayan",
    "day an",
    "stop",
    "ləğv et",
    "legv et",
    "ləğv",
    "legv",
    "iptal",
    "vazgeç",
    "vazgec",
    "cancel",
    "dur",
    "kes",
    "saxla",
    "bəsdir",
    "besdir",
)

CONFIRM_YES: tuple[str, ...] = (
    "bəli", "beli", "hə", "he", "hə bəli", "təsdiq", "tesdiq", "təsdiqlə",
    "yes", "evet", "tamam", "oldu", "davam et", "göndər", "gonder", "ok", "okay",
)

CONFIRM_NO: tuple[str, ...] = (
    "xeyr", "yox", "no", "hayır", "hayir", "olmaz", "istəmirəm", "istemirem",
    "ləğv et", "legv et", "cancel", "dayan", "vazgeç", "vazgec",
)


# ── Normalisation ────────────────────────────────────────────────────────────

# Azerbaijani-specific folding. str.casefold() gets most of this right, but
# 'I'/'ı' and 'İ'/'i' are distinct letters here and the default mapping is wrong.
_FOLD = str.maketrans({
    "İ": "i", "I": "ı", "Ə": "ə", "Ğ": "ğ", "Ö": "ö",
    "Ş": "ş", "Ü": "ü", "Ç": "ç",
})

# ASCII-isation for fuzzy comparison, so "Elvin" matches a contact stored as
# "Elvın" and "gonder" matches "göndər".
_ASCII = str.maketrans({
    "ə": "e", "ı": "i", "ö": "o", "ü": "u", "ş": "s", "ç": "c", "ğ": "g",
})


def fold(text: str) -> str:
    """Lowercase with correct Azerbaijani letter handling."""
    return (text or "").translate(_FOLD).lower().strip()


def ascii_fold(text: str) -> str:
    """Lowercase and strip diacritics — for tolerant comparison only."""
    folded = fold(text).translate(_ASCII)
    decomposed = unicodedata.normalize("NFKD", folded)
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def normalize(text: str) -> str:
    """Collapse whitespace and punctuation for phrase matching."""
    cleaned = re.sub(r"[^\w\s-]", " ", fold(text))
    return " ".join(cleaned.split())


# Suffix groups, longest first so that -ndən is tried before -ən.
# Covers dative, accusative, locative, ablative, genitive and plural.
_SUFFIXES: tuple[str, ...] = (
    "lardan", "lərdən", "ların", "lərin", "lara", "lərə", "ları", "ləri",
    "nızın", "nizin", "nunun", "nünün",
    "ndan", "ndən", "nnan", "nnən",
    "dan", "dən", "tan", "tən",
    "nın", "nin", "nun", "nün",
    "nda", "ndə", "da", "də", "ta", "tə",
    "nı", "ni", "nu", "nü",
    "ın", "in", "un", "ün",
    "ya", "yə", "ye",
    "lar", "lər",
    "a", "ə", "ı", "i", "u", "ü",
)

# Stems short enough that stripping would destroy them.
_MIN_STEM = 3


def strip_suffix(word: str) -> str:
    """Reduce an inflected Azerbaijani word toward its stem.

    Foreign names are usually written with a hyphen before the suffix
    ("WhatsApp-ı", "Steam-dən", "Discord-da"), which is unambiguous, so that
    case is handled first and exactly. Native inflection ("Elvinə") falls back
    to longest-match suffix stripping.
    """
    raw = (word or "").strip()
    if not raw:
        return ""

    if "-" in raw:
        head, _, tail = raw.rpartition("-")
        if head and fold(tail) in _SUFFIXES:
            return head
        if head and len(tail) <= 5:
            return head

    folded = fold(raw)
    for suffix in _SUFFIXES:
        if folded.endswith(suffix) and len(folded) - len(suffix) >= _MIN_STEM:
            return raw[: len(raw) - len(suffix)]
    return raw


def possible_stems(word: str) -> set[str]:
    """Every stem the word could reduce to, plus the word itself.

    Suffix stripping is genuinely ambiguous: "Elvini" is Elvin+i (accusative),
    but "-ni" is also a real suffix, so a single longest-match strip yields
    "Elvi" and loses the name. Rather than guess, produce all candidates and
    let the caller match against known names — the known name disambiguates.
    """
    raw = (word or "").strip()
    if not raw:
        return set()
    out = {raw}

    if "-" in raw:
        head, _, tail = raw.rpartition("-")
        if head and (fold(tail) in _SUFFIXES or len(tail) <= 5):
            out.add(head)

    folded = fold(raw)
    for suffix in _SUFFIXES:
        if folded.endswith(suffix) and len(folded) - len(suffix) >= _MIN_STEM:
            out.add(raw[: len(raw) - len(suffix)])
    return {v for v in out if v}


def name_variants(name: str) -> set[str]:
    """Forms a stored name might appear as, for matching against speech."""
    base = (name or "").strip()
    if not base:
        return set()
    out: set[str] = set()
    for stem in possible_stems(base) | {base}:
        out |= {stem, fold(stem), ascii_fold(stem)}
    return {v for v in out if v}


def matches_name(spoken: str, stored: str) -> bool:
    """Does a spoken (possibly inflected) name refer to a stored name?"""
    spoken_forms = {ascii_fold(s) for s in possible_stems(spoken)}
    spoken_forms.discard("")
    if not spoken_forms:
        return False

    targets: set[str] = set()
    for variant in name_variants(stored):
        folded = ascii_fold(variant)
        if not folded:
            continue
        targets.add(folded)
        # A stored full name matches when any single part matches.
        for part in folded.split():
            targets |= {ascii_fold(p) for p in possible_stems(part)}
    targets.discard("")

    return bool(spoken_forms & targets)


def _phrase_hit(text: str, phrases: tuple[str, ...]) -> bool:
    normalized = normalize(text)
    if not normalized:
        return False
    ascii_norm = ascii_fold(normalized)
    for phrase in phrases:
        p = ascii_fold(normalize(phrase))
        if not p:
            continue
        if ascii_norm == p:
            return True
        if re.search(rf"(?:^|\s){re.escape(p)}(?:\s|$)", ascii_norm):
            return True
    return False


def is_wake_phrase(text: str) -> bool:
    """True if the utterance is (or contains) a wake phrase.

    Kept strict for short utterances: a long sentence that happens to contain
    "mira" is a command, not a wake-up, and treating it as a wake-up would
    swallow it.
    """
    normalized = normalize(text)
    if not normalized:
        return False
    if len(normalized.split()) > 4:
        return False
    return _phrase_hit(normalized, WAKE_PHRASES)


def is_cancel_phrase(text: str) -> bool:
    normalized = normalize(text)
    if not normalized or len(normalized.split()) > 5:
        return False
    return _phrase_hit(normalized, CANCEL_PHRASES)


def confirmation_answer(text: str) -> bool | None:
    """True = approve, False = reject, None = not an answer.

    Rejection is checked first because several phrases ("ləğv et") appear in
    both lists conceptually, and refusing is the safe reading.
    """
    normalized = normalize(text)
    if not normalized or len(normalized.split()) > 5:
        return None
    if _phrase_hit(normalized, CONFIRM_NO):
        return False
    if _phrase_hit(normalized, CONFIRM_YES):
        return True
    return None
