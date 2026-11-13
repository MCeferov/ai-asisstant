"""WhatsApp inbox store: one notification is one message, however often it is read."""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import services.whatsapp_inbox_store as store  # noqa: E402


def _reset():
    store._store.clear()


def test_rereading_the_same_toasts_does_not_duplicate_them():
    _reset()
    now = time.time()
    for _ in range(3):                                   # three inbox queries
        store.record_inbox_message("Elnur", "salam", received_at=now - 120)
        store.record_inbox_message("Team", "toplantı 10-da", received_at=now - 60)
    names = [m.sender for m in store.get_recent_inbox_messages(30, 60)]
    assert names == ["Elnur", "Team"], names


def test_arrival_time_is_kept():
    _reset()
    store.record_inbox_message("Elnur", "salam", received_at=1234.5)
    assert store._store[-1].received_at == 1234.5


def test_a_new_message_with_the_same_text_later_is_kept():
    _reset()
    store.record_inbox_message("Elnur", "ok", received_at=1000.0)
    store.record_inbox_message("Elnur", "ok", received_at=1600.0)
    assert len(store._store) == 2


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
