"""WhatsApp screen-reading logic, on synthetic OCR boxes — no app, no OCR.

Coordinates are the ones measured on a real WhatsApp Desktop window at 125 %
display scale (1938x1038): sidebar x < 520, search box y≈193, conversation
header title y≈100 with the member line at y≈133, composer placeholder y≈960.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from computer.screen import TextMatch  # noqa: E402
from integrations import messaging as m  # noqa: E402


class _Image:
    size = (1920, 1040)


def words(*rows):
    """rows: (x, y, "text with spaces") → one TextMatch per word, 10 px apart."""
    out = []
    for x, y, text in rows:
        for word in text.split():
            width = 11 * len(word)
            out.append(TextMatch(word, x, y, width, 18))
            x += width + 10
    return out


def snap(*rows):
    return m.Snapshot(_Image(), (0, 0), words(*rows), 1.25)


SIDEBAR_CHROME = [
    (80, 30, "WhatsApp"), (143, 103, "Chats"), (160, 265, "All Unread 99"),
    (918, 590, "Send document"), (1095, 590, "Add contact"),
]


def results(query, *rows):
    return snap(*SIDEBAR_CHROME, (217, 193, query), (142, 351, "Chats"), *rows)


# ── fuzzy text ───────────────────────────────────────────────────────────────

def test_fuzzy_contains_survives_ocr_misreading_azerbaijani_letters():
    sent = "Sabah saat 8-də görüşürük"
    ocr = "Sabah saat 8-da gorusurilk 15:47"           # en-US OCR output
    assert m.fuzzy_contains(ocr, sent)
    assert m.fuzzy_contains("blah\nSabah saat 8-də\ngörüşürük\n15:47", sent), "line wraps"
    assert not m.fuzzy_contains("Axşam zəng edərəm", sent)


def test_name_match_full_and_exact():
    assert m.name_match("Elvin Məmmədov 15:47", "Elvin") == (True, False)
    assert m.name_match("Elvin Məmmədov 15:47", "Elvin Məmmədov") == (True, True)
    assert m.name_match("Elvin Mammadov", "Elvinə")[0], "dative suffix + OCR folding"
    assert m.name_match("Elnur Hiiseynov", "Elnur Hüseynov")[0], "OCR misread ü"
    assert not m.name_match("Elmar Quliyev", "Elvin")[0]


# ── search results ───────────────────────────────────────────────────────────

def test_search_box_echo_is_never_a_result():
    pick = m.pick_search_result(m.WHATSAPP, results("Elvin"), "Elvin")
    assert pick.line is None and not pick.ambiguous


def test_picks_the_row_title_not_its_preview_or_message_hits():
    s = results(
        "Elvin",
        (247, 420, "Elvin Məmmədov"), (426, 420, "15:47"),
        (247, 460, "Elvin: sabah gəlirəm"),            # group preview with sender
        (142, 700, "Messages"),
        (150, 750, "Elvin Quliyev"), (150, 785, "salam Elvin"),
    )
    pick = m.pick_search_result(m.WHATSAPP, s, "Elvin")
    assert pick.line is not None and pick.line.name == "Elvin Məmmədov", pick


def test_two_different_people_with_the_same_first_name_is_ambiguous():
    s = results(
        "Elvin",
        (247, 420, "Elvin Məmmədov"), (426, 420, "15:47"),
        (247, 540, "Elvin Quliyev"), (426, 540, "12:01"),
    )
    pick = m.pick_search_result(m.WHATSAPP, s, "Elvin")
    assert pick.line is None
    assert set(pick.ambiguous) == {"Elvin Məmmədov", "Elvin Quliyev"}, pick.ambiguous


def test_full_name_resolves_the_ambiguity():
    s = results(
        "Elvin Quliyev",
        (247, 420, "Elvin Məmmədov"), (426, 420, "15:47"),
        (247, 540, "Elvin Quliyev"), (426, 540, "12:01"),
    )
    pick = m.pick_search_result(m.WHATSAPP, s, "Elvin Quliyev")
    assert pick.line is not None and pick.line.top == 540


def test_member_list_previews_are_ignored():
    s = results("Teymur", (247, 640, "Ai dərsləri"), (247, 673, "~Arzu & ~Teymur A..."))
    assert m.pick_search_result(m.WHATSAPP, s, "Teymur").line is None


def test_spelled_out_acronym_matches_the_chat_name():
    assert m.sounds_like_acronym("odisi", "ODC")
    assert m.sounds_like_acronym("o di si", "ODC")
    assert not m.sounds_like_acronym("Elvin", "ODC")
    assert m.name_match("ODC & Khazarsoft", "odisi")[0]
    assert m.name_match("ODC & Khazarsoft", "odisi qrupundan")[0], "'qrup' is not part of a name"
    assert not m.name_match("odc mebel", "odisi")[0], "only an upper-case acronym is spelled out"


def test_chat_list_titles_are_rows_with_a_timestamp():
    s = snap(*SIDEBAR_CHROME,
             (247, 413, "Soulmate"), (425, 413, "15:39"), (247, 450, "nusssss..."),
             (247, 532, "ODC & Khaza..."), (424, 532, "15:51"), (247, 570, "~Odchuqug: e.."),
             (247, 650, "HighFinance ..."), (424, 650, "Yesterday"))
    titles = [t.name for t in m.visible_chat_titles(m.WHATSAPP, s)]
    assert titles == ["Soulmate", "ODC & Khaza...", "HighFinance ..."], titles
    hits = [t.name for t in m.visible_chat_titles(m.WHATSAPP, s) if m.name_match(t.name, "odisi")[0]]
    assert hits == ["ODC & Khaza..."], hits


def test_a_longer_name_is_not_the_same_person():
    # "Elnura" is a different contact, not "Elnur" with a suffix: suffixes are
    # stripped from what the user said, never from a name on screen.
    assert not m.name_match("Elnura", "Elnur")[0]
    s = results("Elnur", (247, 420, "Elnur Huseynov"), (426, 420, "15:47"),
                (247, 540, "Elnura"), (426, 540, "12:01"))
    pick = m.pick_search_result(m.WHATSAPP, s, "Elnur")
    assert pick.line is not None and pick.line.name == "Elnur Huseynov", pick


def test_spoken_suffix_still_matches():
    assert m.name_match("Elnur Mammadov", "Elnurə")[0]
    assert m.name_match("Elnur Mammadov", "Elnura")[0], "dative of Elnur said aloud"


def test_truncated_title_and_its_preview_are_one_person():
    s = results("Elnur", (247, 420, "Elnur Hüs... Yesterday"), (247, 460, "Elnur Hüseynov is al..."))
    pick = m.pick_search_result(m.WHATSAPP, s, "Elnur")
    assert pick.line is not None and not pick.ambiguous, pick
    assert m.name_match("Elnur Hüs...", "Elnur Hüseynov")[0]


# ── header / composer ────────────────────────────────────────────────────────

def test_search_box_is_not_part_of_the_header():
    s = snap(*SIDEBAR_CHROME, (217, 193, "Zzqx Nonexistent"))
    assert m.header_text(m.WHATSAPP, s) == "", m.header_text(m.WHATSAPP, s)


def test_unread_badge_in_the_icon_rail_is_not_the_title():
    # Measured on a 1000x750 (non-maximised) window: badge "96" sits at y≈75 in
    # the left rail, above the chat title at y≈92.
    s = snap((80, 30, "WhatsApp"), (68, 75, "96"), (295, 92, "Team"),
             (295, 118, "Elnur, Tərlan, You"))
    assert m.header_text(m.WHATSAPP, s) == "Team", m.header_text(m.WHATSAPP, s)


def test_header_is_the_title_line_only():
    s = snap(*SIDEBAR_CHROME, (634, 100, "Team"), (634, 133, "Elnur, Tərlan, You"))
    title = m.header_text(m.WHATSAPP, s)
    assert title == "Team", title
    assert not m.name_match(title, "Elnur")[0], "a member of the group is not the chat"


def test_composer_placeholder_found_and_typed_text_is_not_mistaken_for_it():
    s = snap(*SIDEBAR_CHROME, (685, 960, "Type a message"))
    assert m.find_composer_placeholder(m.WHATSAPP, s) is not None
    s = snap(*SIDEBAR_CHROME, (685, 960, "zəhmət olmasa mesaj yazın sabah"))
    assert m.find_composer_placeholder(m.WHATSAPP, s) is None


def test_newlines_are_shift_enter_not_send():
    calls = []
    real_hotkey, real_type = m.C.hotkey, m.C.type_text
    m.C.hotkey = lambda *k: calls.append(("hotkey",) + k)
    m.C.type_text = lambda t: calls.append(("type", t))
    try:
        m._type_multiline("salam\nsabah görüşək")
    finally:
        m.C.hotkey, m.C.type_text = real_hotkey, real_type
    assert calls == [("type", "salam"), ("hotkey", "shift", "enter"),
                     ("type", "sabah görüşək")], calls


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
