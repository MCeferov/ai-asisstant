"""WhatsApp and Discord automation.

Both are Chromium shells, and neither exposes a usable input control through
UI Automation — WhatsApp's message box is a contenteditable div and Discord
does not populate its accessibility tree at all. So the path is the one both
apps are designed for: keyboard navigation, with OCR used to *observe* the
result before each next step.

Where the observation looks matters more than that it happens. The previous
version searched the whole window for the recipient's name, and the name is
always in the sidebar once it has been typed into search — so "conversation
opened" was always true, and a message typed into the search box was reported
as sent. Every check below is therefore tied to a screen zone:

* search results: the sidebar, below the search box, above the "Messages"
  section (whose hits are other people's messages that mention the query);
* the open conversation: the header strip at the top of the window;
* the draft: the composer, identified by its placeholder ("Type a message").

OCR text is compared fuzzily (diacritics folded, spaces ignored, similarity
threshold) because the Windows OCR engine is usually en-US and reads "ə", "ş",
"ğ" as other letters; an exact substring test failed on most Azerbaijani text.
"""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass
from difflib import SequenceMatcher

import computer as C
from agent.language import ascii_fold, possible_stems
from agent.registry import ToolContext, ToolResult
from memory.memory_manager import forget_contact, learned_contact, remember_contact


@dataclass(frozen=True)
class ChatApp:
    key: str
    display: str
    # Focuses the app's "find a conversation" box.
    search_hotkey: tuple[str, ...]
    # Placeholder shown by an empty composer, in the UI languages we expect.
    composer_markers: tuple[str, ...]
    # Section titles in the result list; everything from the first of
    # `results_end` downward is message-content hits, not conversations.
    section_titles: tuple[str, ...] = ()
    results_end: tuple[str, ...] = ()
    # Pick results by clicking the matching row (WhatsApp sidebar) rather than
    # Enter (Discord's quick switcher is built around Enter on the top hit).
    click_result: bool = True
    # Pixel offsets from the window top at 100 % display scale (multiplied by
    # the scale factor at runtime). Measured on WhatsApp Desktop at 125 %:
    # title bar ≈30, header title ≈100, search box ≈193, results ≥350.
    header_px: int = 132
    # Everything above this (at 100 % scale) is the title bar and search box,
    # where the typed query is echoed back — never a search result.
    results_top_px: int = 204
    # Width of the left icon rail (chats/calls/status icons with badges).
    rail_px: int = 0
    settle: float = 1.2


WHATSAPP = ChatApp(
    key="whatsapp",
    display="WhatsApp",
    # Ctrl+F searches chats, contacts and groups; Ctrl+N (used before) only
    # opened "New chat", which does not list groups.
    search_hotkey=("ctrl", "f"),
    composer_markers=("type a message", "bir mesaj yazin", "mesaj yazin"),
    section_titles=("chats", "contacts", "groups in common", "groups", "söhbətlər",
                    "kontaktlar", "sohbetler", "kişiler"),
    results_end=("messages", "mesajlar"),
    click_result=True,
    rail_px=88,
    settle=1.2,
)

DISCORD = ChatApp(
    key="discord",
    display="Discord",
    search_hotkey=("ctrl", "k"),
    composer_markers=("message",),
    click_result=False,
    header_px=100,
    settle=1.0,
)

APPS = {"whatsapp": WHATSAPP, "discord": DISCORD}

_TIME_RE = re.compile(r"^\d{1,2}[:.]\d{2}$|^\d{1,2}/\d{1,2}/\d{2,4}$|^\d+$")
# A row's time/date label only — not unread counters like "99".
_STAMP_RE = re.compile(r"^\d{1,2}[:.]\d{2}$|^\d{1,2}[/.]\d{1,2}[/.]\d{2,4}$")


# ── Text comparison ──────────────────────────────────────────────────────────

def _norm(text: str) -> str:
    """Fold for comparison: lowercase, no diacritics, letters/digits/spaces."""
    folded = ascii_fold(text or "")
    return " ".join(re.sub(r"[^\w\s]", " ", folded).split())


