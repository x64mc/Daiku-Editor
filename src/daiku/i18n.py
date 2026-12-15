"""UI languages. The editor's text is written in English; a language file
maps each English text to its translation, and every text drawn on screen
passes through tr() (see PygameEditor._text), so no call site needs to
change for a new language.

A language file is JSON: {"_name": "日本語", "English text": "訳", ...}.
Texts with changing parts use {} for each part, in order, as the English
f-string has them ("Selected {} blocks"); the translation may reorder them
with {0}, {1} ("{0} 個のブロックを選択"). Built-in files are in
daiku/data/lang; files in <settings>/lang (%APPDATA%\\DaikuEditor\\lang)
add languages or override built-in texts, so anyone can add a language
without rebuilding the editor."""

from __future__ import annotations

import json
import re
from importlib.resources import files
from pathlib import Path

from daiku.recent import settings_directory

ENGLISH = "en"
AUTO = "auto"

_current = ENGLISH
_exact: dict[str, str] = {}
_templates: list[tuple[str, re.Pattern, str]] = []  # (literal prefix, pattern, translation)
_cache: dict[str, str] = {}
_CACHE_LIMIT = 20000


def _builtin_files() -> dict[str, object]:
    out = {}
    try:
        folder = files("daiku").joinpath("data/lang")
        for entry in folder.iterdir():
            if entry.name.endswith(".json"):
                out[entry.name[:-5]] = entry
    except (FileNotFoundError, NotADirectoryError, OSError):
        pass
    return out


def _user_files() -> dict[str, Path]:
    folder = settings_directory() / "lang"
    try:
        return {p.stem: p for p in folder.glob("*.json")}
    except OSError:
        return {}


def _read(entry) -> dict:
    try:
        data = json.loads(entry.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def available() -> dict[str, str]:
    """{code: name shown in Options} of every language, English first."""
    names = {ENGLISH: "English"}
    for code, entry in {**_builtin_files(), **_user_files()}.items():
        if code != ENGLISH:
            names[code] = str(_read(entry).get("_name") or code)
    return names


def system_language() -> str:
    """The Windows display language, if a file for it exists; else English."""
    code = ENGLISH
    try:
        import ctypes
        lang_id = ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF
        code = {0x11: "ja", 0x04: "zh", 0x12: "ko", 0x07: "de", 0x0C: "fr", 0x0A: "es",
                0x10: "it", 0x16: "pt", 0x19: "ru"}.get(lang_id, ENGLISH)
    except (AttributeError, OSError):
        pass
    return code if code in available() else ENGLISH


def resolve(setting: str) -> str:
    """The language code an Options value ("auto" or a code) stands for."""
    if not setting or setting == AUTO:
        return system_language()
    return setting if setting in available() else ENGLISH


def current() -> str:
    return _current


def set_language(code: str) -> None:
    global _current
    _current = code if code in available() else ENGLISH
    _exact.clear()
    _templates.clear()
    _cache.clear()
    if _current == ENGLISH:
        return
    table = {}
    builtin = _builtin_files().get(_current)
    if builtin is not None:
        table.update(_read(builtin))
    user = _user_files().get(_current)
    if user is not None:
        table.update(_read(user))
    for english, translated in table.items():
        if english.startswith("_") or not isinstance(translated, str) or not translated:
            continue
        if "{}" in english:
            parts = english.split("{}")
            # A part may be empty ("Copied 5 blocks{}" with no entities).
            pattern = re.compile("^" + "(.*?)".join(re.escape(p) for p in parts) + "$", re.DOTALL)
            _templates.append((parts[0], pattern, translated))
        else:
            _exact[english] = translated
    # Longer fixed text first: "Saved {} files" before "Saved {}".
    _templates.sort(key=lambda t: -len(t[1].pattern))


class Raw(str):
    """Text drawn as it is, never translated: NBT keys, file and world names."""


def tr(text: str) -> str:
    """The text in the chosen language (unchanged if it has no translation)."""
    if _current == ENGLISH or not text or type(text) is Raw:
        return text
    hit = _cache.get(text)
    if hit is not None:
        return hit
    result = _exact.get(text)
    if result is None:
        result = text
        for prefix, pattern, translated in _templates:
            if prefix and not text.startswith(prefix):
                continue
            match = pattern.match(text)
            if match:
                parts = [tr(part) for part in match.groups()]  # e.g. a translated tool name inside
                try:
                    result = translated.format(*parts)
                except (IndexError, KeyError, ValueError):
                    result = text
                break
    if len(_cache) > _CACHE_LIMIT:
        _cache.clear()
    _cache[text] = result
    return result


def trf(template: str, *parts) -> str:
    """tr() of an English template with {} parts, then filled in: for text
    built in code (window titles, Windows dialogs) rather than drawn."""
    return tr(template.format(*parts))
