"""Copied regions (MCEdit's copy stack schematics): extract, transform, paste.

Blocks are a (height, length, width) = [y][z][x] numpy array of indices into
``palette``. Extracting and pasting are generators that yield (done, total)
so the editor can show MCEdit's "Copying N blocks..." progress; their result
is the generator's return value.
"""

from __future__ import annotations

import copy
import itertools
from dataclasses import dataclass, field

import nbtlib
import numpy as np

from daiku.formats.block_entity_versions import ORIGINAL, CURRENT, chunk_format, copied, for_paste
from daiku.world.chunk import BlockState

AIR = BlockState("minecraft:air")
AIR_NAMES = frozenset({"minecraft:air", "minecraft:cave_air", "minecraft:void_air"})
WATER_NAMES = frozenset({"minecraft:water", "minecraft:bubble_column"})


_mesh_keys = itertools.count(1)


@dataclass
class Schematic:
    blocks: np.ndarray  # [y][z][x] palette indices
    palette: list
    block_entities: list = field(default_factory=list)  # ((dx, dy, dz), Compound)
    origin: tuple = (0, 0, 0)  # where it was copied from
    version: int = 0  # bumped by every transform (preview caches key on it)
    name: str = ""  # the file it was imported from
    # Names the block content: copy() keeps it, every new schematic (a
    # transform included) gets a new one. The editor's preview mesh keys on it.
    mesh_key: int = field(default_factory=lambda: next(_mesh_keys))
    # Mobs, armor stands, item frames...: ((x, y, z) floats relative to the
    # low corner, tag without Pos/UUID; block_pos relative too).
    entities: list = field(default_factory=list)

    @property
    def size(self):
        """(width x, height y, length z)."""
        height, length, width = self.blocks.shape
        return width, height, length

    @property
    def volume(self) -> int:
        return int(self.blocks.size)

    def ids_named(self, names) -> np.ndarray:
        return np.array([i for i, state in enumerate(self.palette) if state.name in names], dtype=np.int64)

    def non_air_count(self) -> int:
        return int(self.blocks.size - np.isin(self.blocks, self.ids_named(AIR_NAMES)).sum())

    def copy(self) -> "Schematic":
        return Schematic(self.blocks.copy(), list(self.palette),
                         [(pos, copy.deepcopy(tag)) for pos, tag in self.block_entities],
                         self.origin, self.version, self.name, self.mesh_key,
                         [(pos, copy.deepcopy(tag)) for pos, tag in self.entities])

    def shared_copy(self) -> "Schematic":
        """A copy whose blocks are the same array, read-only: a huge import
        is not held twice (the copy list's entry and the paste tool's).
        Every change makes a new array (transform, replace), never in place."""
        blocks = self.blocks.view()
        blocks.flags.writeable = False
        return Schematic(blocks, list(self.palette),
                         [(pos, copy.deepcopy(tag)) for pos, tag in self.block_entities],
                         self.origin, self.version, self.name, self.mesh_key,
                         [(pos, copy.deepcopy(tag)) for pos, tag in self.entities])


