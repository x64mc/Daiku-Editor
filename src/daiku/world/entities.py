"""Entity positions (mobs, items, armor stands...) for MCEdit's red entity boxes.

Since 1.17 entities live in their own region files, <dimension>/entities/
r.X.Z.mca, one record per chunk with an "Entities" list. Only positions are
needed to draw the boxes, so the decompressed NBT is scanned for the "Pos"
lists (three doubles) instead of being parsed: every entity, riders
included, has exactly one, and nothing else in entity data uses that name.
Delete Entities rewrites the touched entity chunks through the world's
entity regions; they are written to disk on save, like block edits.
"""
from __future__ import annotations

import gzip
import io
import threading
import time
import zlib
from pathlib import Path

import numpy as np

from daiku.world.region import CHUNKS_PER_REGION, AnvilRegion, RegionFormatError

# TAG_List named "Pos" holding 3 TAG_Doubles.
_POS_TAG = b"\x09\x00\x03Pos\x06\x00\x00\x00\x03"


# What the display needs of each entity: where, which way, what, and a few
# looks (a baby, a sheep's colour, a pig's variant). One record per entity.
ENTITY_RECORD = np.dtype([("pos", "f8", 3), ("yaw", "f4"), ("pitch", "f4"), ("kind", "i2"),
                          ("baby", "?"), ("color", "i1"), ("sheared", "?"), ("variant", "i2")])
KINDS: list[str] = ["?"]  # entity ids by number ("minecraft:cow"); 0 = unknown
VARIANTS: list[str] = [""]  # variant / type strings by number ("minecraft:warm")
_KIND_INDEX = {"?": 0}
_VARIANT_INDEX = {"": 0}
_names_lock = threading.Lock()


def _number(table, index, name):
    found = index.get(name)
    if found is None:
        with _names_lock:
            found = index.get(name)
            if found is None:
                found = index[name] = len(table)
                table.append(name)
    return found


def kind_number(name: str) -> int:
    return _number(KINDS, _KIND_INDEX, name)


_FIXED = {1: 1, 2: 2, 3: 4, 4: 8, 5: 4, 6: 8}
_ARRAYS = {7: 1, 11: 4, 12: 8}
_INT = np.dtype(">i4")


def _skip(raw, i, tag):
    """Index after the payload of a tag of type ``tag`` starting at i."""
    size = _FIXED.get(tag)
    if size is not None:
        return i + size
    if tag == 8:
        return i + 2 + int.from_bytes(raw[i:i + 2], "big")
    if tag in _ARRAYS:
        return i + 4 + _ARRAYS[tag] * int.from_bytes(raw[i:i + 4], "big", signed=True)
    if tag == 9:
        item, count = raw[i], int.from_bytes(raw[i + 1:i + 5], "big", signed=True)
        i += 5
        size = _FIXED.get(item)
        if size is not None:
            return i + size * max(0, count)
        for _ in range(max(0, count)):
            i = _skip(raw, i, item)
        return i
    if tag == 10:
        while True:
            inner = raw[i]
            i += 1
            if inner == 0:
                return i
            i += 2 + int.from_bytes(raw[i:i + 2], "big")
            i = _skip(raw, i, inner)
    raise ValueError(f"bad NBT tag {tag}")


