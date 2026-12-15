"""Library thumbnails kept as small PNG images (a few kilobytes each), so a
folder shown once opens at once next time without reading its files.

Kept in %APPDATA%\\DaikuEditor\\thumbnails. An image belongs to one file's
path, size and modification time: when the file changes, a new one is made.
The folder is held under LIMIT_BYTES; the least recently shown images go
first.
"""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

from daiku.recent import settings_directory

LIMIT_BYTES = 20 * 1024 * 1024
_VERSION = 1
_NAME = re.compile(r"^([0-9a-f]{24})_(\d+)x(\d+)x(\d+)(_c)?\.png$")


def folder() -> Path:
    return settings_directory() / "thumbnails"


def _key(path: Path) -> str | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    text = f"{_VERSION}|{os.path.normcase(str(path.resolve()))}|{stat.st_size}|{stat.st_mtime_ns}"
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:24]


def lookup(path: Path):
    """(image path, (w, h, l), coarse) or None."""
    key = _key(Path(path))
    if key is None:
        return None
    try:
        for image in folder().glob(key + "_*.png"):
            match = _NAME.match(image.name)
            if match:
                try:
                    os.utime(image)  # recently shown: kept longer
                except OSError:
                    pass
                return image, tuple(int(match.group(i)) for i in (2, 3, 4)), bool(match.group(5))
    except OSError:
        pass
    return None


def store(path: Path, save_image, size, coarse: bool) -> None:
    """save_image(target path) writes the PNG; never raises (a cache only)."""
    key = _key(Path(path))
    if key is None or size is None:
        return
    try:
        target_folder = folder()
        target_folder.mkdir(parents=True, exist_ok=True)
        for old in target_folder.glob(key + "_*.png"):
            old.unlink(missing_ok=True)
        w, h, l = size
        target = target_folder / f"{key}_{w}x{h}x{l}{'_c' if coarse else ''}.png"
        staged = target.with_name(target.stem + ".tmp.png")
        save_image(staged)
        os.replace(staged, target)
        trim()
    except OSError:
        pass


def trim(limit: int = LIMIT_BYTES) -> None:
    """Delete the least recently shown images until the folder is under the limit."""
    try:
        images = [(p.stat().st_mtime, p.stat().st_size, p) for p in folder().glob("*.png")]
    except OSError:
        return
    total = sum(size for _t, size, _p in images)
    if total <= limit:
        return
    for _t, size, image in sorted(images, key=lambda item: item[0]):
        try:
            image.unlink()
            total -= size
        except OSError:
            continue
        if total <= limit * 0.8:
            break


def total_bytes() -> int:
    try:
        return sum(p.stat().st_size for p in folder().glob("*.png"))
    except OSError:
        return 0
