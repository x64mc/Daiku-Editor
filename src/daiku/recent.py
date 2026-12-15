"""The worlds opened most recently, for the main menu (MCEdit's recent
worlds list). Kept in %APPDATA%\\DaikuEditor\\recent_worlds.json; the
DAIKU_SETTINGS_DIR environment variable points elsewhere (tests)."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

MAX_RECENT_WORLDS = 5


SETTINGS_FOLDER = "DaikuEditor"
OLD_SETTINGS_FOLDER = "MCEditNext"  # the name before Daiku Editor
_migrated = False


def settings_override() -> str:
    """DAIKU_SETTINGS_DIR (tests, portable use); MCEDIT_SETTINGS_DIR is its
    name from before Daiku Editor."""
    return os.environ.get("DAIKU_SETTINGS_DIR") or os.environ.get("MCEDIT_SETTINGS_DIR") or ""


def settings_directory() -> Path:
    configured = settings_override()
    if configured:
        return Path(configured)
    base = Path(os.environ.get("APPDATA") or str(Path.home()))
    folder = base / SETTINGS_FOLDER
    _migrate_old_settings(base / OLD_SETTINGS_FOLDER, folder)
    return folder


def _migrate_old_settings(old: Path, new: Path) -> None:
    """Once: the settings, recent worlds, thumbnails and recovery copies of
    MCEdit Next (the old name) are copied to the new folder. Copied, not
    moved, so an old build still finds its own."""
    global _migrated
    if _migrated:
        return
    _migrated = True
    if new.exists() or not old.is_dir():
        return
    import shutil
    try:
        shutil.copytree(old, new)
    except OSError:
        pass  # what was copied stays; the rest starts fresh


def _recent_file() -> Path:
    return settings_directory() / "recent_worlds.json"


def load_recent_worlds() -> list:
    """[{"path", "name", "opened"}] in their fixed slots (1 to 5); unreadable
    entries are skipped."""
    try:
        entries = json.loads(_recent_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    worlds = []
    for entry in entries if isinstance(entries, list) else ():
        if isinstance(entry, dict) and isinstance(entry.get("path"), str):
            worlds.append({"path": entry["path"], "name": str(entry.get("name") or Path(entry["path"]).name),
                           "opened": float(entry.get("opened") or 0)})
    return worlds[:MAX_RECENT_WORLDS]


def last_opened(worlds: list):
    """The entry opened most recently (Quick Load), or None."""
    return max(worlds, key=lambda entry: entry["opened"], default=None)


def remember_world(worlds: list, path, name: str) -> None:
    """Note that a world was opened, and save the list. The slots never move:
    a world already listed keeps its place, a new one takes the next free
    slot, or, with all 5 used, the slot opened longest ago."""
    path = str(Path(path).resolve())
    entry = {"path": path, "name": name, "opened": time.time()}
    same = [i for i, old in enumerate(worlds) if os.path.normcase(old["path"]) == os.path.normcase(path)]
    if same:
        worlds[same[0]] = entry
        for i in reversed(same[1:]):
            del worlds[i]
    elif len(worlds) < MAX_RECENT_WORLDS:
        worlds.append(entry)
    else:
        oldest = min(range(len(worlds)), key=lambda i: worlds[i]["opened"])
        worlds[oldest] = entry
    del worlds[MAX_RECENT_WORLDS:]
    _save_recent(worlds)


def forget_world(worlds: list, entry) -> None:
    """Take a world off the list (the × on its row) and save the list. The
    world itself is not touched; the slots below it move up one."""
    if entry in worlds:
        worlds.remove(entry)
        _save_recent(worlds)


def _save_recent(worlds: list) -> None:
    try:
        target = _recent_file()
        target.parent.mkdir(parents=True, exist_ok=True)
        staged = target.with_suffix(".tmp")
        staged.write_text(json.dumps(worlds, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(staged, target)
    except OSError:
        pass  # the list is a convenience; never stop a world from opening
