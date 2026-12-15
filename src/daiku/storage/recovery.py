"""Crash recovery: unsaved edits are copied, every so often, to
%APPDATA%\\DaikuEditor\\recovery\\<world id>\\ (never into the world itself).

After a normal save or an explicit "Don't Save" the copy is removed. When a
world is opened and a copy is still there, the editor did not close normally,
and it offers to bring the edits back (they are then unsaved edits again,
written by Ctrl+S as usual).

Only the files with unsaved changes are copied: changed region and entity
region files (as whole .mca files), level.dat and changed playerdata.
"""
from __future__ import annotations

import copy
import gzip
import hashlib
import io
import json
import os
import shutil
import threading
import time
from pathlib import Path

from daiku.recent import settings_directory

MANIFEST = "manifest.json"
REGION_KINDS = {  # folder inside the world -> (dimension, kind)
    "region": ("Overworld", "region"), "entities": ("Overworld", "entities"),
    "DIM-1/region": ("Nether", "region"), "DIM-1/entities": ("Nether", "entities"),
    "DIM1/region": ("End", "region"), "DIM1/entities": ("End", "entities"),
}
_FOLDERS = {value: key for key, value in REGION_KINDS.items()}


def folder_for(world_path) -> Path:
    key = hashlib.sha1(str(Path(world_path).resolve()).lower().encode("utf-8")).hexdigest()[:16]
    return settings_directory() / "recovery" / key


def _region_copy(region):
    """A detached copy that can be written out while editing goes on."""
    clone = copy.copy(region)
    clone.records = dict(region.records)
    clone.changed = set(region.changed)
    return clone


def collect(world) -> list:
    """What to write, taken quickly on the main thread: [(relative path,
    producer)] where producer() returns the file's bytes (run off-thread)."""
    items = []
    with world._regions_lock:
        for kind, regions in (("region", world._regions), ("entities", world._entity_regions)):
            for (dimension, region_x, region_z), region in regions.items():
                if region.changed:
                    relative = f"{_FOLDERS[(dimension, kind)]}/r.{region_x}.{region_z}.mca"
                    items.append((relative, _region_copy(region).to_bytes))
        players = world.players
        if players.level_dirty:
            level = copy.deepcopy(world.level_data)
            items.append(("level.dat", lambda tag=level: _gzip_nbt(tag)))
        for player_uuid in sorted(players.dirty):
            tag = copy.deepcopy(players._files[player_uuid])
            items.append((f"playerdata/{player_uuid}.dat", lambda tag=tag: _gzip_nbt(tag)))
    return items


def changed_bytes(world) -> int:
    """About how large a recovery copy would be (the changed region files)."""
    total = 0
    with world._regions_lock:
        for regions in (world._regions, world._entity_regions):
            for region in regions.values():
                if region.changed:
                    total += sum(len(record.compressed_payload) for record in region.records.values())
    return total


def _gzip_nbt(tag) -> bytes:
    buffer = io.BytesIO()
    tag.write(buffer, byteorder="big")
    return gzip.compress(buffer.getvalue(), 6)


def write(world_path, world_name, items) -> None:
    """Replace the recovery copy with ``items`` (from collect)."""
    target = folder_for(world_path)
    staging = target.with_name(target.name + ".new")
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    files = []
    for relative, produce in items:
        path = staging / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(produce())
        files.append(relative)
    (staging / MANIFEST).write_text(json.dumps({
        "world": str(Path(world_path).resolve()), "name": world_name, "saved_at": time.time(),
        "files": files}, ensure_ascii=False, indent=1), encoding="utf-8")
    old = target.with_name(target.name + ".old")
    shutil.rmtree(old, ignore_errors=True)
    if target.exists():
        os.replace(target, old)
    os.replace(staging, target)
    shutil.rmtree(old, ignore_errors=True)


def clear(world_path) -> None:
    target = folder_for(world_path)
    for path in (target, target.with_name(target.name + ".new"), target.with_name(target.name + ".old")):
        shutil.rmtree(path, ignore_errors=True)