def _read_entity(raw, i, out):
    """Read one entity compound at i (its payload); riders are read as
    entities of their own. Returns the index after it."""
    pos = None
    yaw = pitch = 0.0
    kind, baby, color, sheared, variant = 0, False, 0, False, 0
    riders = []
    while True:
        tag = raw[i]
        i += 1
        if tag == 0:
            break
        length = int.from_bytes(raw[i:i + 2], "big")
        name = raw[i + 2:i + 2 + length]
        i += 2 + length
        if name == b"Pos" and tag == 9 and raw[i] == 6:
            pos = np.frombuffer(raw, ">f8", 3, i + 5)
            i = _skip(raw, i, tag)
        elif name == b"Rotation" and tag == 9 and raw[i] == 5:
            yaw, pitch = np.frombuffer(raw, ">f4", 2, i + 5)
            i = _skip(raw, i, tag)
        elif name == b"id" and tag == 8:
            end = i + 2 + int.from_bytes(raw[i:i + 2], "big")
            kind = kind_number(_current_id(raw[i + 2:end].decode("utf-8", "replace")))
            i = end
        elif name in (b"variant", b"Type") and tag == 8:
            end = i + 2 + int.from_bytes(raw[i:i + 2], "big")
            variant = _number(VARIANTS, _VARIANT_INDEX, raw[i + 2:end].decode("utf-8", "replace"))
            i = end
        elif name == b"Age" and tag == 3:
            baby = baby or int.from_bytes(raw[i:i + 4], "big", signed=True) < 0
            i += 4
        elif name == b"IsBaby" and tag == 1:
            baby = baby or raw[i] != 0
            i += 1
        elif name == b"Color" and tag == 1:
            color = raw[i] if raw[i] < 128 else raw[i] - 256
            i += 1
        elif name == b"Sheared" and tag == 1:
            sheared = raw[i] != 0
            i += 1
        elif name == b"Passengers" and tag == 9 and raw[i] == 10:
            count = int.from_bytes(raw[i + 1:i + 5], "big", signed=True)
            i += 5
            for _ in range(max(0, count)):
                i = _read_entity(raw, i, riders)
        else:
            i = _skip(raw, i, tag)
    if pos is not None and np.isfinite(pos).all():
        out.append((pos, yaw, pitch, kind, baby, color, sheared, variant))
    out.extend(riders)
    return i


_ID_CACHE: dict[str, str] = {}


def _current_id(name: str) -> str:
    """Entity ids of older worlds ("Zombie", "minecraft:zombie_pigman") as
    today's, for drawing them."""
    found = _ID_CACHE.get(name)
    if found is None:
        found = name
        plain = name[10:] if name.startswith("minecraft:") else name
        if ":" not in plain:
            from daiku.formats.legacy_entities import OLD_ENTITY_IDS, entity_id
            if plain in OLD_ENTITY_IDS or ":" not in name:
                found = entity_id(name)
        _ID_CACHE[name] = found
    return found


def positions_in_nbt(raw: bytes) -> np.ndarray:
    """ENTITY_RECORD of every entity in one chunk's NBT (riders included);
    ``records["pos"]`` are the positions. Before 1.17 the list is in the
    block chunk's "Level" compound."""
    found = []
    try:
        if raw[0] != 10:
            raise ValueError
        i = 3 + int.from_bytes(raw[1:3], "big")
        while True:  # the root compound: find its "Entities" list
            tag = raw[i]
            i += 1
            if tag == 0:
                break
            length = int.from_bytes(raw[i:i + 2], "big")
            name = raw[i + 2:i + 2 + length]
            i += 2 + length
            if name == b"Level" and tag == 10:
                continue  # look inside it
            if name == b"Entities" and tag == 9 and raw[i] == 10:
                count = int.from_bytes(raw[i + 1:i + 5], "big", signed=True)
                i += 5
                for _ in range(max(0, count)):
                    i = _read_entity(raw, i, found)
            else:
                i = _skip(raw, i, tag)
    except (IndexError, ValueError):
        return _positions_only(raw)  # damaged data: at least the boxes
    records = np.zeros(len(found), dtype=ENTITY_RECORD)
    for n, row in enumerate(found):
        records[n] = row
    return records


