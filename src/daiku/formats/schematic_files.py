"""Import / export of copied regions in other tools' file formats.

* ``.schematic`` - MCEdit / old WorldEdit (numeric block IDs, before 1.13)
* ``.schem``     - Sponge schematic v1-v3 (WorldEdit 7, FAWE); written as v2
* ``.nbt``       - Minecraft structure file (structure blocks, /place)
* ``.litematic`` - Litematica

Everything is converted to and from :class:`Schematic` ([y][z][x] palette
indices), with block entities and entities (mobs, armor stands, frames...)
at positions relative to the box. Pre-1.13 data is converted on reading
(see legacy_entities).
"""
from __future__ import annotations

import copy
import time
from dataclasses import dataclass, field
from pathlib import Path

import nbtlib
import numpy as np

from daiku.editing.schematic import AIR, AIR_NAMES, Schematic, save_structure
from daiku.formats.legacy_ids import ReverseTable, flattening_table, legacy_to_state, modernize
from daiku.world.chunk import BlockState

EXTENSIONS = (".schematic", ".schem", ".nbt", ".litematic")
FILE_TYPES = [("All schematic files", "*.schematic *.schem *.nbt *.litematic"),
              ("MCEdit schematic", "*.schematic"), ("Sponge schematic (WorldEdit)", "*.schem"),
              ("Minecraft structure", "*.nbt"), ("Litematica", "*.litematic")]


@dataclass
class FileReport:
    format: str
    notes: list = field(default_factory=list)


# ---- Block state strings: minecraft:oak_stairs[facing=east,half=top] ----

def parse_state(text: str) -> BlockState:
    text = str(text).strip()
    name, _, rest = text.partition("[")
    if ":" not in name:
        name = "minecraft:" + name
    props = []
    if rest:
        for part in rest.rstrip("]").split(","):
            key, _, value = part.partition("=")
            if key:
                props.append((key.strip(), value.strip()))
    return modernize(BlockState(name, tuple(sorted(props))))


def state_string(state: BlockState) -> str:
    if not state.properties:
        return state.name
    return state.name + "[" + ",".join(f"{k}={v}" for k, v in state.properties) + "]"


def _state_from_tag(tag) -> BlockState:
    return modernize(BlockState.from_tag(tag))


# ---- Packed numbers ----

def decode_varints(data) -> np.ndarray:
    """Sponge BlockData: unsigned LEB128 varints."""
    b = np.asarray(data).astype(np.uint8, copy=False).reshape(-1)
    more = b >= 128
    if not more.any():
        return b.astype(np.int64)
    ends = ~more
    starts = np.flatnonzero(np.concatenate(([True], ends[:-1])))
    group = np.cumsum(np.concatenate(([0], ends[:-1].astype(np.int64))))
    position = np.arange(b.size, dtype=np.int64) - starts[group]
    parts = (b & 0x7F).astype(np.int64) << (7 * position)
    return np.add.reduceat(parts, starts)


def encode_varints(values) -> np.ndarray:
    values = np.asarray(values, dtype=np.int64).reshape(-1)
    nbytes = np.ones(values.size, dtype=np.int64)
    for limit in (1 << 7, 1 << 14, 1 << 21, 1 << 28):
        nbytes += values >= limit
    starts = np.concatenate(([0], np.cumsum(nbytes)[:-1]))
    out = np.zeros(int(nbytes.sum()), dtype=np.uint8)
    for k in range(int(nbytes.max()) if values.size else 0):
        sel = nbytes > k
        byte = (values[sel] >> (7 * k)) & 0x7F
        byte |= np.where(nbytes[sel] > k + 1, 0x80, 0)
        out[starts[sel] + k] = byte
    return out


def _bits_for(count: int) -> int:
    return max(2, (count - 1).bit_length())


def unpack_litematic(longs, bits: int, count: int, first: int = 0) -> np.ndarray:
    """Litematica packs values back to back, spanning long boundaries.
    Values first .. first + count - 1."""
    words = np.asarray(longs, dtype=np.int64).view(np.uint64)
    out = np.zeros(count, dtype=np.int64)
    if words.size == 0:
        return out
    last = words.size - 1
    mask = np.uint64((1 << bits) - 1)
    step = 1 << 22
    for begin in range(0, count, step):
        index = np.arange(first + begin, first + min(count, begin + step), dtype=np.uint64) * np.uint64(bits)
        word = np.minimum((index >> np.uint64(6)).astype(np.int64), last)
        offset = index & np.uint64(63)
        low = words[word] >> offset
        spill = (offset + np.uint64(bits)) > np.uint64(64)
        high = np.where(spill, words[np.minimum(word + 1, last)] << ((np.uint64(64) - offset) & np.uint64(63)),
                        np.uint64(0))
        out[begin:begin + index.size] = ((low | high) & mask).astype(np.int64)
    return out