def find(world_path):
    """The manifest of a recovery copy for this world, or None."""
    target = folder_for(world_path)
    for candidate in (target, target.with_name(target.name + ".old")):
        try:
            manifest = json.loads((candidate / MANIFEST).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if manifest.get("files"):
            manifest["folder"] = str(candidate)
            return manifest
    return None


def newer_world_files(world_path, manifest) -> list:
    """World files changed after the recovery copy was made (by Minecraft,
    say): restoring would put older data over them."""
    newer = []
    for relative in manifest["files"]:
        path = Path(world_path) / relative
        try:
            if path.stat().st_mtime > manifest["saved_at"] + 2:
                newer.append(relative)
        except OSError:
            pass
    return newer


def restore(world, manifest) -> int:
    """Load the recovery copy into the open world as unsaved changes."""
    import nbtlib
    from daiku.world.region import AnvilRegion
    folder = Path(manifest["folder"])
    restored = 0
    with world._regions_lock:
        for relative in manifest["files"]:
            source = folder / relative
            if relative == "level.dat":
                with gzip.open(source, "rb") as stream:
                    world.level_data = nbtlib.File.parse(stream, byteorder="big")
                world.players.level_dirty = True
                from daiku.editing.world_ops import refresh_world_name
                refresh_world_name(world)
            elif relative.startswith("playerdata/"):
                with gzip.open(source, "rb") as stream:
                    tag = nbtlib.File.parse(stream, byteorder="big")
                player_uuid = Path(relative).stem
                world.players._files[player_uuid] = tag
                world.players.dirty.add(player_uuid)
            else:
                folder_name, file_name = relative.rsplit("/", 1)
                dimension, kind = REGION_KINDS[folder_name]
                region_x, region_z = (int(v) for v in file_name.split(".")[1:3])
                region = AnvilRegion(source, region_x, region_z)
                region.path = world.path / relative
                # Every slot is rewritten on save: chunks deleted while editing stay deleted.
                region.changed = set(range(1024))
                table = world._regions if kind == "region" else world._entity_regions
                table[(dimension, region_x, region_z)] = region
                for key in [k for k in world._chunk_cache if k[0] == dimension
                            and (k[1] >> 5, k[2] >> 5) == (region_x, region_z)]:
                    del world._chunk_cache[key]
            restored += 1
    return restored


class Autosaver:
    """Writes the recovery copy on a background thread, at most one at a time."""

    INTERVAL = 60.0  # seconds after an edit
    LIMIT_BYTES = 1_500_000_000  # changed region files larger than this are not copied

    def __init__(self):
        self.too_big = False
        self.thread = None
        self.last_mark = None
        self.last_time = 0.0
        self.error = None

    def busy(self):
        return self.thread is not None and self.thread.is_alive()

    def maybe_save(self, world, mark, now=None) -> bool:
        """Start a copy when ``mark`` (anything that changes with each edit)
        differs from the last copy and INTERVAL has passed."""
        now = time.monotonic() if now is None else now
        if mark == self.last_mark or now - self.last_time < self.INTERVAL or self.busy():
            return False
        if not world.has_unsaved_changes():
            return False
        self.last_mark, self.last_time = mark, now
        if changed_bytes(world) > self.LIMIT_BYTES:
            self.too_big = True  # a copy this size would stall the disk every minute
            clear(world.path)  # an older, partial copy would restore only some of the edits
            return False
        self.too_big = False
        items = collect(world)
        path, name = world.path, world.name

        def run():
            try:
                write(path, name, items)
                self.error = None
            except Exception as error:  # never disturb editing
                self.error = error
        self.thread = threading.Thread(target=run, name="recovery-copy", daemon=True)
        self.thread.start()
        return True

    def wait(self):
        if self.thread is not None:
            self.thread.join()

    def forget(self, world_path):
        """Saved or discarded: the copy is no longer needed."""
        self.wait()
        self.last_mark = None
        clear(world_path)