def extract_iter(get_chunk, low, high):
    """Copy the box low..high (inclusive) into a Schematic, chunk by chunk."""
    width, height, length = (high[i] - low[i] + 1 for i in range(3))
    blocks = np.zeros((height, length, width), dtype=np.uint32)  # 0 = air
    palette = [AIR]
    index = {AIR: 0}
    entities = []
    chunk_xs = range(low[0] >> 4, (high[0] >> 4) + 1)
    chunk_zs = range(low[2] >> 4, (high[2] >> 4) + 1)
    total, done = len(chunk_xs) * len(chunk_zs), 0
    for chunk_z in chunk_zs:
        for chunk_x in chunk_xs:
            chunk = get_chunk(chunk_x, chunk_z)
            if chunk is not None:
                x0, x1 = max(low[0], chunk_x * 16), min(high[0], chunk_x * 16 + 15)
                z0, z1 = max(low[2], chunk_z * 16), min(high[2], chunk_z * 16 + 15)
                for section_y in range(low[1] >> 4, (high[1] >> 4) + 1):
                    section = chunk.read_section(section_y)
                    if section is None:
                        continue
                    indices, states = section
                    for state in states:
                        if state not in index:
                            index[state] = len(palette)
                            palette.append(state)
                    lut = np.array([index[state] for state in states], dtype=np.uint32)
                    y0, y1 = max(low[1], section_y * 16), min(high[1], section_y * 16 + 15)
                    part = indices[y0 - section_y * 16:y1 - section_y * 16 + 1,
                                   z0 - chunk_z * 16:z1 - chunk_z * 16 + 1,
                                   x0 - chunk_x * 16:x1 - chunk_x * 16 + 1]
                    blocks[y0 - low[1]:y1 - low[1] + 1, z0 - low[2]:z1 - low[2] + 1,
                           x0 - low[0]:x1 - low[0] + 1] = lut[part]
                key, release = chunk_format(chunk)
                for tag in chunk.chunk_tag.get("block_entities", ()):
                    x, y, z = (int(tag.get(axis, 0)) for axis in ("x", "y", "z"))
                    if not all(low[i] <= (x, y, z)[i] <= high[i] for i in range(3)):
                        continue
                    rel = (x - low[0], y - low[1], z - low[2])
                    if key >= CURRENT:
                        entities.append((rel, copy.deepcopy(tag)))
                        continue
                    # An older world's: brought to today's format (the original kept).
                    state = palette[int(blocks[rel[1], rel[2], rel[0]])]
                    try:
                        _state, new = copied(tag, key, release, state)
                    except (KeyError, ValueError, TypeError, IndexError):
                        new = None
                    if new is not None:
                        entities.append((rel, new))
            done += 1
            yield done, total
    return Schematic(blocks, palette, entities, tuple(low))


def paste_iter(get_chunk, schematic, dest, copy_air=True, copy_water=True, y_range=(-64, 319),
               changes=None, touched=None):
    """Write the schematic with its low corner at ``dest``. Returns
    (changes, touched chunks, skipped sections); changes are (position, old,
    new) for undo. A section that would need over 256 block states is skipped.
    Pass your own ``changes`` list and ``touched`` set to keep what was written
    if the paste stops part-way."""
    width, height, length = schematic.size
    skip = []
    if not copy_air:
        skip.extend(schematic.ids_named(AIR_NAMES).tolist())
    if not copy_water:
        skip.extend(schematic.ids_named(WATER_NAMES).tolist())
    # Per palette entry, not per block: a full-size mask of a huge copy would
    # take as much memory as its blocks.
    place = np.ones(max(len(schematic.palette), int(schematic.blocks.max(initial=0)) + 1), dtype=bool)
    place[skip] = False
    low = tuple(dest)
    high = (low[0] + width - 1, low[1] + height - 1, low[2] + length - 1)
    y_low, y_high = max(low[1], y_range[0]), min(high[1], y_range[1])
    changes = [] if changes is None else changes
    touched = set() if touched is None else touched
    skipped = 0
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
                    source = (slice(y0 - low[1], y1 - low[1] + 1), slice(z0 - low[2], z1 - low[2] + 1),
                              slice(x0 - low[0], x1 - low[0] + 1))
                    target = (slice(y0 - section_y * 16, y1 - section_y * 16 + 1),
                              slice(z0 - chunk_z * 16, z1 - chunk_z * 16 + 1),
                              slice(x0 - chunk_x * 16, x1 - chunk_x * 16 + 1))
                    part = schematic.blocks[source]
                    mask = np.zeros((16, 16, 16), dtype=bool)
                    mask[target] = place[part]
                    if not mask.any():
                        continue
                    ids = np.zeros((16, 16, 16), dtype=np.int64)
                    ids[target] = part
                    try:
                        positions, old, new, states = chunk.write_section(section_y, mask, ids, schematic.palette)
                    except NotImplementedError:
                        skipped += 1
                        continue
                    if positions.size and hasattr(changes, "record"):  # compact BulkChanges
                        touched.add(chunk)
                        changes.record(chunk_x, chunk_z, section_y, positions, old, new, states)
                    elif positions.size:
                        touched.add(chunk)
                        base =(chunk_x * 16, section_y * 16, chunk_z * 16)
                        for k, before, after in zip(positions.tolist(), old.tolist(), new.tolist()):
                            changes.append(((base[0] + (k & 15), base[1] + (k >> 8), base[2] + ((k >> 4) & 15)),
                                            states[before], states[after]))
            done += 1
            yield done, total
    for (dx, dy, dz), tag in schematic.block_entities:
        x, y, z = low[0] + dx, low[1] + dy, low[2] + dz
        if not y_range[0] <= y <= y_range[1]:
            continue
        chunk = get_chunk(x >> 4, z >> 4)
        if chunk is None:
            continue
        key, release = chunk_format(chunk)
        try:
            entity = for_paste(tag, key, release)  # in the format of the world's version
        except (KeyError, ValueError, TypeError, IndexError):
            entity = None
        if entity is not None:
            entity["x"], entity["y"], entity["z"] = nbtlib.Int(x), nbtlib.Int(y), nbtlib.Int(z)
        # An empty NBT list on disk has no element type (List[End]); rebuild
        # it as a list of compounds, dropping any entity already at this spot.
        old = chunk.chunk_tag.get("block_entities") or ()
        kept = [e for e in old if isinstance(e, nbtlib.Compound)
                and (int(e.get("x", 0)), int(e.get("y", 0)), int(e.get("z", 0))) != (x, y, z)]
        chunk.chunk_tag["block_entities"] = nbtlib.List[nbtlib.Compound](kept + ([entity] if entity else []))
        chunk.dirty = True
        touched.add(chunk)
    return changes, touched, skipped


