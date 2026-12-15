"""World-level operations behind the editor's newer tools: Analyze, biome
painting, chunk delete / relight / prune, whole-dimension replace, NBT edits
of block entities and entities, and level.dat (world info) edits.

Everything here works on the world's in-memory regions and chunks, like the
block edits: nothing is written to disk until JavaWorld.save(). Each edit
returns an undo record that ``apply(world, undo)`` writes back.
"""
from __future__ import annotations

import copy
import csv
import io
import zlib

import nbtlib
import numpy as np

from daiku.editing.bulk import box_edit_iter
from daiku.world.chunk import BlockState
from daiku.world.region import AnvilRegion, RegionFormatError

AIR = BlockState("minecraft:air")
AIR_NAMES = ("minecraft:air", "minecraft:cave_air", "minecraft:void_air")


# ---- Analyze (MCEdit's Analyze: what the selection is made of) ----

def analyze_iter(get_chunk, low, high, y_range=(-64, 319)):
    """Count every block state in the box [low, high], one chunk section at a
    time. Yields (done, total) chunk columns; returns {BlockState: count}.
    Ungenerated chunks are not counted."""
    counts: dict[BlockState, int] = {}
    y_low, y_high = max(low[1], y_range[0]), min(high[1], y_range[1])
    chunk_xs = range(low[0] >> 4, (high[0] >> 4) + 1)
    chunk_zs = range(low[2] >> 4, (high[2] >> 4) + 1)
    total, done = len(chunk_xs) * len(chunk_zs), 0
    for chunk_z in chunk_zs:
        for chunk_x in chunk_xs:
            chunk = get_chunk(chunk_x, chunk_z)
            if chunk is not None and y_low <= y_high:
                x0, x1 = max(low[0], chunk_x * 16), min(high[0], chunk_x * 16 + 15)
                z0, z1 = max(low[2], chunk_z * 16), min(high[2], chunk_z * 16 + 15)
                for section_y in range(y_low >> 4, (y_high >> 4) + 1):
                    y0, y1 = max(y_low, section_y * 16), min(y_high, section_y * 16 + 15)
                    cells = (y1 - y0 + 1) * (z1 - z0 + 1) * (x1 - x0 + 1)
                    section = chunk.read_section(section_y)
                    if section is None:
                        counts[AIR] = counts.get(AIR, 0) + cells
                        continue
                    indices, states = section
                    part = indices[y0 - section_y * 16:y1 - section_y * 16 + 1,
                                   z0 - chunk_z * 16:z1 - chunk_z * 16 + 1,
                                   x0 - chunk_x * 16:x1 - chunk_x * 16 + 1]
                    for index, count in enumerate(np.bincount(part.reshape(-1), minlength=len(states)).tolist()):
                        if count:
                            counts[states[index]] = counts.get(states[index], 0) + count
            done += 1
            yield done, total
    return counts


def count_block_entities(get_chunk, low, high) -> dict:
    """{block entity id: count} inside the box."""
    found: dict[str, int] = {}
    for _chunk, entity in block_entities_in_box(get_chunk, low, high):
        name = str(entity.get("id", "?"))
        found[name] = found.get(name, 0) + 1
    return found


def count_entities(world, dimension, low, high) -> dict:
    """{entity id: count} inside the box (riders counted with their mount)."""
    found: dict[str, int] = {}
    for _chunk_key, _index, entity in entities_in_box(world, dimension, low, high):
        name = str(entity.get("id", "?"))
        found[name] = found.get(name, 0) + 1
    return found