def fuzzy_contains(haystack: str, needle: str, threshold: float = 0.78) -> bool:
    """Is `needle` (approximately) somewhere in `haystack`?

    Spaces are removed from both sides so OCR line wrapping and word splitting
    do not matter; similarity tolerates the letters OCR misreads.
    """
    n = _norm(needle).replace(" ", "")
    h = _norm(haystack).replace(" ", "")
    if not n or not h:
        return False
    if n in h:
        return True
    size = len(n)
    if size > len(h):
        return SequenceMatcher(None, n, h).ratio() >= threshold
    matcher = SequenceMatcher(None, n, "", autojunk=False)
    for start in range(0, len(h) - size + 1):
        matcher.set_seq2(h[start:start + size])
        if matcher.real_quick_ratio() >= threshold and matcher.ratio() >= threshold:
            return True
    return False


def _token_strength(spoken: str, seen: str) -> int:
    """How a spoken word matches a word on screen: 2 same name, 1 OCR-near, 0 no.

    Direction matters. The user's word may carry a suffix ("Elnurə" → Elnur),
    but a name on screen is never inflected — stripping "-a" from a contact
    called "Elnura" made it an exact match for "Elnur" and could send a
    message to the wrong person.
    """
    a, b = _norm(spoken), _norm(seen)
    if not a or not b:
        return 0
    if a == b or b in {_norm(stem) for stem in possible_stems(spoken)}:
        return 2
    # OCR swaps letters ("Hüseynov" → "Hiiseynov"); it does not append them.
    # One name being the start of the other is a different name.
    if a.startswith(b) or b.startswith(a):
        return 0
    if len(a) >= 4 and len(b) >= 4 and SequenceMatcher(None, a, b).ratio() >= 0.8:
        return 1
    return 0


def _token_match(spoken: str, seen: str) -> bool:
    return _token_strength(spoken, seen) > 0


# How letters are said aloud (Azerbaijani, English, Russian-influenced), so a
# chat called "ODC" matches what speech recognition writes for "o-di-si".
_LETTER_NAMES = {
    "a": ("a", "ey"), "b": ("b", "be", "bi"), "c": ("c", "ce", "si", "se"),
    "d": ("d", "de", "di"), "e": ("e", "i"), "f": ("f", "ef"), "g": ("g", "ge", "ci", "ji"),
    "h": ("h", "he", "ha", "eyc"), "i": ("i", "ay"), "j": ("j", "je", "cey"),
    "k": ("k", "ke", "ka", "key"), "l": ("l", "el"), "m": ("m", "em"), "n": ("n", "en"),
    "o": ("o", "ou"), "p": ("p", "pe", "pi"), "q": ("q", "qe", "kyu"), "r": ("r", "er", "ar"),
    "s": ("s", "es"), "t": ("t", "te", "ti"), "u": ("u", "yu"), "v": ("v", "ve", "vi"),
    "w": ("dabl", "dablyu", "ve"), "x": ("x", "iks", "eks", "xe"), "y": ("y", "ye", "vay"),
    "z": ("z", "ze", "zet", "zi"),
}


_GENERIC_WORD_STEMS = ("qrup", "grup", "group", "sohbet", "chat", "kanal", "channel")


def _is_acronym(raw: str) -> bool:
    return 2 <= len(raw) <= 6 and raw.isalpha() and raw.isupper()


def sounds_like_acronym(spoken: str, acronym: str) -> bool:
    """Does the spoken word spell out the acronym letter by letter?"""
    said = _norm(spoken).replace(" ", "")
    letters = _norm(acronym)
    if len(said) < 2 or not letters.isalpha() or any(ch not in _LETTER_NAMES for ch in letters):
        return False
    for combo in itertools.islice(itertools.product(*(_LETTER_NAMES[ch] for ch in letters)), 2000):
        sound = "".join(combo)
        if said == sound or (len(said) >= 4 and SequenceMatcher(None, said, sound).ratio() >= 0.85):
            return True
    return False


def _word_strength(spoken: str, raw_token: str, truncated: bool = False) -> int:
    strength = _token_strength(spoken, raw_token)
    if strength:
        return strength
    if _is_acronym(raw_token) and sounds_like_acronym(spoken, raw_token):
        return 1
    # "Elnur Hüs…": a name cut short by the chat list still names the person.
    a, b = _norm(spoken), _norm(raw_token)
    if truncated and len(b) >= 2 and a.startswith(b):
        return 1
    return 0