# ---- Rotate / Roll / Flip / Mirror (MCEdit's clone transforms) ----

_DIRECTION_MAPS = {
    "rotate": {"north": "west", "west": "south", "south": "east", "east": "north"},
    "roll": {"up": "south", "south": "down", "down": "north", "north": "up"},
    "flip": {"up": "down", "down": "up"},
    "mirror_x": {"east": "west", "west": "east"},
    "mirror_z": {"north": "south", "south": "north"},
}
_DIRECTIONS = frozenset({"north", "south", "east", "west", "up", "down"})
_AXES = {"rotate": {"x": "z", "z": "x"}, "roll": {"y": "z", "z": "y"}}
_SWAPS = {
    "flip": {"half": {"top": "bottom", "bottom": "top", "upper": "lower", "lower": "upper"},
             "type": {"top": "bottom", "bottom": "top"},
             "face": {"floor": "ceiling", "ceiling": "floor"},
             "attachment": {"floor": "ceiling", "ceiling": "floor"}},
    "mirror_x": {"shape": {"inner_left": "inner_right", "inner_right": "inner_left",
                           "outer_left": "outer_right", "outer_right": "outer_left"},
                 "hinge": {"left": "right", "right": "left"},
                 "type": {"left": "right", "right": "left"}},
}
_SWAPS["mirror_z"] = _SWAPS["mirror_x"]


def _rail_shape(value, directions):
    parts = value.split("_")
    if parts[0] == "ascending" and len(parts) == 2:
        return "ascending_" + directions.get(parts[1], parts[1])
    if len(parts) != 2 or not set(parts) <= _DIRECTIONS:
        return value
    mapped = {directions.get(part, part) for part in parts}
    if mapped == {"north", "south"}:
        return "north_south"
    if mapped == {"east", "west"}:
        return "east_west"
    ns = next((d for d in mapped if d in ("north", "south")), None)
    ew = next((d for d in mapped if d in ("east", "west")), None)
    return f"{ns}_{ew}" if ns and ew else value


