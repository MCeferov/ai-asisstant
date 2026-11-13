"""Long-term memory (memory/memory.json): facts, lessons, learned contacts.

Durability matters more than speed here — this file is what MIRA has learned
about the user. Writes are atomic (temp file + os.replace) and serialised by a
lock, and the previous good version is kept as memory.json.bak. A load that
hits an unreadable file falls back to that backup instead of returning {} —
which the next save would then have written over everything (measured: one
interrupted write followed by one remembered contact wiped the name and all
lessons).
"""

import json
import logging
import os
import re
import threading
import unicodedata
from pathlib import Path

BASE_DIR    = Path(__file__).resolve().parent.parent
MEMORY_FILE = BASE_DIR / "memory" / "memory.json"

log = logging.getLogger("mira.memory")
_lock = threading.RLock()


def _backup_path() -> Path:
    return MEMORY_FILE.with_suffix(".json.bak")


def _read(path: Path) -> dict | None:
    """Parsed JSON object, or None if missing/unreadable."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        log.warning("memory file %s unreadable: %s", path.name, exc)
        return None


def load_memory() -> dict:
    with _lock:
        data = _read(MEMORY_FILE)
        if data is not None:
            return data
        backup = _read(_backup_path())
        if backup is not None and MEMORY_FILE.exists():
            log.warning("memory.json is damaged — using the last good copy")
        return backup or {}


def update_memory(data: dict):
    with _lock:
        mem = load_memory()
        _deep_merge(mem, data)
        _write_memory(mem)


def _write_memory(mem: dict):
    with _lock:
        MEMORY_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = MEMORY_FILE.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(mem, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        if _read(MEMORY_FILE) is not None:
            os.replace(MEMORY_FILE, _backup_path())      # keep the last good version
        os.replace(tmp, MEMORY_FILE)


def _deep_merge(base: dict, update: dict):
    for k, v in update.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_merge(base[k], v)
        else:
            base[k] = v


def _normalize_text(text: str) -> str:
    text = (text or "").strip().casefold()
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.replace("ı", "i")
    return " ".join(text.split())


def _entry_value_text(value) -> str:
    if isinstance(value, dict):
        base = value.get("value")
        if base is not None:
            return str(base)
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _tokenize_text(text: str) -> list[str]:
    normalized = _normalize_text(text)
    return [token for token in re.split(r"[^a-z0-9]+", normalized) if token]


def _entry_matches(needle: str, category: str, item_key: str, item_value) -> bool:
    haystacks = [
        _normalize_text(category),
        _normalize_text(item_key),
        _normalize_text(_entry_value_text(item_value)),
    ]
    if any(needle in hay for hay in haystacks):
        return True

    tokens = [tok for tok in _tokenize_text(needle) if len(tok) >= 3]
    if not tokens:
        return False

    entry_tokens: list[str] = []
    for hay in haystacks:
        entry_tokens.extend(_tokenize_text(hay))

    matched = 0
    for token in tokens:
        if any(token in entry_token or entry_token in token for entry_token in entry_tokens):
            matched += 1

    if len(tokens) == 1:
        return matched == 1
    return matched >= min(2, len(tokens))


def delete_memory(category: str = "", key: str = "", match_text: str = "") -> str:
    mem = load_memory()
    if not mem:
        return "Hafizada silinecek bir kayit yok."

    category = (category or "").strip()
    key = (key or "").strip()
    match_text = (match_text or "").strip()

    if category and key:
        bucket = mem.get(category)
        if isinstance(bucket, dict) and key in bucket:
            del bucket[key]
            if not bucket:
                mem.pop(category, None)
            _write_memory(mem)
            return f"{category}/{key} hafizadan kaldirildi."
        return "Bu hafiza kaydini bulamadim."

    needle = _normalize_text(match_text or key)
    if not needle:
        return "Silmek icin category/key veya match_text gerekli."

    for cat, bucket in list(mem.items()):
        if not isinstance(bucket, dict):
            if _entry_matches(needle, cat, cat, bucket):
                del mem[cat]
                _write_memory(mem)
                return f"{cat} hafizadan kaldirildi."
            continue

        for item_key, item_value in list(bucket.items()):
            if _entry_matches(needle, cat, item_key, item_value):
                del bucket[item_key]
                if not bucket:
                    mem.pop(cat, None)
                _write_memory(mem)
                return f"{cat}/{item_key} hafizadan kaldirildi."

    return "Eslestigim bir hafiza kaydi bulamadim."


# Learned behaviour lives in ordinary memory categories, so it is stored,
# shown and deleted exactly like any other memory — no second system.
LESSONS = "lessons"            # rules the model wrote after a correction or failure
CONTACTS = "contacts"          # spoken name → full chat name, learned from verified chats
_MAX_LESSONS_IN_PROMPT = 40


def _contact_key(spoken: str) -> str:
    return " ".join(_normalize_text(spoken).split())


def learned_contact(spoken: str) -> str:
    """Full chat name this spoken name resolved to last time, or ""."""
    entry = load_memory().get(CONTACTS, {}).get(_contact_key(spoken))
    if isinstance(entry, dict):
        return str(entry.get("value", "")).strip()
    return str(entry or "").strip()


def remember_contact(spoken: str, full_name: str) -> None:
    key, full = _contact_key(spoken), " ".join(str(full_name or "").split())
    if key and full and key != _contact_key(full) and learned_contact(spoken) != full:
        update_memory({CONTACTS: {key: {"value": full}}})


def forget_contact(spoken: str) -> None:
    mem = load_memory()
    if mem.get(CONTACTS, {}).pop(_contact_key(spoken), None) is not None:
        _write_memory(mem)


def format_memory_for_prompt(memory: dict) -> str:
    if not memory:
        return ""
    lessons = memory.get(LESSONS) or {}
    lines = ["[İSTİFADƏÇİ HAQQINDA BİLGİLƏR]"]
    for category, items in memory.items():
        if category == LESSONS:
            continue
        if isinstance(items, dict):
            for key, val in items.items():
                if category == "whatsapp_contacts" and isinstance(val, dict):
                    display_name = val.get("display_name", key)
                    value = val.get("value", "")
                    aliases = val.get("aliases", [])
                    alias_str = ""
                    if isinstance(aliases, list) and aliases:
                        alias_str = f" aliases={', '.join(str(a) for a in aliases)}"
                    lines.append(f"  {category}/{display_name}: {value}{alias_str}")
                else:
                    value = val.get("value", val) if isinstance(val, dict) else val
                    lines.append(f"  {category}/{key}: {value}")
        else:
            lines.append(f"  {category}: {items}")
    if isinstance(lessons, dict) and lessons:
        lines.append("")
        lines.append("[ÖYRƏNDİKLƏRİN — əvvəlki səhvlərdən və düzəlişlərdən; bunlara ƏMƏL ET]")
        for key, val in list(lessons.items())[-_MAX_LESSONS_IN_PROMPT:]:
            value = val.get("value", val) if isinstance(val, dict) else val
            lines.append(f"  - {value}")
    return "\n".join(lines)