def _word_matches(spoken: str, raw_token: str) -> bool:
    return _word_strength(spoken, raw_token) > 0


def _raw_tokens(text: str) -> list[str]:
    """Words as OCR wrote them (case kept, punctuation and times dropped)."""
    return [t for t in re.sub(r"[^\w\s]", " ", text or "").split() if not _TIME_RE.match(t)]


def name_match(text: str, recipient: str) -> tuple[bool, bool]:
    """(all recipient words are present, the line is exactly that name)."""
    # "ODC qrupu", "Team qrupundan": the kind of chat is not part of its name.
    # Words as spoken (not folded): suffix stripping needs the real letters —
    # "Elvinə" loses its "-ə", but folded "elvine" has no suffix to strip.
    spoken = re.sub(r"[^\w\s]", " ", recipient or "").split()
    wanted = [w for w in spoken if not _norm(w).startswith(_GENERIC_WORD_STEMS)] or spoken
    seen = _raw_tokens(text)
    if not wanted or not seen:
        return False, False
    cut = {m.group(1) for m in re.finditer(r"(\w+)\s*(?:\.\.\.|…)", text or "")}
    used: set[int] = set()
    all_strong = True
    for word in wanted:
        best, best_strength = None, 0
        for i, token in enumerate(seen):
            if i in used:
                continue
            strength = _word_strength(word, token, token in cut)
            if strength > best_strength:
                best, best_strength = i, strength
        if best is None:
            return False, False
        used.add(best)
        all_strong = all_strong and best_strength == 2
    return True, all_strong and len(used) == len(seen)


# ── Screen geometry ──────────────────────────────────────────────────────────

@dataclass
class Line:
    words: list
    left: int
    top: int
    right: int
    bottom: int

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)

    @property
    def name(self) -> str:
        """Line text without trailing times/dates/counters."""
        parts = [w.text for w in self.words
                 if not _TIME_RE.match(w.text.strip()) and _norm(w.text) not in _DAY_WORDS]
        return " ".join(parts).strip()


def group_lines(words, *, max_gap: int) -> list[Line]:
    """Group OCR words into visual lines: same row, horizontally close.

    Rows are formed first (vertical overlap), then each row is read left to
    right. Building lines in (top, left) order split "ODC & Khazarsoft" in
    two whenever the right-hand word's box sat a pixel higher.
    """
    rows: list[list] = []
    bounds: list[list[float]] = []
    for w in sorted(words, key=lambda w: w.top):
        mid = w.top + w.height / 2
        for row, b in zip(rows, bounds):
            if b[0] - 4 <= mid <= b[1] + 4:
                row.append(w)
                b[1] = max(b[1], w.top + w.height)
                break
        else:
            rows.append([w])
            bounds.append([w.top, w.top + w.height])

    def make(ws) -> Line:
        return Line(list(ws), min(w.left for w in ws), min(w.top for w in ws),
                    max(w.left + w.width for w in ws), max(w.top + w.height for w in ws))

    lines: list[Line] = []
    for row in rows:
        row.sort(key=lambda w: w.left)
        current = [row[0]]
        for w in row[1:]:
            prev = current[-1]
            if w.left - (prev.left + prev.width) <= max_gap:
                current.append(w)
            else:
                lines.append(make(current))
                current = [w]
        lines.append(make(current))
    return sorted(lines, key=lambda ln: (ln.top, ln.left))


@dataclass
class Snapshot:
    image: object
    origin: tuple[int, int]
    words: list
    scale: float

    @property
    def width(self) -> int:
        return self.image.size[0]

    @property
    def height(self) -> int:
        return self.image.size[1]

    def rel_y(self, w) -> int:
        return w.top - self.origin[1]

    def rel_x(self, w) -> int:
        return w.left - self.origin[0]


def _snapshot(hwnd: int) -> Snapshot | None:
    image, origin = C.screen.capture_window(hwnd, focus_if_needed=True)
    if image is None:
        return None
    words = C.screen.read_text_boxes(image=image, origin=origin)
    return Snapshot(image, origin, words, max(1.0, C.desktop.get_scale_factor()))


