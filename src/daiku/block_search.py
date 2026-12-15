"""The block picker's search: names in the UI language with kana and width
folded (おーく finds オーク, ｵｰｸ too), Japanese names by their reading
(かこうがん finds 花崗岩), and pre-1.13 block IDs (35:14, 35, wool) for
people who know the old numbers.

Readings come from data/lang/ja_readings.json: kanji words and how they
are read (packaging/make_ja_readings.py builds it); the names themselves
are the game's own, read from the player's Minecraft files.
"""
from __future__ import annotations

import json
import re
import threading
import unicodedata
from functools import lru_cache
from pathlib import Path

_READINGS_FILE = Path(__file__).with_name("data") / "lang" / "ja_readings.json"


def fold(text: str) -> str:
    """Text as compared by the search: full/half width and case folded,
    katakana as hiragana (ー stays)."""
    text = unicodedata.normalize("NFKC", text).casefold()
    return "".join(chr(ord(ch) - 0x60) if "ァ" <= ch <= "ヶ" else ch for ch in text)


@lru_cache(maxsize=1)
def _readings():
    try:
        words = json.loads(_READINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        words = {}
    return words, max((len(w) for w in words), default=0)


@lru_cache(maxsize=8192)
def reading(name: str) -> str:
    """The name in hiragana where its kanji words are known (folded)."""
    words, longest = _readings()
    if not words:
        return fold(name)
    out, i = [], 0
    while i < len(name):
        for size in range(min(longest, len(name) - i), 0, -1):
            word = name[i:i + size]
            if word in words:
                out.append(words[word])
                i += size
                break
        else:
            out.append(name[i])
            i += 1
    return fold("".join(out))


def name_matches(query: str, name: str) -> bool:
    """query: already folded."""
    return query in fold(name) or query in reading(name)


# ---- pre-1.13 IDs ----

_legacy = {"state": "idle", "table": {}, "names": {}}
_legacy_lock = threading.Lock()
_ID = re.compile(r"^(\d{1,4})(?::(\d{1,2}))?$")
_OLD_NAME = re.compile(r"^(?:minecraft:)?([a-z0-9_]+)(?::(\d{1,2}))?$")


def start_legacy_load():
    """Read the old-ID table from the client jar on a worker thread (about
    a second, once)."""
    with _legacy_lock:
        if _legacy["state"] != "idle":
            return
        _legacy["state"] = "loading"

    def load():
        try:
            from daiku.formats.legacy_ids import flattening_table, legacy_block_names
            table, names = flattening_table(), legacy_block_names()
        except Exception:  # an unreadable jar: no ID search
            table, names = {}, {}
        with _legacy_lock:
            _legacy.update(table=table, names=names, state="ready" if table else "missing")
    threading.Thread(target=load, name="legacy-ids", daemon=True).start()


def legacy_state() -> str:
    """idle, loading, ready or missing (no client jar to read it from)."""
    return _legacy["state"]


def looks_like_id(query: str) -> bool:
    return bool(_ID.match(query.strip()))


def legacy_matches(query: str):
    """[(block name, "35:14")] for an old numeric ID ("35:14", "35") or an
    old block name ("wool", "wool:14"); [] when nothing old matches."""
    query = query.strip().casefold()
    table, names = _legacy["table"], _legacy["names"]
    if not table:
        return []
    found = _ID.match(query)
    if found:
        block_id, data = int(found.group(1)), found.group(2)
    else:
        found = _OLD_NAME.match(query)
        if not found or ("minecraft:" + found.group(1)) not in names:
            return []
        block_id, data = names["minecraft:" + found.group(1)], found.group(2)
    datas = [int(data)] if data is not None else range(16)
    out, seen = [], set()
    for value in datas:
        state = table.get(block_id << 4 | value)
        if state is None or state.name in seen:
            continue
        seen.add(state.name)
        out.append((state.name, value))
    # "35:0" beside "35:1"..., but plain "1" for a block with one variant.
    full = data is not None or len(out) > 1
    return [(name, f"{block_id}:{value}" if full else str(block_id)) for name, value in out]