def _positions_only(raw: bytes) -> np.ndarray:
    """The old scan for "Pos" lists: positions of unknown entities."""
    found = []
    start = raw.find(_POS_TAG)
    while start >= 0:
        body = start + len(_POS_TAG)
        if body + 24 <= len(raw):
            found.append(raw[body:body + 24])
        start = raw.find(_POS_TAG, body)
    records = np.zeros(len(found), dtype=ENTITY_RECORD)
    if found:
        records["pos"] = np.frombuffer(b"".join(found), dtype=">f8").reshape(-1, 3)
    return records[np.isfinite(records["pos"]).all(axis=1)] if found else records


def _record_bytes(region, index: int):
    """A chunk slot's uncompressed NBT bytes, or None (empty or unreadable)."""
    record = region.records.get(index)
    if record is None:
        return None
    payload = record.compressed_payload
    if record.external:
        chunk_x, chunk_z = region.global_chunk_coordinates(index)
        try:
            payload = (region.path.parent / f"c.{chunk_x}.{chunk_z}.mcc").read_bytes()
        except OSError:
            return None
    compression = record.compression & 0x7F
    try:
        if compression == 1:
            return gzip.decompress(payload)
        if compression == 2:
            return zlib.decompress(payload)
        if compression == 3:
            return payload
    except (OSError, zlib.error, EOFError):
        return None
    return None


def read_region_entities(path: Path, region_x: int, region_z: int) -> dict:
    """{(chunk_x, chunk_z): (n, 3) positions} for one entities region file."""
    try:
        region = AnvilRegion(path, region_x, region_z)
    except (OSError, RegionFormatError):
        return {}
    out = {}
    for index in region.records:
        chunk_x, chunk_z = region.global_chunk_coordinates(index)
        raw = _record_bytes(region, index)
        if raw is None:
            continue
        positions = positions_in_nbt(raw)
        if len(positions):
            out[(chunk_x, chunk_z)] = positions
    return out


def _tag_bytes(tag) -> bytes:
    buffer = io.BytesIO()
    tag.write(buffer, byteorder="big")
    return buffer.getvalue()


class EntityChanges:
    """Undo record of Delete Entities: each touched entity chunk before and
    after, as zlib-packed NBT. len() is the number of entities removed."""

    def __init__(self, dimension: str):
        self.dimension = dimension
        self.chunks: list[tuple[int, int, bytes, bytes]] = []
        self.removed = 0
        self.added = 0  # pasted
        self.changed = 0  # edited by a mob filter

    def __len__(self):
        return self.removed + self.added + self.changed


def _in_box(position, low, high) -> bool:
    try:
        return all(low[i] <= float(position[i]) < high[i] + 1 for i in range(3))
    except (TypeError, ValueError, IndexError):
        return False


def delete_entities_in_box(world, dimension: str, low, high) -> tuple[EntityChanges, dict]:
    """Remove every entity whose position lies in the block box low..high
    (inclusive), riders with it, as MCEdit's Delete Entities. Returns the undo
    record and {(chunk_x, chunk_z): positions left} for the display."""
    import nbtlib
    changes = EntityChanges(dimension)
    left = {}
    for chunk_x in range(low[0] >> 4, (high[0] >> 4) + 1):
        for chunk_z in range(low[2] >> 4, (high[2] >> 4) + 1):
            try:
                tag = world.read_entity_chunk(chunk_x, chunk_z, dimension)
            except (OSError, RegionFormatError):
                continue
            if tag is None or not tag.get("Entities"):
                continue
            entities = tag["Entities"]
            kept = [entity for entity in entities if not _in_box(entity.get("Pos", ()), low, high)]
            if len(kept) == len(entities):
                continue
            before = _tag_bytes(tag)
            tag["Entities"] = nbtlib.List[nbtlib.Compound](kept)
            after = _tag_bytes(tag)
            world.write_entity_chunk(chunk_x, chunk_z, tag, dimension)
            changes.chunks.append((chunk_x, chunk_z, zlib.compress(before, 1), zlib.compress(after, 1)))
            changes.removed += len(entities) - len(kept)
            left[(chunk_x, chunk_z)] = positions_in_nbt(after)
    return changes, left