def write_analysis_csv(path, blocks: dict, block_entities: dict, entities: dict, low, high) -> None:
    """Save an analysis as CSV (Excel reads it; UTF-8 with a BOM)."""
    total = sum(blocks.values()) or 1
    with open(path, "w", newline="", encoding="utf-8-sig") as stream:
        out = csv.writer(stream)
        out.writerow(["Selection", f"{low[0]},{low[1]},{low[2]}", f"{high[0]},{high[1]},{high[2]}"])
        out.writerow([])
        out.writerow(["Kind", "Name", "States", "Count", "Percent"])
        for state, count in sorted(blocks.items(), key=lambda item: (-item[1], item[0].name)):
            states = ",".join(f"{k}={v}" for k, v in state.properties)
            out.writerow(["block", state.name, states, count, f"{count * 100 / total:.3f}"])
        for name, count in sorted(block_entities.items(), key=lambda item: -item[1]):
            out.writerow(["block entity", name, "", count, ""])
        for name, count in sorted(entities.items(), key=lambda item: -item[1]):
            out.writerow(["entity", name, "", count, ""])


# ---- Block entities and entities in a box (for Edit NBT) ----

def block_entities_in_box(get_chunk, low, high):
    """[(chunk, block entity compound)] whose x, y, z lies in the box."""
    out = []
    for chunk_x in range(low[0] >> 4, (high[0] >> 4) + 1):
        for chunk_z in range(low[2] >> 4, (high[2] >> 4) + 1):
            chunk = get_chunk(chunk_x, chunk_z)
            if chunk is None:
                continue
            for entity in chunk.chunk_tag.get("block_entities") or ():
                try:
                    x, y, z = (int(entity.get(axis, 0)) for axis in ("x", "y", "z"))
                except (TypeError, ValueError):
                    continue
                if low[0] <= x <= high[0] and low[1] <= y <= high[1] and low[2] <= z <= high[2]:
                    out.append((chunk, entity))
    return out


def _entity_in_box(entity, low, high) -> bool:
    try:
        pos = entity.get("Pos", ())
        return all(low[i] <= float(pos[i]) < high[i] + 1 for i in range(3))
    except (TypeError, ValueError, IndexError):
        return False


def entities_in_box(world, dimension, low, high):
    """[((chunk_x, chunk_z), index in the chunk's Entities, entity)]."""
    out = []
    for chunk_x in range(low[0] >> 4, (high[0] >> 4) + 1):
        for chunk_z in range(low[2] >> 4, (high[2] >> 4) + 1):
            try:
                tag = world.read_entity_chunk(chunk_x, chunk_z, dimension)
            except (OSError, RegionFormatError):
                continue
            for index, entity in enumerate((tag or {}).get("Entities") or ()):
                if _entity_in_box(entity, low, high):
                    out.append(((chunk_x, chunk_z), index, entity))
    return out


class BlockEntityEdit:
    """Undo record of an NBT edit of one block entity: the chunk's whole
    block_entities list before and after (zlib-packed NBT)."""

    def __init__(self, dimension, chunk_x, chunk_z, before: bytes, after: bytes):
        self.dimension, self.chunk_x, self.chunk_z = dimension, chunk_x, chunk_z
        self.before, self.after = before, after

    def __len__(self):
        return 1

    def apply(self, get_chunk, undo: bool):
        """Writes the list back; returns the chunk (to save and re-mesh)."""
        chunk = get_chunk(self.chunk_x, self.chunk_z)
        if chunk is None:
            return None
        chunk.chunk_tag["block_entities"] = _unpack_list(self.before if undo else self.after)
        chunk.dirty = True
        return chunk


def _pack_list(entries) -> bytes:
    root = nbtlib.File({"list": nbtlib.List[nbtlib.Compound](list(entries))})
    buffer = io.BytesIO()
    root.write(buffer, byteorder="big")
    return zlib.compress(buffer.getvalue(), 1)


def _unpack_list(data: bytes):
    root = nbtlib.File.parse(io.BytesIO(zlib.decompress(data)), byteorder="big")
    return root["list"]


def edit_block_entity(chunk, dimension, old_entity, new_entity) -> BlockEntityEdit:
    """Replace one block entity (found by identity) with new_entity."""
    entities = chunk.chunk_tag.get("block_entities")
    before = _pack_list(entities)
    position = next(i for i, entity in enumerate(entities) if entity is old_entity)
    entities[position] = new_entity
    chunk.dirty = True
    return BlockEntityEdit(dimension, chunk.chunk_x, chunk.chunk_z, before, _pack_list(entities))