# Blocks whose facing may point up or down (the rest face sideways only).
_SIX_WAY = ("piston", "observer", "dispenser", "dropper", "barrel", "end_rod", "lightning_rod", "shulker_box",
            "command_block", "amethyst_cluster", "amethyst_bud", "creaking_heart")
_HORIZONTAL = ("north", "south", "east", "west")


def _valid_after(state: BlockState, new: dict, kind: str) -> dict | None:
    """Fix up or refuse states a roll or flip would make impossible (a stair
    facing up, a hopper facing up...). None keeps the block as it was."""
    name = state.name.split(":", 1)[-1]
    old = dict(state.properties)
    facing = new.get("facing")
    if "face" in old and kind == "roll":  # buttons, levers, grindstones: which way they point
        points = {"floor": "up", "ceiling": "down"}.get(old.get("face"), old.get("facing"))
        points = _DIRECTION_MAPS[kind].get(points, points)
        if points in ("up", "down"):
            new["face"] = "floor" if points == "up" else "ceiling"
            new["facing"] = old.get("facing")
        else:
            new["face"], new["facing"] = "wall", points
        return new
    if "facing" in new and facing in ("up", "down") and not name.endswith(_SIX_WAY):
        if name == "hopper" and facing == "down":
            return new
        if name.endswith("_stairs") and kind == "roll":
            # A stair is its half (up/down) plus its back (facing): turn both.
            directions = _DIRECTION_MAPS[kind]
            ends = (directions.get("up" if old.get("half") == "top" else "down"),
                    directions.get(old.get("facing"), old.get("facing")))
            vertical = [d for d in ends if d in ("up", "down")]
            horizontal = [d for d in ends if d in _HORIZONTAL]
            if len(vertical) == 1 and len(horizontal) == 1:
                new["half"] = "top" if vertical[0] == "up" else "bottom"
                new["facing"] = horizontal[0]
                return new
            return None
        return None
    if name.endswith("_stairs") and kind == "roll" and old.get("facing") in ("east", "west"):
        return None  # its half would turn sideways
    if new.get("vertical_direction") not in (None, "up", "down"):
        return None
    if new.get("shape", "").startswith("ascending_") and new["shape"][10:] not in _HORIZONTAL:
        return None  # a slope rolled to stand upright
    if new.get("axis") == "y" and name == "nether_portal":
        return None
    orientation = new.get("orientation")
    if orientation and "_" in orientation:
        front, top = orientation.split("_", 1)
        if not ((front in ("up", "down") and top in _HORIZONTAL) or (front in _HORIZONTAL and top == "up")):
            return None
    if kind == "flip" and "hanging" in new and name.endswith("lantern"):
        new["hanging"] = "false" if old.get("hanging") == "true" else "true"
    return new


def transform_state(state: BlockState, kind: str) -> BlockState:
    if not state.properties:
        return state
    directions = _DIRECTION_MAPS[kind]
    props = dict(state.properties)
    out = {}
    side_keys = [key for key in props if key in _DIRECTIONS]
    remap_sides = bool(side_keys) and {directions.get(k, k) for k in side_keys} == set(side_keys)
    for key, value in props.items():
        if key in _DIRECTIONS:
            out[directions.get(key, key) if remap_sides else key] = value
            continue
        if key in ("facing", "vertical_direction"):
            value = directions.get(value, value)
        elif key == "orientation":
            value = "_".join(directions.get(part, part) for part in value.split("_"))
        elif key == "axis":
            value = _AXES.get(kind, {}).get(value, value)
        elif key == "rotation" and value.isdigit():
            r = int(value)
            r = {"rotate": (r - 4) % 16, "mirror_x": (16 - r) % 16,
                 "mirror_z": (8 - r) % 16}.get(kind, r)
            value = str(r)
        elif key == "shape" and ("_" in value) and value.split("_")[0] in _DIRECTIONS | {"ascending"}:
            if kind != "flip":
                value = _rail_shape(value, directions)
        else:
            value = _SWAPS.get(kind, {}).get(key, {}).get(value, value)
        out[key] = value
    if kind in ("roll", "flip"):
        out = _valid_after(state, out, kind)
        if out is None:
            return state
    return BlockState(state.name, tuple(sorted(out.items())))


