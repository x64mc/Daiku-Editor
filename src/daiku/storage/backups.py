"""Rotating backups for files changed by a world save.

Backup names deliberately keep the original suffix intact, for example
``level.dat_old1`` and ``r.0.0.mca_old1``.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path
from typing import Callable


BACKUP_GENERATIONS = 3


def backup_path(path: Path, generation: int) -> Path:
    if generation < 1:
        raise ValueError("generation must be at least 1")
    return path.with_name(f"{path.name}_old{generation}")


def _copy_to_temporary(source: Path) -> Path:
    """Copy a file beside itself so the final replace stays on one volume."""
    fd, name = tempfile.mkstemp(prefix=f".{source.name}.", suffix=".backup-tmp", dir=source.parent)
    os.close(fd)
    temporary = Path(name)
    try:
        shutil.copy2(source, temporary)
        # Flush file contents before publishing the temporary backup name.
        with temporary.open("rb+") as stream:
            os.fsync(stream.fileno())
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return temporary


def save_file_with_backups(path: Path, write_staged_file: Callable[[Path], None]) -> None:
    """Write one changed world file and rotate up to three prior versions.

    ``write_staged_file`` must fully write the supplied temporary path. The
    staged file is placed beside ``path`` and atomically replaces it after the
    current file has been copied into the newest backup slot.
    """
    path = Path(path)
    if path.exists() and not path.is_file():
        raise IsADirectoryError(path)

    fd, staged_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".save-tmp", dir=path.parent)
    os.close(fd)
    staged = Path(staged_name)
    backup_tmp: Path | None = None
    try:
        write_staged_file(staged)
        if not staged.is_file():
            raise OSError("save callback did not produce a file")
        with staged.open("rb+") as stream:
            os.fsync(stream.fileno())

        if path.is_file():
            # Preserve the current file before rotating history. If copying
            # fails, the live world file remains untouched.
            backup_tmp = _copy_to_temporary(path)

            oldest = backup_path(path, BACKUP_GENERATIONS)
            oldest.unlink(missing_ok=True)
            for generation in range(BACKUP_GENERATIONS - 1, 0, -1):
                previous = backup_path(path, generation)
                if previous.exists():
                    os.replace(previous, backup_path(path, generation + 1))
            os.replace(backup_tmp, backup_path(path, 1))
            backup_tmp = None

        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)
        if backup_tmp is not None:
            backup_tmp.unlink(missing_ok=True)