def edit_entity(world, dimension, chunk_key, index, new_entity):
    """Replace entity number ``index`` of an entity chunk. Returns the undo
    record (an EntityChanges, as Delete Entities makes) and the chunk's
    entity positions afterwards."""
    from daiku.world.entities import _tag_bytes, positions_in_nbt
    chunk_x, chunk_z = chunk_key
    tag = world.read_entity_chunk(chunk_x, chunk_z, dimension)
    before = _tag_bytes(tag)
    tag["Entities"][index] = new_entity
    after = _tag_bytes(tag)
    world.write_entity_chunk(chunk_x, chunk_z, tag, dimension)
    changes = EntityEdit(dimension)
    changes.chunks.append((chunk_x, chunk_z, zlib.compress(before, 1), zlib.compress(after, 1)))
    return changes, positions_in_nbt(after)


def _entity_edit_class():
    from daiku.world.entities import EntityChanges

    class EntityEdit(EntityChanges):
        """An NBT edit of an entity: one undo step even though nothing was
        added or removed."""

        def __len__(self):
            return 1
    return EntityEdit


EntityEdit = _entity_edit_class()


# ---- Biomes (4x4x4 cells, as the game stores them since 1.18) ----

class BiomeChanges:
    """Undo record of a biome edit: each touched section's 64 cells before
    and after."""

    def __init__(self, dimension):
        self.dimension = dimension
        self.sections = []  # (chunk_x, chunk_z, section_y, before cells, after cells)
        self.cells = 0

    def __len__(self):
        return self.cells

    def apply_iter(self, get_chunk, undo: bool, touched: set):
        order = list(reversed(self.sections)) if undo else self.sections
        for done, (chunk_x, chunk_z, section_y, before, after) in enumerate(order, 1):
            chunk = get_chunk(chunk_x, chunk_z)
            if chunk is not None:
                chunk.write_biomes(section_y, before if undo else after)
                touched.add(chunk)
            if done % 64 == 0 or done == len(order):
                yield done, len(order)


def set_biome_iter(get_chunk, low, high, biome: str, dimension, y_range=(-64, 319), changes=None, touched=None):
    """Set every 4x4x4 biome cell the box [low, high] reaches to ``biome``
    (like /fillbiome). Yields (done, total) chunks; returns (changes, touched)."""
    changes = BiomeChanges(dimension) if changes is None else changes
    touched = set() if touched is None else touched
    y_low, y_high = max(low[1], y_range[0]), min(high[1], y_range[1])
    chunk_xs = range(low[0] >> 4, (high[0] >> 4) + 1)
    chunk_zs = range(low[2] >> 4, (high[2] >> 4) + 1)
    total, done = len(chunk_xs) * len(chunk_zs), 0
    qx = np.arange(4)
    for chunk_z in chunk_zs:
        for chunk_x in chunk_xs:
            chunk = get_chunk(chunk_x, chunk_z)
            if chunk is not None and y_low <= y_high:
                cell_x = chunk_x * 16 + qx * 4
                cell_z = chunk_z * 16 + qx * 4
                in_x = (cell_x + 3 >= low[0]) & (cell_x <= high[0])
                in_z = (cell_z + 3 >= low[2]) & (cell_z <= high[2])
                for section_y in range(y_low >> 4, (y_high >> 4) + 1):
                    cell_y = section_y * 16 + qx * 4
                    in_y = (cell_y + 3 >= y_low) & (cell_y <= y_high)
                    mask = (in_y[:, None, None] & in_z[None, :, None] & in_x[None, None, :]).reshape(-1)
                    before = chunk.read_biomes(section_y)
                    if before is None:
                        # Not stored: an all-air section; the game keeps its biomes too.
                        neighbour = next((chunk.read_biomes(section_y + d) for d in (-1, 1, -2, 2)
                                          if chunk.read_biomes(section_y + d) is not None), None)
                        before = neighbour or ["minecraft:plains"] * 64
                    after = [biome if m else old for m, old in zip(mask.tolist(), before)]
                    if after == before and chunk.read_biomes(section_y) is not None:
                        continue
                    chunk.write_biomes(section_y, after)
                    touched.add(chunk)
                    changes.sections.append((chunk_x, chunk_z, section_y, before, after))
                    changes.cells += sum(1 for a, b in zip(after, before) if a != b)
            done += 1
            yield done, total
    return changes, touched