def find_composer_placeholder(app: ChatApp, snap: Snapshot):
    """The empty-composer placeholder line in the bottom part of the window."""
    bottom = [w for w in snap.words if snap.rel_y(w) > snap.height * 0.75]
    for line in group_lines(bottom, max_gap=int(40 * snap.scale)):
        text = _norm(line.text)
        for marker in app.composer_markers:
            # Length guard: a typed message that merely contains the words
            # "mesaj yazın" is not the placeholder.
            if len(text) <= len(_norm(marker)) + 4 and fuzzy_contains(text, marker, 0.85):
                return line
    return None


def header_text(app: ChatApp, snap: Snapshot) -> str:
    """The conversation title — the top line of the header strip.

    Only the top line: a group's second header line lists its members, so
    "Elnur" would otherwise match any group Elnur is in.
    """
    top_limit = app.header_px * snap.scale
    title_bar = 42 * snap.scale
    # The left icon rail carries unread badges ("96") at header height.
    rail = app.rail_px * snap.scale
    words = [w for w in snap.words
             if title_bar < snap.rel_y(w) < top_limit and snap.rel_x(w) > rail
             and _norm(w.text) not in {"chats", "whatsapp", "discord"}]
    lines = [ln for ln in group_lines(words, max_gap=int(60 * snap.scale))
             if any(ch.isalpha() for ch in ln.text)]
    return min(lines, key=lambda ln: ln.top).text if lines else ""


def _looks_like_preview(text: str) -> bool:
    """Second line of a result row: "Elnur: …", "You: …", "~Arzu & ~Teymur",
    "Elnur, Tərlan, You" — sender prefixes and member lists, not titles."""
    head = text.strip()
    # Group names can contain "&" ("ODC & Khazarsoft"); member lists in a
    # preview mark non-contacts with "~" ("~Arzu & ~Teymur") or use commas.
    if head[:1] in "~—-" or "~" in head:
        return True
    first_words = head.split()[:2]
    return any(w.endswith(":") for w in first_words) or "," in head


_DAY_WORDS = {"yesterday", "today", "dunen", "bugun", "monday", "tuesday", "wednesday",
              "thursday", "friday", "saturday", "sunday"}


def _sidebar_right(snap: Snapshot) -> float:
    """Right edge of the chat list: the search box spans it. Without that row
    (not on screen), assume the list may take most of a narrow window."""
    band = [w for w in snap.words
            if 120 * snap.scale < snap.rel_y(w) < 215 * snap.scale]
    for line in group_lines(band, max_gap=int(40 * snap.scale)):
        if any(_norm(w.text) in ("search", "axtar", "ara") for w in line.words):
            return line.right - snap.origin[0] + 40 * snap.scale
    return snap.width * 0.6


def visible_chat_titles(app: ChatApp, snap: Snapshot) -> list[Line]:
    """Titles of the chat rows in the sidebar.

    A row is a title line with its preview ~40 px below (100 % scale), and in
    wide windows a time label at its right end. Narrow windows drop the time
    labels from OCR, so the title/preview pairing is the primary signal.
    """
    top = app.results_top_px * snap.scale
    words = [w for w in snap.words
             if snap.rel_x(w) < _sidebar_right(snap) and snap.rel_y(w) > top]
    lines = group_lines(words, max_gap=int(60 * snap.scale))
    sections = {_norm(t) for t in app.section_titles + app.results_end}

    def is_stamp(ln: Line) -> bool:
        return bool(_STAMP_RE.match(ln.text.strip())) or _norm(ln.text) in _DAY_WORDS

    def usable(ln: Line) -> bool:
        text = ln.name
        return (sum(ch.isalpha() for ch in text) >= 2 and not is_stamp(ln)
                and _norm(text) not in sections and not _norm(text).startswith("all unread"))

    stamps = [ln for ln in lines if is_stamp(ln)]
    near = 14 * snap.scale
    gap_lo, gap_hi = 25 * snap.scale, 50 * snap.scale
    candidates = [ln for ln in lines if usable(ln)]
    titles: list[Line] = []
    used_as_preview: set[int] = set()
    for i, ln in enumerate(candidates):
        if i in used_as_preview or _looks_like_preview(ln.name):
            continue
        last = ln.words[-1].text.strip()
        stamped = bool(_STAMP_RE.match(last)) or _norm(last) in _DAY_WORDS or any(
            abs(st.top - ln.top) < near and st.left > ln.left for st in stamps)
        below = next((j for j, other in enumerate(candidates)
                      if j > i and gap_lo <= other.top - ln.top <= gap_hi
                      and ln.left - near <= other.left <= ln.left + 60 * snap.scale), None)
        if stamped or below is not None:
            titles.append(ln)
            if below is not None:
                used_as_preview.add(below)
    return titles