def copy_entities_in_box(world, dimension: str, low, high) -> list:
    """Every entity in the block box low..high (inclusive) for a copy:
    [((x, y, z) relative to low, tag without Pos/UUID)]. A hanging entity's
    block_pos (item frames, paintings) is made relative to low as well."""
    import copy as copying
    from daiku.formats.block_entity_versions import entity_copied, old_y_offset, world_format
    out = []
    for chunk_x in range(low[0] >> 4, (high[0] >> 4) + 1):
        for chunk_z in range(low[2] >> 4, (high[2] >> 4) + 1):
            try:
                tag = world.read_entity_chunk(chunk_x, chunk_z, dimension)
            except (OSError, RegionFormatError):
                continue
            key, release = world_format(world, tag)
            for entity in (tag or {}).get("Entities") or ():
                pos = entity.get("Pos", ())
                if not _in_box(pos, low, high):
                    continue
                data = copying.deepcopy(entity)
                data.pop("Pos", None)
                lift = old_y_offset(entity.get("id", ""), key)
                _strip_uuids(data)
                relative_block_pos(data, low, -1)
                try:  # an older world's: in today's format (the original kept)
                    data = entity_copied(data, key, release)
                except (KeyError, ValueError, TypeError, IndexError):
                    pass
                if data is not None:
                    out.append((tuple(float(pos[i]) - low[i] - (lift if i == 1 else 0.0) for i in range(3)), data))
    return out


def _strip_uuids(entity):
    for key in ("UUID", "UUIDMost", "UUIDLeast"):
        entity.pop(key, None)
    for rider in entity.get("Passengers") or ():
        _strip_uuids(rider)


def relative_block_pos(entity, origin, sign):
    """Move a hanging entity's block position by sign * origin."""
    import nbtlib
    if "block_pos" in entity:
        entity["block_pos"] = nbtlib.IntArray([int(v) + sign * origin[i] for i, v in enumerate(entity["block_pos"])])
    for i, key in enumerate(("TileX", "TileY", "TileZ")):
        if key in entity:
            entity[key] = nbtlib.Int(int(entity[key]) + sign * origin[i])


def _with_place(entity, pos, data_version=None):
    """A copy of a pasted entity at pos, with fresh UUIDs (riders too)."""
    import copy as copying
    import uuid
    import nbtlib
    data = copying.deepcopy(entity)
    two_longs = data_version is not None and data_version < 2566  # before 1.16

    def place(tag):
        tag["Pos"] = nbtlib.List[nbtlib.Double]([nbtlib.Double(v) for v in pos])
        raw = uuid.uuid4().bytes
        if two_longs:
            most, least = np.frombuffer(raw, dtype=">i8").tolist()
            tag["UUIDMost"], tag["UUIDLeast"] = nbtlib.Long(most), nbtlib.Long(least)
        else:
            tag["UUID"] = nbtlib.IntArray(np.frombuffer(raw, dtype=">i4").tolist())
        for rider in tag.get("Passengers") or ():
            place(rider)
    place(data)
    return data