def biome_at(get_chunk, x, y, z):
    chunk = get_chunk(x >> 4, z >> 4)
    if chunk is None:
        return None
    return chunk.get_biome(x & 15, y, z & 15)


# ---- Chunks: delete (the game generates them again), relight, prune ----

class ChunkDeletion:
    """Undo record of Delete Chunks / Prune: the removed chunk records
    (block data and entities), put back on undo."""

    def __init__(self, dimension):
        self.dimension = dimension
        self.chunks = []  # (chunk_x, chunk_z, {"region"|"entities": ChunkRecord})

    def __len__(self):
        return len(self.chunks)

    def apply(self, world, undo: bool):
        """Returns the chunk positions whose display must be rebuilt."""
        keys = []
        with world._regions_lock:
            for chunk_x, chunk_z, records in self.chunks:
                region_x, region_z, local_x, local_z = AnvilRegion.region_coordinates(chunk_x, chunk_z)
                index = AnvilRegion.chunk_index(local_x, local_z)
                for kind, record in records.items():
                    region = _kind_region(world, kind, region_x, region_z, self.dimension)
                    if undo:
                        region.records[index] = record
                    else:
                        region.records.pop(index, None)
                    region.changed.add(index)
                forget_chunk(world, self.dimension, chunk_x, chunk_z)
                keys.append((chunk_x, chunk_z))
        return keys


def _kind_region(world, kind, region_x, region_z, dimension):
    if kind == "region":
        return world.open_region(region_x, region_z, dimension)
    if kind == "entities":
        return world.open_entity_region(region_x, region_z, dimension)
    raise ValueError(kind)


def forget_chunk(world, dimension, chunk_x, chunk_z):
    """Drop the parsed chunk from the world's cache (it is read again from
    the region record)."""
    with world._regions_lock:
        world._chunk_cache.pop((dimension, chunk_x, chunk_z), None)
        world._render_boundary_cache.pop((dimension, chunk_x, chunk_z), None)


def delete_chunks_iter(world, dimension, positions, changes=None):
    """Remove the chunks at ``positions`` (block data and entities) so that
    Minecraft generates them anew. Yields progress; returns the undo record."""
    changes = ChunkDeletion(dimension) if changes is None else changes
    positions = list(positions)
    for done, (chunk_x, chunk_z) in enumerate(positions, 1):
        region_x, region_z, local_x, local_z = AnvilRegion.region_coordinates(chunk_x, chunk_z)
        index = AnvilRegion.chunk_index(local_x, local_z)
        records = {}
        with world._regions_lock:
            for kind in ("region", "entities"):
                try:
                    region = _kind_region(world, kind, region_x, region_z, dimension)
                except (OSError, RegionFormatError):
                    continue
                record = region.records.pop(index, None)
                if record is not None:
                    region.changed.add(index)
                    records[kind] = record
            forget_chunk(world, dimension, chunk_x, chunk_z)
        if "region" in records or "entities" in records:
            changes.chunks.append((chunk_x, chunk_z, records))
        if done % 32 == 0 or done == len(positions):
            yield done, len(positions)
    return changes


def relight_chunks_iter(get_chunk, positions):
    """Make the game recalculate light and height maps of these chunks (it
    does so when it loads a chunk marked unlit). Returns the chunks touched."""
    touched = set()
    positions = list(positions)
    for done, (chunk_x, chunk_z) in enumerate(positions, 1):
        chunk = get_chunk(chunk_x, chunk_z)
        if chunk is not None:
            chunk.invalidate_light()
            touched.add(chunk)
        if done % 32 == 0 or done == len(positions):
            yield done, len(positions)
    return touched