@dataclass
class Pick:
    line: Line | None = None
    ambiguous: tuple[str, ...] = ()


def pick_search_result(app: ChatApp, snap: Snapshot, recipient: str) -> Pick:
    """Find the conversation row for `recipient` in the search results.

    Excludes the search box (where the query is echoed), section titles, and
    every line from the "Messages" section down. If several
    *different* names match and none is exact, report them instead of guessing.
    """
    sidebar = [w for w in snap.words if snap.rel_x(w) < snap.width * 0.6]
    lines = group_lines(sidebar, max_gap=int(60 * snap.scale))

    results_top = app.results_top_px * snap.scale
    candidates: list[tuple[Line, bool]] = []
    for line in lines:
        if snap.rel_y(line) < results_top:
            continue
        norm = _norm(line.name)
        if not norm:
            continue
        if norm in {_norm(t) for t in app.results_end}:
            break
        if norm in {_norm(t) for t in app.section_titles}:
            continue
        if _looks_like_preview(line.name):
            continue
        full, exact = name_match(line.name, recipient)
        tokens = _raw_tokens(line.name)
        # A row title starts with the name; a preview that merely mentions it
        # ("Elnur gəldi?") is caught by the ambiguity check below.
        if full and tokens and any(_word_matches(w, tokens[0]) for w in _norm(recipient).split()):
            candidates.append((line, exact))

    if not candidates:
        return Pick()
    # A row's preview sits right under its title; when it starts with the same
    # name ("Elnur Hüseynov is al…") it is not a second person.
    lo, hi = 22 * snap.scale, 52 * snap.scale
    candidates = [(ln, ex) for ln, ex in candidates
                  if not any(other is not ln and lo <= ln.top - other.top <= hi
                             and abs(ln.left - other.left) < 40 * snap.scale
                             for other, _ in candidates)]
    exact = [c for c, is_exact in candidates if is_exact]
    if exact:
        return Pick(exact[0])
    names: list[str] = []
    for line, _ in candidates:
        if not any(_same_person(line.name, n) for n in names):
            names.append(line.name)
    if len(names) > 1:
        return Pick(ambiguous=tuple(names[:5]))
    return Pick(candidates[0][0])


def _same_person(a: str, b: str) -> bool:
    """Equal names, or one is the other cut short ("Elnur Hüs…" / "Elnur Hüseynov")."""
    x = _norm(re.sub(r"(\.\.\.|…)", "", a))
    y = _norm(re.sub(r"(\.\.\.|…)", "", b))
    return bool(x and y) and (x == y or x.startswith(y) or y.startswith(x))


# ── Steps ────────────────────────────────────────────────────────────────────

STEP_OPEN = "Tətbiq açılır"
STEP_FIND = "Şəxs axtarılır"
STEP_VERIFY = "Söhbət təsdiqlənir"
STEP_TYPE = "Mesaj yazılır"
STEP_SEND = "Göndərilir"


def _ensure_focused(app: ChatApp, ctx: ToolContext) -> tuple[bool, str, int]:
    """Bring the app to the foreground, launching it first if needed."""
    spec = C.resolve_app(app.key)
    result = C.open_application(app.key, focus=True)
    if not result.ok:
        return False, result.message, 0
    win = C.app_window(spec)
    if win is None:
        return False, f"{app.display} pəncərəsi tapılmadı.", 0
    if not C.desktop.focus_window(win.hwnd):
        return False, f"{app.display} önə gətirilə bilmədi.", win.hwnd
    ctx.sleep(0.4)
    return True, "", win.hwnd