def paste_entities(world, dimension: str, entities, dest, y_range=(-64, 319)) -> tuple[EntityChanges, dict]:
    """Add copied entities with the copy's low corner at dest. Returns the
    undo record and {(chunk_x, chunk_z): positions} for the display."""
    import nbtlib
    from daiku.formats.block_entity_versions import entity_for_paste, old_y_offset, world_format
    changes = EntityChanges(dimension)
    by_chunk = {}
    for (rx, ry, rz), data in entities:
        pos = (dest[0] + rx, dest[1] + ry, dest[2] + rz)
        if not y_range[0] <= pos[1] < y_range[1] + 1:
            continue
        by_chunk.setdefault((int(np.floor(pos[0])) >> 4, int(np.floor(pos[2])) >> 4), []).append((pos, data))
    shown = {}
    for (chunk_x, chunk_z), placed in by_chunk.items():
        try:
            tag = world.read_entity_chunk(chunk_x, chunk_z, dimension)
        except (OSError, RegionFormatError):
            tag = None
        if tag is None:
            tag = nbtlib.File({"DataVersion": nbtlib.Int(world.data_version),
                               "Position": nbtlib.IntArray([chunk_x, chunk_z]),
                               "Entities": nbtlib.List[nbtlib.Compound]()})
        key, release = world_format(world, tag)
        added = []
        for pos, data in placed:
            try:  # in the format of this world's version
                data = entity_for_paste(data, key, release)
            except (KeyError, ValueError, TypeError, IndexError):
                data = None
            if data is None:
                continue  # this version has no such entity
            lift = old_y_offset(data.get("id", ""), key, writing=True)
            entity = _with_place(data, (pos[0], pos[1] + lift, pos[2]), int(world.data_version or 0))
            relative_block_pos(entity, dest, 1)
            added.append(entity)
        if not added:
            continue
        before = _tag_bytes(tag)
        old = [e for e in (tag.get("Entities") or ()) if isinstance(e, nbtlib.Compound)]
        tag["Entities"] = nbtlib.List[nbtlib.Compound](old + added)
        after = _tag_bytes(tag)
        world.write_entity_chunk(chunk_x, chunk_z, tag, dimension)
        changes.chunks.append((chunk_x, chunk_z, zlib.compress(before, 1), zlib.compress(after, 1)))
        changes.added += len(added)
        shown[(chunk_x, chunk_z)] = positions_in_nbt(after)
    return changes, shown


def apply_entity_changes(world, changes: EntityChanges, undo: bool) -> dict:
    """Write the before (undo) or after (redo) state of each chunk back."""
    import nbtlib
    out = {}
    for chunk_x, chunk_z, before, after in changes.chunks:
        raw = zlib.decompress(before if undo else after)
        world.write_entity_chunk(chunk_x, chunk_z, nbtlib.File.parse(io.BytesIO(raw), byteorder="big"),
                                 changes.dimension)
        out[(chunk_x, chunk_z)] = positions_in_nbt(raw)
    return out


