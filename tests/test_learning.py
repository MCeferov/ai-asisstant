"""Learning memory: contacts resolved before, and lessons the model wrote.

Runs against a temporary memory file — the user's memory.json is untouched.
"""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import memory.memory_manager as mm  # noqa: E402


def with_temp_memory(fn):
    def run():
        real = mm.MEMORY_FILE
        with tempfile.TemporaryDirectory() as tmp:
            mm.MEMORY_FILE = Path(tmp) / "memory.json"
            try:
                fn()
            finally:
                mm.MEMORY_FILE = real
    run.__name__ = fn.__name__
    return run


@with_temp_memory
def test_learned_contact_round_trip_ignores_case_and_diacritics():
    assert mm.learned_contact("Elnur") == ""
    mm.remember_contact("Elnur", "Elnur Hüseynov")
    assert mm.learned_contact("elnur") == "Elnur Hüseynov"
    assert mm.learned_contact("ELNUR ") == "Elnur Hüseynov"


@with_temp_memory
def test_full_name_is_not_stored_as_its_own_alias():
    mm.remember_contact("Team", "Team")
    assert mm.load_memory() == {}


@with_temp_memory
def test_forgetting_a_contact_removes_only_that_one():
    mm.remember_contact("Elnur", "Elnur Hüseynov")
    mm.remember_contact("Ana", "Anam")
    mm.forget_contact("Elnur")
    assert mm.learned_contact("Elnur") == ""
    assert mm.learned_contact("Ana") == "Anam"


@with_temp_memory
def test_lessons_are_rendered_as_rules_to_follow():
    mm.update_memory({"lessons": {"roya": {"value": "Röya müğənnidir — Spotify-da axtar."}},
                      "identity": {"name": {"value": "Tərlan"}}})
    text = mm.format_memory_for_prompt(mm.load_memory())
    assert "ÖYRƏNDİKLƏRİN" in text
    assert "  - Röya müğənnidir — Spotify-da axtar." in text
    assert "identity/name: Tərlan" in text
    # Lessons appear once, in their own section, not also as raw memory.
    assert text.count("Röya") == 1


@with_temp_memory
def test_only_the_newest_lessons_reach_the_prompt():
    mm.update_memory({"lessons": {f"l{i}": {"value": f"qayda {i}"} for i in range(60)}})
    text = mm.format_memory_for_prompt(mm.load_memory())
    assert "qayda 59" in text and "qayda 19" not in text and "qayda 20" in text


@with_temp_memory
def test_an_interrupted_write_does_not_wipe_memory():
    """Measured before the fix: a torn memory.json + one remembered contact
    left only that contact — the user's name and every lesson were gone."""
    mm.update_memory({"identity": {"name": {"value": "Tərlan"}}, "lessons": {"a": {"value": "qayda"}}})
    mm.update_memory({"notes": {"x": {"value": "1"}}})          # creates the .bak
    raw = mm.MEMORY_FILE.read_text(encoding="utf-8")
    mm.MEMORY_FILE.write_text(raw[: len(raw) // 2], encoding="utf-8")
    mm.remember_contact("Elnur", "Elnur Hüseynov")
    mem = mm.load_memory()
    assert mem["identity"]["name"]["value"] == "Tərlan", mem
    assert mem["lessons"]["a"]["value"] == "qayda"
    assert mem["contacts"]["elnur"]["value"] == "Elnur Hüseynov"


@with_temp_memory
def test_writes_leave_no_temp_files():
    mm.update_memory({"a": {"b": {"value": "c"}}})
    mm.update_memory({"a": {"d": {"value": "e"}}})
    names = sorted(p.name for p in mm.MEMORY_FILE.parent.iterdir())
    assert names == ["memory.json", "memory.json.bak"], names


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