def chunks_in_box(world, dimension, low, high):
    """Generated chunks (cx, cz) the box touches, and the count of all its chunks."""
    present = world.chunk_positions(dimension)
    x0, x1, z0, z1 = low[0] >> 4, high[0] >> 4, low[2] >> 4, high[2] >> 4
    inside = (present[:, 0] >= x0) & (present[:, 0] <= x1) & (present[:, 1] >= z0) & (present[:, 1] <= z1)
    return [tuple(p) for p in present[inside].tolist()], (x1 - x0 + 1) * (z1 - z0 + 1), \
        [tuple(p) for p in present[~inside].tolist()]


# ---- Whole-dimension replace ----

def world_edit_iter(get_chunk, positions, mapper, y_range, changes, touched, chance=100.0, rng=None,
                    flush=None, flush_every=64):
    """Run a block mapper over every chunk in ``positions`` (each top to
    bottom). ``flush(touched)`` is called every ``flush_every`` chunks so that
    edited chunks can be written to their regions and dropped from memory.
    Yields (done, total); returns (changes, touched, skipped)."""
    positions = list(positions)
    skipped = 0
    for done, (chunk_x, chunk_z) in enumerate(positions, 1):
        low = (chunk_x * 16, y_range[0], chunk_z * 16)
        high = (chunk_x * 16 + 15, y_range[1], chunk_z * 16 + 15)
        inner = box_edit_iter(get_chunk, low, high, mapper, y_range, changes, touched, chance, rng)
        try:
            while True:
                next(inner)
        except StopIteration as stop:
            skipped += stop.value[2]
        if flush is not None and done % flush_every == 0:
            flush(touched)
        yield done, len(positions)
    if flush is not None:
        flush(touched)
    return changes, touched, skipped


# ---- level.dat (world info) ----

class LevelDataChange:
    """Undo record of a world-info edit: level.dat's Data before and after."""

    def __init__(self, before, after):
        self.before, self.after = before, after

    def __len__(self):
        return 1

    def apply(self, world, undo: bool):
        world.level_data["Data"] = copy.deepcopy(self.before if undo else self.after)
        refresh_world_name(world)
        world.players.level_dirty = True


def refresh_world_name(world):
    data = world.level_data.get("Data", {})
    world.name = str(data.get("LevelName", world.path.name))


GAME_MODES = ("Survival", "Creative", "Adventure", "Spectator")
DIFFICULTIES = ("Peaceful", "Easy", "Normal", "Hard")
WEATHER = ("Clear", "Rain", "Thunder")


def weather_of(data) -> str:
    if int(data.get("thundering", 0)) and int(data.get("raining", 0)):
        return "Thunder"
    return "Rain" if int(data.get("raining", 0)) else "Clear"


def set_weather(data, weather: str) -> None:
    """Like /weather: the new weather lasts a while (5 to 15 minutes)."""
    data["raining"] = nbtlib.Byte(1 if weather in ("Rain", "Thunder") else 0)
    data["thundering"] = nbtlib.Byte(1 if weather == "Thunder" else 0)
    if weather == "Clear":
        data["clearWeatherTime"] = nbtlib.Int(12000)
        data["rainTime"] = nbtlib.Int(max(int(data.get("rainTime", 0)), 12000))
        data["thunderTime"] = nbtlib.Int(max(int(data.get("thunderTime", 0)), 12000))
    else:
        data["clearWeatherTime"] = nbtlib.Int(0)
        data["rainTime"] = nbtlib.Int(12000)
        data["thunderTime"] = nbtlib.Int(12000 if weather == "Thunder" else max(int(data.get("thunderTime", 0)), 12000))


def game_rules(data):
    """(compound, modern) — 1.21.11 keeps typed rules in game_rules; older
    worlds keep text values in GameRules."""
    if "game_rules" in data:
        return data["game_rules"], True
    return data.get("GameRules", nbtlib.Compound()), False
