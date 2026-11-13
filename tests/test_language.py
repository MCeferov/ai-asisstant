"""Azerbaijani normalisation, wake, cancel and confirmation phrase tests."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.language import (  # noqa: E402
    confirmation_answer, is_cancel_phrase, is_wake_phrase, matches_name, strip_suffix,
)


def test_hyphenated_app_names():
    cases = {
        "WhatsApp-ı": "WhatsApp",
        "WhatsApp-i": "WhatsApp",
        "Steam-dən": "Steam",
        "Steam-den": "Steam",
        "Discord-da": "Discord",
        "Discord-un": "Discord",
        "Chrome-u": "Chrome",
    }
    for inflected, expected in cases.items():
        assert strip_suffix(inflected) == expected, f"{inflected} -> {strip_suffix(inflected)}"


def test_native_name_inflection():
    for inflected in ["Elvinə", "Elvini", "Elvindən", "Elvinin", "Elvində"]:
        assert matches_name(inflected, "Elvin"), f"{inflected} did not match Elvin"


def test_short_stems_are_not_destroyed():
    # Stripping "a" from "Ana" would leave a 2-char stem; guard against it.
    assert len(strip_suffix("Ana")) >= 3


def test_full_name_matching():
    assert matches_name("Elvinə", "Elvin Məmmədov")
    assert matches_name("Məmmədova", "Elvin Məmmədov")


def test_non_matching_names_are_rejected():
    assert not matches_name("Elvinə", "Aynur")
    assert not matches_name("Cavid", "Elvin")


def test_wake_phrases():
    for phrase in ["Mira", "hey mira", "Mira uyan", "uyan", "wake up", "get up", "Oyan"]:
        assert is_wake_phrase(phrase), f"{phrase!r} not recognised as wake"


def test_long_sentence_is_not_a_wake_phrase():
    # Otherwise a real command would be swallowed as a wake-up.
    assert not is_wake_phrase("Mira WhatsApp-ı aç və Elvinə mesaj yaz")


def test_cancel_phrases():
    for phrase in ["dayan", "stop", "ləğv et", "legv et", "iptal", "cancel", "bəsdir"]:
        assert is_cancel_phrase(phrase), f"{phrase!r} not recognised as cancel"


def test_cancel_does_not_fire_on_normal_speech():
    assert not is_cancel_phrase("dayanacaqda gözləyirəm və sonra gedirəm")


def test_confirmation_answers():
    for yes in ["bəli", "hə", "təsdiq", "tamam", "yes", "göndər"]:
        assert confirmation_answer(yes) is True, f"{yes!r} should approve"
    for no in ["xeyr", "yox", "no", "olmaz", "ləğv et"]:
        assert confirmation_answer(no) is False, f"{no!r} should reject"
    assert confirmation_answer("hava necədir") is None


def test_rejection_wins_over_approval():
    # "ləğv et" appears in both concept spaces; refusing is the safe reading.
    assert confirmation_answer("ləğv et") is False


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  PASS  {name}")
            except AssertionError as exc:
                failures += 1
                print(f"  FAIL  {name}: {exc}")
    print(f"\n{'ALL PASSED' if not failures else f'{failures} FAILED'}")
    sys.exit(1 if failures else 0)
