"""Files that help to report a problem: screenshots (F2) and a log of the
error messages shown. In the packaged app they are written next to
DaikuEditor.exe, beside daiku-editor-error.log, so one folder holds all a
report needs; when run from source (or when that folder is read-only),
in the settings folder (%APPDATA%\\DaikuEditor, or DAIKU_SETTINGS_DIR)."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from daiku.recent import settings_directory, settings_override

import re

_HOME = str(Path.home()).rstrip("\\/")
_HOME_NAME = Path(_HOME).name.lower()
# C:\Users\<name> (either slash, any case) -> %USERPROFILE%
_HOME_PATTERN = re.compile(r"[\\/]".join(re.escape(part) for part in re.split(r"[\\/]", _HOME)),
                           re.IGNORECASE)


def mask_home(text: str) -> str:
    """Text shown on screen with the Windows user folder written as
    %USERPROFILE%, so screenshots (F2) do not show the user's name."""
    if not _HOME_NAME or _HOME_NAME not in text.lower():
        return text
    return _HOME_PATTERN.sub("%USERPROFILE%", text)


MESSAGE_LOG = "daiku-editor-messages.log"
MESSAGE_LOG_LIMIT = 256 * 1024  # bytes; the older half is dropped past this


def _writable(folder: Path) -> bool:
    try:
        folder.mkdir(parents=True, exist_ok=True)
        probe = folder / ".daiku-write-test"
        probe.write_bytes(b"")
        probe.unlink()
        return True
    except OSError:
        return False


def report_directory() -> Path:
    """The folder for screenshots and the message log."""
    if getattr(sys, "frozen", False) and not settings_override():
        beside_exe = Path(sys.executable).parent
        if _writable(beside_exe):
            return beside_exe
    return settings_directory()


def default_screenshot_directory() -> Path:
    return report_directory() / "screenshots"


def screenshot_directory(chosen: str = "") -> Path:
    """The folder chosen in Options, or the default one."""
    return Path(chosen) if chosen else default_screenshot_directory()


def screenshot_path(chosen: str = "") -> Path:
    """A new file name in the screenshots folder: daiku-YYYYMMDD-HHMMSS-mmm.png
    (milliseconds, so shots in the same second still sort in order)."""
    folder = screenshot_directory(chosen)
    folder.mkdir(parents=True, exist_ok=True)
    now = time.time()
    stem = "daiku-" + time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + f"-{int(now * 1000) % 1000:03d}"
    path, n = folder / f"{stem}.png", 2
    while path.exists():
        path, n = folder / f"{stem}-{n}.png", n + 1
    return path


def log_message(title: str, message: str) -> None:
    """Append an error message shown to the user to the message log."""
    try:
        log = report_directory() / MESSAGE_LOG
        if log.is_file() and log.stat().st_size > MESSAGE_LOG_LIMIT:
            text = log.read_text(encoding="utf-8", errors="replace")
            log.write_text(text[len(text) // 2:], encoding="utf-8")
        with open(log, "a", encoding="utf-8") as out:
            out.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {title}\n{message.strip()}\n\n")
    except OSError:
        pass  # the log is a help for reports; never stop the editor for it