_TURN_MATRICES = {
    "rotate": np.array(((0, 0, 1), (0, 1, 0), (-1, 0, 0))),   # (x, y, z) -> (z, y, -x)
    "roll": np.array(((1, 0, 0), (0, 0, -1), (0, 1, 0))),     # (x, y, z) -> (x, -z, y)
    "flip": np.diag((1, -1, 1)), "mirror_x": np.diag((-1, 1, 1)), "mirror_z": np.diag((1, 1, -1)),
}
_ROLL_Z = ("rotate", "roll", "rotate", "rotate", "rotate")
_SIDEWAYS_STEPS = None


def _steps_matrix(steps):
    m = np.eye(3, dtype=int)
    for step in steps:
        m = _TURN_MATRICES[step] @ m
    return m


def turn_steps(kinds) -> list:
    """The turns to make, from the copy as it was, for the same result as
    all of ``kinds`` one after another (rotate, roll, roll_z, flip,
    mirror_x, mirror_z). Made in one go they lose nothing: two rolls one at a
    time stand a slab on its side (which cannot be, so it is left as it was)
    and then back, still the same way up; as a whole they are an upside-down
    turn, made with a flip, which turns top slabs and stair halves over."""
    global _SIDEWAYS_STEPS
    expanded = [step for kind in kinds for step in (_ROLL_Z if kind == "roll_z" else (kind,))]
    target = _steps_matrix(expanded)
    if target[1][1] != 0:  # up stays up, or turns straight down
        tail = ["flip"] if target[1][1] == -1 else []
        level = _TURN_MATRICES["flip"] @ target if tail else target
        for mirror in ([], ["mirror_x"]):
            for k in range(4):
                steps = mirror + ["rotate"] * k
                if np.array_equal(_steps_matrix(steps), level):
                    return steps + tail
    if _SIDEWAYS_STEPS is None:  # the shortest way to each of the 48 turns
        found = {np.eye(3, dtype=int).tobytes(): []}
        queue = [[]]
        while queue:
            steps = queue.pop(0)
            for step in ("rotate", "roll", "mirror_x"):
                key = _steps_matrix(steps + [step]).tobytes()
                if key not in found:
                    found[key] = steps + [step]
                    queue.append(steps + [step])
        _SIDEWAYS_STEPS = found
    return list(_SIDEWAYS_STEPS[target.astype(int).tobytes()])


def transform(schematic: Schematic, kind: str) -> Schematic:
    """A new Schematic turned by one step. rotate: 90 degrees counter-clockwise
    seen from above; roll: 90 degrees about the X axis; flip: upside down;
    mirror_x / mirror_z: east-west / north-south."""
    blocks = schematic.blocks
    width, height, length = schematic.size
    if kind == "rotate":
        new_blocks = blocks[:, :, ::-1].transpose(0, 2, 1)
        move = lambda x, y, z: (z, y, width - 1 - x)
    elif kind == "roll":
        new_blocks = blocks[:, ::-1, :].transpose(1, 0, 2)
        move = lambda x, y, z: (x, length - 1 - z, y)
    elif kind == "flip":
        new_blocks = blocks[::-1]
        move = lambda x, y, z: (x, height - 1 - y, z)
    elif kind == "mirror_x":
        new_blocks = blocks[:, :, ::-1]
        move = lambda x, y, z: (width - 1 - x, y, z)
    elif kind == "mirror_z":
        new_blocks = blocks[:, ::-1, :]
        move = lambda x, y, z: (x, y, length - 1 - z)
    else:
        raise ValueError(kind)
    palette = [transform_state(state, kind) for state in schematic.palette]
    block_entities = [(move(*pos), tag) for pos, tag in schematic.block_entities]
    entities = [_transform_entity(pos, tag, kind, (width, height, length), move)
                for pos, tag in schematic.entities]
    # Rotate and mirror only reorder the blocks: a view of the same array
    # (no copy, however big). Flip and roll are followed by update_shapes,
    # which writes, so they get an array of their own.
    new_blocks = np.array(new_blocks) if kind in ("flip", "roll") else new_blocks
    return Schematic(new_blocks, palette, block_entities, schematic.origin,
                     schematic.version + 1, schematic.name, entities=entities)