def pack_litematic(values, bits: int) -> np.ndarray:
    values = np.asarray(values, dtype=np.uint64).reshape(-1)
    count = values.size
    words = np.zeros((count * bits + 63) // 64 + 1, dtype=np.uint64)
    step = 1 << 22
    for begin in range(0, count, step):
        part = values[begin:begin + step]
        index = np.arange(begin, begin + part.size, dtype=np.uint64) * np.uint64(bits)
        word = (index >> np.uint64(6)).astype(np.int64)
        offset = index & np.uint64(63)
        np.bitwise_or.at(words, word, part << offset)
        spill = (offset + np.uint64(bits)) > np.uint64(64)
        if spill.any():
            np.bitwise_or.at(words, word[spill] + 1, part[spill] >> (np.uint64(64) - offset[spill]))
    return words[:-1].view(np.int64)


# ---- Shared helpers ----

def _palette_lut(states_by_id):
    """A {stored id: BlockState} mapping as a compact Schematic palette and
    the stored id -> palette index table (16-bit when it fits)."""
    palette, index = [AIR], {AIR: 0}
    lut = np.zeros(max(states_by_id, default=0) + 1, dtype=np.uint32)
    for stored, state in states_by_id.items():
        i = index.get(state)
        if i is None:
            i = index[state] = len(palette)
            palette.append(state)
        lut[stored] = i
    return palette, lut.astype(np.uint16) if len(palette) < 65536 else lut


def _palette_and_blocks(states_by_id, blocks):
    palette, lut = _palette_lut(states_by_id)
    return palette, lut[blocks]


def _decode_varints_into(data, lut, out):
    """Sponge BlockData straight into ``out`` (palette indices), a few
    megabytes at a time: decoding all at once takes 8 bytes per block."""
    raw = np.asarray(data).view(np.uint8).reshape(-1)
    start, filled, step = 0, 0, 4 << 20
    while start < raw.size and filled < out.size:
        end = min(raw.size, start + step)
        while end < raw.size and end > start and raw[end - 1] >= 128:
            end -= 1  # end on the last byte of a number
        values = decode_varints(raw[start:end])
        n = min(values.size, out.size - filled)
        out[filled:filled + n] = lut[np.minimum(values[:n], lut.size - 1)]
        filled += n
        start = end
    return filled


def _entity_tag(entity_id, pos, data=None) -> nbtlib.Compound:
    tag = nbtlib.Compound(copy.deepcopy(data) if data is not None else {})
    for key in ("Pos", "Id", "id", "x", "y", "z"):
        tag.pop(key, None)
    tag["id"] = nbtlib.String(entity_id if ":" in entity_id else "minecraft:" + entity_id)
    tag["x"], tag["y"], tag["z"] = (nbtlib.Int(v) for v in pos)
    return tag


def _mob_tag(entity_id, data) -> nbtlib.Compound:
    """An entity's data for the copy stack: no Pos / UUID, an "id"."""
    tag = nbtlib.Compound(copy.deepcopy(data))
    for key in ("Pos", "Id", "UUID", "UUIDMost", "UUIDLeast"):
        tag.pop(key, None)
    tag["id"] = nbtlib.String(entity_id if ":" in entity_id else "minecraft:" + entity_id)
    return tag


def _short(value: int) -> nbtlib.Short:
    return nbtlib.Short(value - 65536 if value >= 32768 else value)


def _used_palette(schematic):
    """Only the states actually used, with air first (Litematica wants it)."""
    used = np.unique(schematic.blocks)
    states = [schematic.palette[i] for i in used.tolist()]
    order = sorted(range(len(states)), key=lambda k: states[k].name not in AIR_NAMES)
    remap = np.zeros(int(used.max()) + 1 if used.size else 1, dtype=np.int64)
    for new, k in enumerate(order):
        remap[int(used[k])] = new
    return [states[k] for k in order], remap[schematic.blocks]


# ---- Loading ----

def load_file(path, block_shapes=None) -> tuple[Schematic, FileReport]:
    """``block_shapes`` (the textures' {name: "cross"/"model"}) tells which
    blocks are full cubes when connections of a pre-1.13 file are worked out."""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".nbt":
        info = {}
        return _upgraded(*_load_structure(path, info), info.get("data_version", 0))
    root = nbtlib.load(str(path))
    if suffix == ".litematic":
        return _upgraded(*_load_litematic(root), int(root.get("MinecraftDataVersion", 0) or 0))
    if suffix == ".schem" or "Palette" in root or isinstance(root.get("Schematic"), nbtlib.Compound):
        body = root["Schematic"] if isinstance(root.get("Schematic"), nbtlib.Compound) else root
        return _upgraded(*_load_sponge(root), int(body.get("DataVersion", 0) or 0))
    if suffix == ".schematic":
        return _load_legacy(root, block_shapes)
    raise ValueError(f"Unsupported file type: {path.suffix}")


def _upgraded(schematic, report, data_version):
    """Block entities of a file saved by an older version, in today's format
    (chest contents, sign text...); a paste into a world of that version
    writes them back as they were."""
    from daiku.formats.block_entity_versions import CURRENT, FLATTENING, copied, entity_copied
    if not data_version or data_version >= CURRENT:
        return schematic, report
    key = max(data_version, FLATTENING)  # these formats are all 1.13 or newer
    mobs = []
    for pos, tag in schematic.entities:
        try:
            new = entity_copied(tag, key, None)
        except (KeyError, ValueError, TypeError, IndexError):
            new = tag
        if new is not None:
            mobs.append((pos, new))
    schematic.entities = mobs
    converted = []
    for pos, tag in schematic.block_entities:
        x, y, z = (int(v) for v in pos)
        try:
            state = schematic.palette[int(schematic.blocks[y, z, x])]
            _state, new = copied(tag, key, None, state)
        except (KeyError, ValueError, TypeError, IndexError):
            new = tag
        if new is not None:
            converted.append((pos, new))
    schematic.block_entities = converted
    return schematic, report


def _load_legacy(root, block_shapes=None):
    report = FileReport("MCEdit .schematic")
    width, height, length = (int(root.get(k, 0)) & 0xFFFF for k in ("Width", "Height", "Length"))
    volume = width * height * length
    if volume == 0 or "Blocks" not in root or len(root["Blocks"]) < volume:
        raise ValueError("The file has no block data (it is empty or damaged)")
    materials = str(root.get("Materials", "Alpha"))
    if materials != "Alpha":
        report.notes.append(f"Materials '{materials}' read as Java Edition IDs")
    table = flattening_table()
    if not table:
        raise ValueError("Reading .schematic needs the Minecraft 1.21.11 client jar "
                         "(set DAIKU_MINECRAFT_JAR if it is elsewhere)")
    # MCEdit schematics can hold hundreds of millions of blocks: the old
    # id << 4 | data values (16 bits) are worked a slice at a time, so only
    # the result array is ever full size.
    raw_ids = np.asarray(root["Blocks"]).view(np.uint8)
    add_nibbles = np.asarray(root["AddBlocks"]).view(np.uint8) if "AddBlocks" in root else None
    add_bytes = np.asarray(root["Add"]).view(np.uint8) if "Add" in root and add_nibbles is None else None
    raw_data = np.asarray(root["Data"]).view(np.uint8) if "Data" in root and len(root["Data"]) >= volume else None
    step = 16 << 20  # even: AddBlocks holds two blocks per byte

    def combined(start, end):
        value = raw_ids[start:end].astype(np.uint16) << 4
        if add_nibbles is not None:  # WorldEdit: high 4 bits, first block in the high nibble
            packed = add_nibbles[start // 2:(end + 1) // 2]
            add = np.empty(packed.size * 2, dtype=np.uint16)
            add[0::2], add[1::2] = packed >> 4, packed & 15
            value |= add[:end - start] << 12
        elif add_bytes is not None:  # Schematica: one byte per block
            value |= (add_bytes[start:end] & 15).astype(np.uint16) << 12
        if raw_data is not None:
            value |= raw_data[start:end] & np.uint8(15)
        return value
    counts = np.zeros(1 << 16, dtype=np.int64)
    for start in range(0, volume, step):
        counts += np.bincount(combined(start, min(volume, start + step)), minlength=1 << 16)
    lut = np.zeros(counts.size, dtype=np.uint32)
    palette, index, unknown = [AIR], {AIR: 0}, 0
    for value in np.flatnonzero(counts).tolist():
        state = legacy_to_state(table, value >> 4, value & 15)
        if state is None:
            unknown += int(counts[value])
            continue
        i = index.get(state)
        if i is None:
            i = index[state] = len(palette)
            palette.append(state)
        lut[value] = i
    if unknown:
        report.notes.append(f"{unknown:,} blocks with unknown IDs became air")
    lut = lut.astype(np.uint32 if len(palette) >= 60000 else np.uint16)
    blocks = np.empty(volume, dtype=lut.dtype)
    for start in range(0, volume, step):
        end = min(volume, start + step)
        blocks[start:end] = lut[combined(start, end)]
    blocks = blocks.reshape(height, length, width)
    # Chest contents, sign text, banner/bed colours, pot plants, head types...
    from daiku.formats.legacy_entities import convert_block_entity, convert_entity
    block_entities, failed = [], 0
    data_values = np.asarray(root["Data"]).view(np.uint8) if "Data" in root else None
    for old in root.get("TileEntities") or ():
        try:
            x, y, z = (int(old[k]) for k in ("x", "y", "z"))
            if not (0 <= x < width and 0 <= y < height and 0 <= z < length):
                continue
            state = palette[int(blocks[y, z, x])]
            data = int(data_values[(y * length + z) * width + x]) & 15 if data_values is not None else None
            new_state, tag = convert_block_entity(old, state, data)
        except (KeyError, ValueError, TypeError, IndexError):
            failed += 1
            continue
        if new_state != state:
            i = index.get(new_state)
            if i is None:
                i = index[new_state] = len(palette)
                palette.append(new_state)
            blocks[y, z, x] = i
        if tag is not None:
            tag["x"], tag["y"], tag["z"] = nbtlib.Int(x), nbtlib.Int(y), nbtlib.Int(z)
            block_entities.append(((x, y, z), tag))
    if block_entities:
        report.notes.append(f"{len(block_entities)} block entities (contents, text, colours) converted")
    if failed:
        report.notes.append(f"{failed} block entities could not be read")
    entities = []
    for old in root.get("Entities") or ():
        try:
            converted = convert_entity(old)
        except (KeyError, ValueError, TypeError, IndexError):
            converted = None
        if converted is not None:
            entities.append(converted)
    skipped = len(root.get("Entities") or ()) - len(entities)
    if entities:
        report.notes.append(f"{len(entities)} entities converted")
    if skipped:
        report.notes.append(f"{skipped} entities could not be converted")
    # MCEdit stores positions inside the box; old WorldEdit ones may be where
    # they were in the world (its WEOrigin).
    origin = [int(root.get(k, 0)) for k in ("WEOriginX", "WEOriginY", "WEOriginZ")]

    def inside(points):
        return all(-1 <= x <= width + 1 and -1 <= y <= height + 1 and -1 <= z <= length + 1 for x, y, z in points)
    moved = [(x - origin[0], y - origin[1], z - origin[2]) for (x, y, z), _tag in entities]
    if entities and any(origin) and not inside([p for p, _t in entities]) and inside(moved):
        entities = [(p, tag) for p, (_old, tag) in zip(moved, entities)]
    schematic = Schematic(blocks, palette, block_entities, entities=entities)
    # Fences, panes, walls, stair corners, doors... connect the way the game
    # works them out when it loads pre-1.13 blocks.
    from daiku.editing.shapes import update_shapes
    update_shapes(schematic, block_shapes)
    return schematic, report


def _load_sponge(root):
    body = root["Schematic"] if isinstance(root.get("Schematic"), nbtlib.Compound) else root
    version = int(body.get("Version", 1))
    report = FileReport(f"Sponge .schem v{version}")
    width, height, length = (int(body[k]) & 0xFFFF for k in ("Width", "Height", "Length"))
    container = body["Blocks"] if version >= 3 else body
    palette_tag = container["Palette"]
    data = container["Data"] if version >= 3 else body["BlockData"]
    states = {int(v): parse_state(k) for k, v in palette_tag.items()}
    palette, lut = _palette_lut(states)
    blocks = np.zeros(width * height * length, dtype=lut.dtype)
    _decode_varints_into(data, lut, blocks)
    entities = []
    for tag in container.get("BlockEntities", body.get("TileEntities", ())) or ():
        pos = [int(v) for v in tag["Pos"]]
        payload = tag["Data"] if version >= 3 and "Data" in tag else tag
        entities.append((tuple(pos), _entity_tag(str(tag.get("Id", payload.get("id", ""))), pos, payload)))
    mobs = []
    for tag in body.get("Entities") or ():
        pos = tag.get("Pos")
        payload = tag["Data"] if version >= 3 and "Data" in tag else tag
        if pos is None or len(pos) != 3:
            continue
        mobs.append((tuple(float(v) for v in pos), _mob_tag(str(tag.get("Id", payload.get("id", ""))), payload)))
    if mobs:
        report.notes.append(f"{len(mobs)} entities")
    return Schematic(blocks.reshape(height, length, width), palette, entities, entities=mobs), report


def _load_structure(path, info=None):
    from daiku.formats.structure_nbt import read_structure
    report = FileReport("Minecraft structure .nbt")
    (width, height, length), palettes, xs, ys, zs, values, special, mob_entries = read_structure(path, info)
    if not palettes:
        raise ValueError("The structure has no block palette")
    states = {i: _state_from_tag(tag) for i, tag in enumerate(palettes[0])}
    if len(palettes) > 1:
        report.notes.append(f"{len(palettes)} palette variants; the first is used")
    blocks = np.full((height, length, width), -1, dtype=np.int64)
    inside = (xs >= 0) & (xs < width) & (ys >= 0) & (ys < height) & (zs >= 0) & (zs < length)
    blocks[ys[inside], zs[inside], xs[inside]] = np.clip(values[inside], 0, max(0, len(states) - 1))
    entities = [((x, y, z), _entity_tag(str(nbt.get("id", "")), (x, y, z), nbt))
                for (x, y, z), nbt in special if 0 <= x < width and 0 <= y < height and 0 <= z < length]
    void = blocks < 0
    if void.any():  # positions left out are structure void: keep what is there -> air
        report.notes.append(f"{int(void.sum()):,} structure-void positions read as air")
        states[len(states)] = AIR
        blocks[void] = len(states) - 1
    palette, blocks = _palette_and_blocks(states, blocks)
    mobs = [(pos, _mob_tag(str(nbt.get("id", "")), nbt)) for pos, nbt in mob_entries if "id" in nbt]
    if mobs:
        report.notes.append(f"{len(mobs)} entities")
    return Schematic(blocks, palette, entities, entities=mobs), report


def _load_litematic(root):
    version = int(root.get("Version", 0))
    report = FileReport(f"Litematica v{version}")
    regions = root["Regions"]
    boxes = []
    for name, region in regions.items():
        pos = [int(region["Position"][k]) for k in "xyz"]
        size = [int(region["Size"][k]) for k in "xyz"]
        low = [p + (s + 1 if s < 0 else 0) for p, s in zip(pos, size)]
        boxes.append((name, region, low, [abs(s) for s in size]))
    if not boxes:
        raise ValueError("The litematic has no regions")
    low = [min(b[2][k] for b in boxes) for k in range(3)]
    high = [max(b[2][k] + b[3][k] for b in boxes) for k in range(3)]
    width, height, length = (high[k] - low[k] for k in range(3))
    palette, index = [AIR], {AIR: 0}
    luts = []
    for _name, region, _origin, _size in boxes:
        states = [_state_from_tag(tag) for tag in region["BlockStatePalette"]]
        lut = np.zeros(max(1, len(states)), dtype=np.uint32)
        for i, state in enumerate(states):
            j = index.get(state)
            if j is None:
                j = index[state] = len(palette)
                palette.append(state)
            lut[i] = j
        luts.append(lut)
    dtype = np.uint16 if len(palette) < 65536 else np.uint32
    blocks = np.zeros((height, length, width), dtype=dtype)
    entities, mobs = [], []
    for (_name, region, origin, (sx, sy, sz)), lut in zip(boxes, luts):
        lut = lut.astype(dtype)
        bits = _bits_for(len(region["BlockStatePalette"]))
        ox, oy, oz = (origin[k] - low[k] for k in range(3))
        longs = np.asarray(region["BlockStates"], dtype=np.int64)  # once, not per slice
        layers = max(1, (4 << 20) // max(1, sx * sz))  # a few layers at a time
        for y0 in range(0, sy, layers):
            n = min(layers, sy - y0)
            values = unpack_litematic(longs, bits, n * sz * sx, first=y0 * sz * sx)
            part = lut[np.minimum(values, lut.size - 1)].reshape(n, sz, sx)
            target = blocks[oy + y0:oy + y0 + n, oz:oz + sz, ox:ox + sx]
            keep = part != 0  # regions may overlap; air does not overwrite
            target[keep] = part[keep]
        for tag in region.get("TileEntities") or ():
            p = (int(tag["x"]) + ox, int(tag["y"]) + oy, int(tag["z"]) + oz)
            entities.append((p, _entity_tag(str(tag.get("id", "")), p, tag)))
        for tag in region.get("Entities") or ():
            pos = tag.get("Pos")
            if pos is not None and len(pos) == 3 and "id" in tag:
                mobs.append(((float(pos[0]) + ox, float(pos[1]) + oy, float(pos[2]) + oz),
                             _mob_tag(str(tag["id"]), tag)))
    if len(boxes) > 1:
        report.notes.append(f"{len(boxes)} regions merged into one box")
    if mobs:
        report.notes.append(f"{len(mobs)} entities")
    return Schematic(blocks, palette, [e for e in entities if e[1]["id"] != "minecraft:"],
                     entities=mobs), report


# ---- Saving ----

def save_file(schematic: Schematic, path, data_version: int) -> FileReport:
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".nbt":
        save_structure(schematic, path, data_version)
        return FileReport("Minecraft structure .nbt")
    if suffix == ".schem":
        return _save_sponge(schematic, path, data_version)
    if suffix == ".litematic":
        return _save_litematic(schematic, path, data_version)
    if suffix == ".schematic":
        return _save_legacy(schematic, path)
    raise ValueError(f"Unsupported file type: {path.suffix}")


def _relative_entities(schematic, data_version):
    from daiku.formats.block_entity_versions import for_paste
    for pos, tag in schematic.block_entities:
        data = for_paste(tag, data_version, None)  # in the format the file says it is
        if data is None:
            continue
        for key in ("x", "y", "z"):
            data.pop(key, None)
        yield pos, data


def _mob_list(schematic, id_key, data_version):
    """Entities with Pos relative to the box (Sponge v2 "Id", Litematica "id"),
    in the format of the file's version."""
    from daiku.formats.block_entity_versions import entity_for_paste
    out = nbtlib.List[nbtlib.Compound]()
    for pos, tag in schematic.entities:
        data = entity_for_paste(tag, data_version, None)
        if data is None:
            continue
        entity_id = data.pop("id", "")
        data[id_key] = nbtlib.String(str(entity_id))
        data["Pos"] = nbtlib.List[nbtlib.Double]([nbtlib.Double(v) for v in pos])
        out.append(data)
    return out


def _save_sponge(schematic, path, data_version):
    width, height, length = schematic.size
    states, values = _used_palette(schematic)
    entities = nbtlib.List[nbtlib.Compound]()
    for pos, data in _relative_entities(schematic, data_version):
        data["Pos"] = nbtlib.IntArray(list(pos))
        data["Id"] = nbtlib.String(str(data.pop("id", "")))
        entities.append(data)
    body = nbtlib.File({
        "Version": nbtlib.Int(2),
        "DataVersion": nbtlib.Int(data_version),
        "Width": _short(width), "Height": _short(height), "Length": _short(length),
        "Offset": nbtlib.IntArray([0, 0, 0]),
        "PaletteMax": nbtlib.Int(len(states)),
        "Palette": nbtlib.Compound({state_string(s): nbtlib.Int(i) for i, s in enumerate(states)}),
        "BlockData": nbtlib.ByteArray(encode_varints(values).view(np.int8)),
        "BlockEntities": entities,
        "Entities": _mob_list(schematic, "Id", data_version),
        "Metadata": nbtlib.Compound({"Name": nbtlib.String(Path(path).stem)}),
    }, gzipped=True, root_name="Schematic")
    body.save(str(path))
    return FileReport("Sponge .schem v2")


def _save_litematic(schematic, path, data_version):
    width, height, length = schematic.size
    states, values = _used_palette(schematic)
    if not states or states[0].name not in AIR_NAMES:
        states.insert(0, AIR)
        values = values + 1
    now = nbtlib.Long(int(time.time() * 1000))
    size = nbtlib.Compound({"x": nbtlib.Int(width), "y": nbtlib.Int(height), "z": nbtlib.Int(length)})
    tile_entities = nbtlib.List[nbtlib.Compound]()
    for (x, y, z), data in _relative_entities(schematic, data_version):
        data["x"], data["y"], data["z"] = nbtlib.Int(x), nbtlib.Int(y), nbtlib.Int(z)
        tile_entities.append(data)
    name = Path(path).stem
    region = nbtlib.Compound({
        "Position": nbtlib.Compound({"x": nbtlib.Int(0), "y": nbtlib.Int(0), "z": nbtlib.Int(0)}),
        "Size": size,
        "BlockStatePalette": nbtlib.List[nbtlib.Compound]([s.to_tag() for s in states]),
        "BlockStates": nbtlib.LongArray(pack_litematic(values, _bits_for(len(states)))),
        "TileEntities": tile_entities,
        "Entities": _mob_list(schematic, "id", data_version),
        "PendingBlockTicks": nbtlib.List[nbtlib.Compound](),
        "PendingFluidTicks": nbtlib.List[nbtlib.Compound](),
    })
    root = nbtlib.File({
        "MinecraftDataVersion": nbtlib.Int(data_version),
        "Version": nbtlib.Int(6),
        "SubVersion": nbtlib.Int(1),
        "Metadata": nbtlib.Compound({
            "Name": nbtlib.String(name), "Author": nbtlib.String(""),
            "Description": nbtlib.String(""),
            "RegionCount": nbtlib.Int(1),
            "TotalVolume": nbtlib.Int(width * height * length),
            "TotalBlocks": nbtlib.Int(schematic.non_air_count()),
            "TimeCreated": now, "TimeModified": now,
            "EnclosingSize": copy.deepcopy(size),
        }),
        "Regions": nbtlib.Compound({name or "Region": region}),
    }, gzipped=True)
    root.save(str(path))
    return FileReport("Litematica v6")


def _save_legacy(schematic, path):
    report = FileReport("MCEdit .schematic")
    table = flattening_table()
    if not table:
        raise ValueError("Writing .schematic needs the Minecraft 1.21.11 client jar "
                         "(set DAIKU_MINECRAFT_JAR if it is elsewhere)")
    reverse = ReverseTable(table)
    width, height, length = schematic.size
    ids = np.zeros(len(schematic.palette), dtype=np.int64)
    data = np.zeros(len(schematic.palette), dtype=np.int64)
    missing = []
    for i, state in enumerate(schematic.palette):
        found = reverse.lookup(state)
        if found is None:
            missing.append(i)
        else:
            ids[i], data[i] = found
    flat = schematic.blocks.reshape(-1)
    if missing:
        lost = int(np.isin(flat, missing).sum())
        if lost:
            names = sorted({schematic.palette[i].name.split(":")[1] for i in missing
                            if np.isin(flat, [i]).any()})
            report.notes.append(f"{lost:,} blocks newer than 1.12 became air "
                                f"({', '.join(names[:6])}{'...' if len(names) > 6 else ''})")
    block_ids, block_data = ids[flat], data[flat]
    root = nbtlib.File({
        "Width": _short(width), "Height": _short(height), "Length": _short(length),
        "Materials": nbtlib.String("Alpha"),
        "Blocks": nbtlib.ByteArray((block_ids & 0xFF).astype(np.uint8).view(np.int8)),
        "Data": nbtlib.ByteArray(block_data.astype(np.uint8).view(np.int8)),
        "Entities": nbtlib.List[nbtlib.Compound](),
        "TileEntities": nbtlib.List[nbtlib.Compound](),
    }, gzipped=True, root_name="Schematic")
    if (block_ids > 255).any():
        add = (block_ids >> 8).astype(np.uint8)
        if add.size & 1:
            add = np.concatenate((add, np.zeros(1, np.uint8)))
        root["AddBlocks"] = nbtlib.ByteArray(((add[0::2] << 4) | add[1::2]).view(np.int8))
    if schematic.block_entities:
        report.notes.append(f"{len(schematic.block_entities)} block entities (chest contents...) "
                            "not written: the old format cannot hold current data")
    if schematic.entities:
        report.notes.append(f"{len(schematic.entities)} entities not written (old format)")
    root.save(str(path))
    return report