class EntityIndex:
    """Entity positions of one dimension around the camera, read on a
    background thread, nearest chunks first. want() moves the area as the
    camera moves; chunks read once are kept. `version` changes whenever more
    data arrives.

    Only the area is read, not the whole world: before 1.17 the entities are
    inside the block chunks, and reading every chunk of a large world kept a
    core busy for many seconds after opening it (the screen stuttered)."""

    REGION_CACHE = 4  # region files kept open (read whole: a few MB each)

    def __init__(self, region_directory: Path, center_chunk=(0, 0), in_chunks: bool = False, radius: int = 8,
                 delay: float = 0.0):
        """`delay`: seconds before the reading begins. The editor gives the
        first chunks of a world just opened that head start: this thread and
        the editor's own share one interpreter lock, and reading thousands of
        chunks' entities took half the time of the frames that were to show
        the first chunks."""
        # Before 1.17 entities are in the block regions themselves.
        self.directory = Path(region_directory) if in_chunks else Path(region_directory).parent / "entities"
        self.chunks: dict[tuple[int, int], np.ndarray] = {}
        self.version = 0
        self.done = False
        self._edited: set[tuple[int, int]] = set()
        self._read: set[tuple[int, int]] = set()
        self._regions: dict[tuple[int, int], object] = {}
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._area = (int(center_chunk[0]), int(center_chunk[1]), int(radius))
        self._delay = float(delay)
        threading.Thread(target=self._load, name="entity-index", daemon=True).start()

    def want(self, chunk_x: int, chunk_z: int, radius: int) -> None:
        """Read the chunks within radius of (chunk_x, chunk_z) next."""
        area = (int(chunk_x), int(chunk_z), int(radius))
        if area != self._area:
            self._area = area
            self._wake.set()

    def stop(self):
        self._stop.set()
        self._wake.set()

    def set_chunk(self, chunk_x: int, chunk_z: int, positions: np.ndarray) -> None:
        """Positions after an edit; a later background read of the file on
        disk (which still holds the old entities) must not undo it."""
        self._edited.add((chunk_x, chunk_z))
        if len(positions):
            self.chunks[(chunk_x, chunk_z)] = positions
        else:
            self.chunks.pop((chunk_x, chunk_z), None)
        self.version += 1

    def _missing(self, area):
        cx, cz, radius = area
        keys = [(x, z) for x in range(cx - radius, cx + radius + 1) for z in range(cz - radius, cz + radius + 1)
                if (x, z) not in self._read]
        keys.sort(key=lambda k: (k[0] - cx) ** 2 + (k[1] - cz) ** 2)
        return keys

    def _region(self, region_x: int, region_z: int):
        """The region file (kept for the next chunks), or None if there is none."""
        key = (region_x, region_z)
        if key in self._regions:
            self._regions[key] = self._regions.pop(key)  # most recently used last
            return self._regions[key]
        path = self.directory / f"r.{region_x}.{region_z}.mca"
        try:
            region = AnvilRegion(path, region_x, region_z) if path.is_file() else None
        except (OSError, RegionFormatError):
            region = None
        self._regions[key] = region
        while len(self._regions) > self.REGION_CACHE:
            del self._regions[next(iter(self._regions))]
        return region

    def _chunk_positions(self, chunk_x: int, chunk_z: int):
        region_x, region_z, local_x, local_z = AnvilRegion.region_coordinates(chunk_x, chunk_z)
        region = self._region(region_x, region_z)
        if region is None:
            return None
        raw = _record_bytes(region, AnvilRegion.chunk_index(local_x, local_z))
        return positions_in_nbt(raw) if raw is not None else None

    def _load(self):
        try:
            if self._delay > 0:
                self._stop.wait(self._delay)
            while not self._stop.is_set():
                area = self._area
                missing = self._missing(area)
                if not missing:
                    self.done = True
                    self._regions.clear()  # nothing more to read: let the files' bytes go
                    self._wake.wait()
                    self._wake.clear()
                    continue
                self.done = False
                last = time.perf_counter()
                fresh = False
                for chunk in missing:
                    if self._stop.is_set() or self._area != area:
                        break
                    positions = self._chunk_positions(*chunk)
                    self._read.add(chunk)
                    if positions is not None and len(positions) and chunk not in self._edited:
                        self.chunks[chunk] = positions
                        fresh = True
                    # A few new versions a second at most: each one rebuilds the drawn entities.
                    if fresh and time.perf_counter() - last > 0.25:
                        self.version += 1
                        fresh, last = False, time.perf_counter()
                if fresh:
                    self.version += 1
        finally:
            self.done = True

    def records_near(self, chunk_x: int, chunk_z: int, radius: int) -> np.ndarray:
        """ENTITY_RECORDs of entities in chunks within radius of (chunk_x, chunk_z)."""
        parts = [records for (x, z), records in tuple(self.chunks.items())
                 if abs(x - chunk_x) <= radius and abs(z - chunk_z) <= radius]
        if not parts:
            return np.zeros(0, dtype=ENTITY_RECORD)
        return np.concatenate([_as_records(part) for part in parts])

    def positions_near(self, chunk_x: int, chunk_z: int, radius: int) -> np.ndarray:
        """Positions of entities in chunks within radius of (chunk_x, chunk_z)."""
        return self.records_near(chunk_x, chunk_z, radius)["pos"].astype(np.float64)


def _as_records(part) -> np.ndarray:
    """Records from a record array or (older callers) an (n, 3) position array."""
    if part.dtype == ENTITY_RECORD:
        return part
    records = np.zeros(len(part), dtype=ENTITY_RECORD)
    records["pos"] = part
    return records