def _window_region(hwnd: int) -> tuple[int, int, int, int] | None:
    if not C.desktop.window_exists(hwnd):
        return None
    left, top, right, bottom = C.desktop._window_rect(hwnd)
    return (left, top, right - left, bottom - top)


def open_chat(app_key: str, recipient: str, ctx: ToolContext) -> ToolResult:
    """Open a conversation and prove, from its header, that it is the right one."""
    app = APPS.get(app_key)
    if app is None:
        return ToolResult.failure(f"Bilinməyən tətbiq: {app_key}")
    spoken = " ".join((recipient or "").split())
    if not spoken:
        return ToolResult.failure("Kimin ilə söhbət açılacağı bildirilmədi.")
    # Learned from an earlier verified chat: "Elnur" → "Elnur Hüseynov". The
    # full name is unambiguous, so the "which Elnur?" question is not repeated.
    recipient = learned_contact(spoken) or spoken

    ctx.step(STEP_OPEN, app.display)
    ok, error, hwnd = _ensure_focused(app, ctx)
    ctx.done(STEP_OPEN, ok=ok)
    if not ok:
        return ToolResult.failure(error)
    ctx.check_cancelled()

    ctx.step(STEP_FIND, recipient)
    if app.click_result:
        # Close an open search and the current conversation, so its messages
        # (which may mention the same name) are not on screen as false hits.
        C.press_key("esc")
        ctx.sleep(0.15)
        C.press_key("esc")
        ctx.sleep(0.25)
    C.hotkey(*app.search_hotkey)
    ctx.sleep(0.6)
    C.hotkey("ctrl", "a")
    C.type_text(recipient)
    ctx.sleep(app.settle + 0.3)
    ctx.check_cancelled()

    if app.click_result:
        snap = _snapshot(hwnd)
        pick = pick_search_result(app, snap, recipient) if snap else Pick()
        if pick.ambiguous:
            C.press_key("esc")
            ctx.done(STEP_FIND, ok=False)
            return ToolResult.failure(
                f"'{recipient}' adına uyğun bir neçə söhbət var: {', '.join(pick.ambiguous)}.",
                "Hansı olduğunu soruş və tam adla yenidən çağır.",
                options=list(pick.ambiguous),
            )
        if pick.line is None:
            # WhatsApp search is a plain substring match, so "odisi" finds
            # nothing for the chat "ODC". Look at the chat list itself and match
            # by sound; if that fails, hand the model the visible names.
            C.hotkey("ctrl", "a")
            C.press_key("backspace")
            C.press_key("esc")
            ctx.sleep(0.8)
            snap = _snapshot(hwnd)
            titles = visible_chat_titles(app, snap) if snap else []
            hits = [t for t in titles if name_match(t.name, recipient)[0]]
            names = list(dict.fromkeys(t.name for t in hits))
            if len(names) > 1:
                ctx.done(STEP_FIND, ok=False)
                return ToolResult.failure(
                    f"'{recipient}' adına uyğun bir neçə söhbət var: {', '.join(names[:5])}.",
                    "Hansı olduğunu soruş və tam adla yenidən çağır.", options=names[:5])
            if not hits:
                ctx.done(STEP_FIND, ok=False)
                visible = list(dict.fromkeys(t.name for t in titles))[:12]
                return ToolResult.failure(
                    f"'{recipient}' adlı söhbət tapılmadı.",
                    ("Görünən söhbətlər: " + "; ".join(visible) +
                     ". Uyğun olanı seçib həmin adla yenidən çağır, əmin deyilsənsə soruş.")
                    if visible else "Söhbət siyahısını oxuya bilmədim.",
                    options=visible)
            pick = Pick(hits[0])
        C.click(*pick.line.words[0].center)
    else:
        C.press_key("enter")
    ctx.sleep(app.settle)
    ctx.done(STEP_FIND)

    ctx.step(STEP_VERIFY)
    seen = ""
    for _ in range(4):
        snap = _snapshot(hwnd)
        seen = header_text(app, snap) if snap else ""
        if name_match(seen, recipient)[0]:
            ctx.done(STEP_VERIFY)
            title = " ".join(seen.split())
            if app.click_result and title:
                remember_contact(spoken, title)
            return ToolResult.success(f"{app.display}-də {title or recipient} ilə söhbət açıldı.",
                                      hwnd=hwnd)
        if not ctx.sleep(0.6):
            break
    ctx.done(STEP_VERIFY, ok=False)
    # A cancel ends the loop above early; it is not evidence that the learned
    # contact is wrong, so stop here instead of forgetting it and retrying.
    ctx.check_cancelled()
    if recipient != spoken:
        # The learned name stopped working (renamed contact, OCR slip when it
        # was learned): forget it and retry with what the user actually said.
        forget_contact(spoken)
        return open_chat(app_key, spoken, ctx)
    shown = _norm(seen)[:60]
    return ToolResult.failure(
        f"'{recipient}' adlı söhbəti aça bilmədim.",
        f"Açılan söhbətin başlığı: '{shown}'." if shown else "Uyğun nəticə tapılmadı.",
    )


