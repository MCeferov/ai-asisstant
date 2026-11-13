"""Connection failure classification.

A rejected API key used to be reported to the user as "connection lost or no
internet", which sends them to debug their router instead of their key. These
tests pin the distinction.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import computer  # noqa: E402
computer.ensure_ready()

from main import MiraLive  # noqa: E402

classify = MiraLive._classify_failure


def _reason(text: str):
    result = classify(Exception(text))
    return result[0] if result else None


def test_leaked_key_is_identified():
    # The exact message Google returns when secret scanning revokes a key.
    assert _reason("1008 None. Your API key was reported as leaked. "
                   "Please use another API key.") == "leaked_key"


def test_invalid_key_variants():
    for text in ("API key not valid. Please pass a valid API key.",
                 "API_KEY_INVALID",
                 "UNAUTHENTICATED: request had invalid authentication"):
        assert _reason(text) == "invalid_key", text


def test_permission_and_quota():
    assert _reason("PERMISSION_DENIED: caller lacks permission") == "no_access"
    assert _reason("429 RESOURCE_EXHAUSTED: quota exceeded") == "quota"


def test_real_network_failure_is_still_network():
    for text in ("getaddrinfo failed",
                 "Connection refused",
                 "Network is unreachable"):
        assert _reason(text) == "network", text


def test_unknown_failure_is_not_misattributed():
    # Anything unrecognised must fall through to the generic path rather than
    # being labelled as a network or key problem.
    assert _reason("internal server error while streaming") is None


def test_key_errors_carry_actionable_instructions():
    for text in ("Your API key was reported as leaked.",
                 "API key not valid."):
        message = classify(Exception(text))[1]
        assert "Tənzimləmələr" in message or "aistudio" in message, message


def test_key_errors_do_not_blame_the_network():
    message = classify(Exception("Your API key was reported as leaked."))[1]
    assert "internet" not in message.lower()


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