_FACING_3D = ("down", "up", "north", "south", "west", "east")  # item frames' Facing
_FACING_2D = ("south", "west", "north", "east")  # paintings' facing


def _transform_entity(pos, tag, kind, size, move):
    """An entity turned with its schematic: position, look direction, the
    wall a frame or painting hangs on, and its block position."""
    width, height, length = size
    x, y, z = pos
    new_pos = {"rotate": (z, y, width - x), "roll": (x, length - z, y), "flip": (x, height - y, z),
               "mirror_x": (width - x, y, z), "mirror_z": (x, y, length - z)}[kind]
    data = copy.deepcopy(tag)
    data.pop(ORIGINAL, None)  # turned: the kept original no longer matches
    directions = _DIRECTION_MAPS[kind]

    def turn(entity):
        rotation = entity.get("Rotation")
        if rotation is not None and len(rotation) == 2 and kind in ("rotate", "mirror_x", "mirror_z"):
            yaw = float(rotation[0])
            yaw = {"rotate": yaw - 90.0, "mirror_x": -yaw, "mirror_z": 180.0 - yaw}[kind] % 360.0
            entity["Rotation"] = nbtlib.List[nbtlib.Float]([nbtlib.Float(yaw), nbtlib.Float(float(rotation[1]))])
        for rider in entity.get("Passengers") or ():
            turn(rider)
    turn(data)
    kind_name = str(data.get("id", ""))
    for key in ("Facing", "facing"):
        if key not in data:
            continue
        table = _FACING_2D if kind_name.endswith("painting") else _FACING_3D
        value = int(data[key])
        if 0 <= value < len(table):
            turned = directions.get(table[value], table[value])
            if turned in table:
                data[key] = nbtlib.Byte(table.index(turned))
    if "block_pos" in data:
        data["block_pos"] = nbtlib.IntArray(list(move(*(int(v) for v in data["block_pos"]))))
    if all(key in data for key in ("TileX", "TileY", "TileZ")):
        moved = move(int(data["TileX"]), int(data["TileY"]), int(data["TileZ"]))
        for key, value in zip(("TileX", "TileY", "TileZ"), moved):
            data[key] = nbtlib.Int(value)
    return new_pos, data


def save_structure(schematic: Schematic, path, data_version: int) -> None:
    """Save as a Minecraft structure file (.nbt), loadable by structure blocks
    and /place template."""
    from daiku.formats.structure_nbt import write_structure
    used = np.unique(schematic.blocks)
    remap = np.zeros(int(used.max()) + 1 if used.size else 1, dtype=np.int64)
    remap[used] = np.arange(used.size)
    entities = {}
    for pos, tag in schematic.block_entities:
        data = for_paste(tag, data_version, None)  # in the format the file says it is
        if data is None:
            continue
        for key in ("x", "y", "z"):
            data.pop(key, None)
        entities[tuple(pos)] = data
    write_structure(remap[schematic.blocks], [schematic.palette[i].to_tag() for i in used.tolist()],
                    entities, path, data_version, _file_mobs(schematic, data_version))


def _file_mobs(schematic, data_version):
    """The copy's entities in the format of the file's version."""
    from daiku.formats.block_entity_versions import entity_for_paste
    out = []
    for pos, tag in schematic.entities:
        data = entity_for_paste(tag, data_version, None)
        if data is not None:
            out.append((pos, data))
    return out