def _type_multiline(message: str) -> None:
    """Shift+Enter between lines: a bare Enter would send the first line alone."""
    for i, line in enumerate(message.split("\n")):
        if i:
            C.hotkey("shift", "enter")
        C.type_text(line.replace("\r", ""))


def _composer_zone_text(snap: Snapshot, placeholder_top: int | None) -> str:
    """Text in the composer area — from the placeholder row (or the bottom 15 %)
    down, right of the sidebar."""
    top = placeholder_top if placeholder_top is not None else int(snap.height * 0.85)
    words = [w for w in snap.words
             if snap.rel_y(w) >= top - 6 * snap.scale and snap.rel_x(w) > snap.width * 0.22]
    return " ".join(w.text for w in words)


def _transcript_text(app: ChatApp, snap: Snapshot, composer_top: int) -> str:
    top = app.header_px * snap.scale
    words = [w for w in snap.words
             if top < snap.rel_y(w) < composer_top - 4 * snap.scale
             and snap.rel_x(w) > snap.width * 0.22]
    return " ".join(w.text for w in words)


def send_message(app_key: str, recipient: str, message: str,
                 ctx: ToolContext) -> ToolResult:
    """Open the conversation, type, send, and confirm from the screen."""
    app = APPS.get(app_key)
    if app is None:
        return ToolResult.failure(f"Bilinməyən tətbiq: {app_key}")
    message = (message or "").strip()
    if not message:
        return ToolResult.failure("Göndəriləcək mesaj boşdur.")

    opened = open_chat(app_key, recipient, ctx)
    if not opened.ok:
        return opened
    hwnd = int(opened.data.get("hwnd") or 0)
    ctx.check_cancelled()

    ctx.step(STEP_TYPE, message[:60])
    snap = _snapshot(hwnd)
    if snap is None:
        ctx.done(STEP_TYPE, ok=False)
        return ToolResult.failure("Pəncərəni oxuya bilmədim.", "Mesaj GÖNDƏRİLMƏDİ.")
    placeholder = find_composer_placeholder(app, snap)
    left, top = snap.origin
    if placeholder is not None:
        C.click(placeholder.words[0].left + 4, placeholder.top + (placeholder.bottom - placeholder.top) // 2)
        composer_top = placeholder.top - top
    else:
        # A leftover draft hides the placeholder. Click where the composer is
        # and select it, so the typed message replaces the draft.
        C.click(left + int(snap.width * 0.6), top + snap.height - int(50 * snap.scale))
        ctx.sleep(0.1)
        C.hotkey("ctrl", "a")
        composer_top = None
    ctx.sleep(0.15)
    _type_multiline(message)
    ctx.sleep(0.5)

    # Probe the end of the message: a growing composer pushes the first line
    # up out of the zone, but the last line stays at the bottom.
    probe = _norm(message)[-24:]
    snap = _snapshot(hwnd)
    zone_top = (composer_top if composer_top is not None
                else int(snap.height * 0.8) if snap else 0)
    typed = _composer_zone_text(snap, zone_top) if snap else ""
    if not fuzzy_contains(typed, probe):
        ctx.done(STEP_TYPE, ok=False)
        return ToolResult.failure(
            "Mesajı yazı sahəsində görə bilmədim.",
            "Mesaj GÖNDƏRİLMƏDİ. Yazı sahəsi aktiv olmaya bilər.",
        )
    ctx.done(STEP_TYPE)
    ctx.check_cancelled()

    ctx.step(STEP_SEND)
    C.press_key("enter")
    ctx.sleep(0.9)

    composer_empty = in_transcript = placeholder_back = False
    for _ in range(5):
        snap = _snapshot(hwnd)
        if snap is None:
            break
        back = find_composer_placeholder(app, snap)
        placeholder_back = back is not None
        if placeholder_back:
            composer_empty = True
            in_transcript = fuzzy_contains(_transcript_text(app, snap, back.top - snap.origin[1]), probe)
        elif len(snap.words) >= 5:
            # Placeholder unreadable (other UI language): fall back to "the
            # composer no longer holds the text". Needs a screen OCR actually
            # read — an empty read is not an empty composer.
            composer_empty = not fuzzy_contains(_composer_zone_text(snap, int(snap.height * 0.88)), probe)
            in_transcript = composer_empty and fuzzy_contains(
                _transcript_text(app, snap, int(snap.height * 0.88)), probe)
        if composer_empty and in_transcript:
            break
        if not ctx.sleep(0.7):
            break

    if composer_empty and not in_transcript and not placeholder_back:
        ctx.done(STEP_SEND, ok=False)
        return ToolResult.failure(
            "Mesajın göndərildiyini ekrandan təsdiqləyə bilmədim.",
            "Göndərilmiş ola bilər — istifadəçidən tətbiqə baxmağı xahiş et, təkrar göndərmə.",
        )
    if not composer_empty:
        ctx.done(STEP_SEND, ok=False)
        return ToolResult.failure(
            "Mesaj yazı sahəsində qaldı — göndərilmədi.",
            "Tətbiqə baxın; Enter işləməmiş ola bilər.",
        )
    ctx.done(STEP_SEND)
    if in_transcript:
        return ToolResult.success(
            f"{recipient} adlı şəxsə mesajı göndərdim və söhbətdə gördüm.", message[:80])
    return ToolResult.success(
        f"{recipient} adlı şəxsə mesajı göndərdim (yazı sahəsi boşaldı).",
        "Mesajı söhbətdə OCR ilə oxuya bilmədim, amma Enter-dən sonra yazı sahəsi boşaldı.",
    )


def read_messages(app_key: str, limit: int, ctx: ToolContext,
                  recipient: str = "") -> ToolResult:
    """Read what is visible in the current (or named) conversation.

    UIA is tried first because it returns clean text; OCR is the fallback for
    Discord, whose accessibility tree is empty.
    """
    app = APPS.get(app_key)
    if app is None:
        return ToolResult.failure(f"Bilinməyən tətbiq: {app_key}")

    if recipient:
        opened = open_chat(app_key, recipient, ctx)
        if not opened.ok:
            return opened
        hwnd = int(opened.data.get("hwnd") or 0)
    else:
        ok, error, hwnd = _ensure_focused(app, ctx)
        if not ok:
            return ToolResult.failure(error)

    step = "Mesajlar oxunur"
    ctx.step(step)
    ctx.sleep(0.6)

    lines: list[str] = []
    if C.uia.available():
        with C.uia.com_thread() as ready:
            if ready:
                root = C.uia.window_from_hwnd(hwnd)
                lines = [t for t in C.uia.collect_texts(root, limit=1200)
                         if len(t) > 1]

    if len(lines) < 3:
        text = C.screen.read_text(_window_region(hwnd))
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]

    # Drop chrome: single characters, timestamps, and UI labels.
    noise = {"minimize", "maximize", "restore", "close", "search", "chats",
             "status", "settings", "new chat", "profile"}
    cleaned = [
        ln for ln in lines
        if len(ln) > 2 and ln.casefold() not in noise and not ln.isdigit()
    ]
    if not cleaned:
        ctx.done(step, ok=False)
        return ToolResult.failure("Ekranda oxunacaq mesaj tapılmadı.")

    tail = cleaned[-max(1, min(int(limit or 10), 40)):]
    ctx.done(step)
    return ToolResult.success(
        f"{app.display} — ekranda görünən son mesajlar:\n" + "\n".join(f"• {t}" for t in tail),
        f"{len(tail)} sətir",
    )
