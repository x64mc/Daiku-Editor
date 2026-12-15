"""Selection filters that look at the ground, after MCEdit's stock filters
(Topsoil, smooth, floodwater, Forester) and a few simple additions.

Each works over a box (low, high inclusive) through an EditSession, so the
caller gets the changes for undo. Column scans read whole chunk sections
with numpy instead of one block at a time.
"""
from __future__ import annotations

import math
from collections import deque

import numpy as np

from daiku.editing import brush as brushes
from daiku.editing.patterns import AIR_NAMES, FLUID_NAMES
from daiku.editing.session import EditSession
from daiku.world.chunk import BlockState

MAX_COLUMNS = 1024 * 1024  # 1024 x 1024 columns

GROUND = frozenset(f"minecraft:{name}" for name in (
    "grass_block", "dirt", "coarse_dirt", "podzol", "rooted_dirt", "moss_block", "mycelium", "mud",
    "pale_moss_block"))
_SNOWY = frozenset(f"minecraft:{name}" for name in ("grass_block", "podzol", "mycelium"))
_NO_SNOW_ON = frozenset(f"minecraft:{name}" for name in (
    "ice", "packed_ice", "barrier", "blue_ice", "snow", "powder_snow", "magma_block", "honey_block",
    "soul_sand"))


def _state(text: str) -> BlockState:
    """'minecraft:oak_log[axis=y]' as a BlockState."""
    if "[" not in text:
        return BlockState(text)
    name, rest = text[:-1].split("[", 1)
    props = tuple(sorted(tuple(part.split("=", 1)) for part in rest.split(",")))
    return BlockState(name, props)


def _with(state: BlockState, **updates) -> BlockState:
    props = dict(state.properties)
    props.update(updates)
    return BlockState(state.name, tuple(sorted(props.items())))


def box_columns(low, high) -> int:
    return (high[0] - low[0] + 1) * (high[2] - low[2] + 1)


def check_size(low, high):
    if box_columns(low, high) > MAX_COLUMNS:
        raise ValueError(f"the selection is too wide for this filter (at most {MAX_COLUMNS:,} columns)")


def column_tops(session: EditSession, low, high, test) -> dict:
    """{(x, z): y} of the highest block in each column of the box (between
    low.y and high.y) for which test(state) is true. Columns of chunks that
    do not exist and columns with no such block are left out."""
    low_y, high_y = max(low[1], session.min_y), min(high[1], session.max_y)
    tops = {}
    for chunk_x in range(low[0] >> 4, (high[0] >> 4) + 1):
        for chunk_z in range(low[2] >> 4, (high[2] >> 4) + 1):
            chunk = session._chunk(chunk_x << 4, chunk_z << 4)
            if chunk is None:
                continue
            x0, x1 = max(low[0], chunk_x << 4) & 15, min(high[0], (chunk_x << 4) + 15) & 15
            z0, z1 = max(low[2], chunk_z << 4) & 15, min(high[2], (chunk_z << 4) + 15) & 15
            found = np.full((16, 16), -10_000, dtype=np.int32)  # [z][x]
            for section_y in range(high_y >> 4, (low_y >> 4) - 1, -1):
                pending = found[z0:z1 + 1, x0:x1 + 1] == -10_000
                if not pending.any():
                    break
                data = chunk.read_section(section_y)
                if data is None:
                    continue
                indices, states = data
                ok = np.array([bool(test(state)) for state in states], dtype=bool)
                hits = ok[indices]  # [y][z][x]
                y_lo = max(low_y - section_y * 16, 0)
                y_hi = min(high_y - section_y * 16, 15)
                if y_lo > y_hi:
                    continue
                window = hits[y_lo:y_hi + 1, z0:z1 + 1, x0:x1 + 1]
                any_hit = window.any(axis=0)
                top = y_hi - np.argmax(window[::-1], axis=0)  # highest hit in the window
                take = any_hit & pending
                found[z0:z1 + 1, x0:x1 + 1][take] = section_y * 16 + top[take]
            for z in range(z0, z1 + 1):
                for x in range(x0, x1 + 1):
                    y = int(found[z, x])
                    if y != -10_000:
                        tops[((chunk_x << 4) + x, (chunk_z << 4) + z)] = y
    return tops


def _is_air(state) -> bool:
    return state is not None and state.name in AIR_NAMES


def _replaceable(state) -> bool:
    """Air or a small plant: a tree or a flower may take its place."""
    return state is not None and (state.name in AIR_NAMES or (
        state.name not in FLUID_NAMES and not brushes.is_terrain(state)
        and not state.name.endswith(("_log", "_wood"))))


# ---------------------------------------------------------------- terrain

def topsoil(session: EditSession, low, high, state: BlockState, depth: int = 1) -> int:
    """MCEdit's Topsoil: the top ``depth`` ground blocks of every column
    become ``state`` (only ground: plants and trees are left alone)."""
    check_size(low, high)
    depth = max(1, int(depth))
    tops = column_tops(session, low, high, brushes.is_terrain)
    changed = 0
    for (x, z), top in tops.items():
        for y in range(top, max(low[1], top - depth + 1) - 1, -1):
            block = session.get(x, y, z)
            if block is None or not brushes.is_terrain(block):
                break
            changed += session.set(x, y, z, state)
    return changed


def smooth(session: EditSession, low, high, iterations: int = 2) -> int:
    """WorldEdit's //smooth over the whole selection (see brush.smooth)."""
    check_size(low, high)
    tops = column_tops(session, low, high, brushes.is_terrain)
    if not tops:
        return 0
    heights = list(tops.values())
    low_y = max(low[1], min(heights) - 8)
    high_y = min(high[1], max(heights) + 8)
    return brushes.smooth_grid(session, low[0], low[2], high[0] - low[0] + 1, high[2] - low[2] + 1,
                               low_y, high_y, iterations, None, tops=tops)


def flood(session: EditSession, low, high, fluid: str = "water", level: int | None = None) -> int:
    """Fill air with water (or lava) from ``level`` down, in every column,
    until the first block that is not air: lakes and seas, not caves."""
    check_size(low, high)
    source = BlockState(f"minecraft:{fluid}", (("level", "0"),))
    top_y = high[1] if level is None else min(high[1], int(level))
    tops = column_tops(session, (low[0], low[1], low[2]), (high[0], top_y, high[2]),
                       lambda state: state.name not in AIR_NAMES)
    changed = 0
    for x in range(low[0], high[0] + 1):
        for z in range(low[2], high[2] + 1):
            ground = tops.get((x, z))
            if ground is None:
                if session._chunk(x, z) is None:
                    continue
                ground = low[1] - 1
            for y in range(top_y, ground, -1):
                changed += session.set(x, y, z, source)
    return changed


def snow_cover(session: EditSession, low, high, shapes=None) -> int:
    """A layer of snow on every column's top block; grass turns snowy."""
    check_size(low, high)
    tops = column_tops(session, low, high, lambda state: state.name not in AIR_NAMES)
    snow = BlockState("minecraft:snow", (("layers", "1"),))
    changed = 0
    for (x, z), y in tops.items():
        block = session.get(x, y, z)
        if block is None or block.name in FLUID_NAMES or block.name in _NO_SNOW_ON:
            continue
        if not (block.name.endswith("_leaves") or (brushes.is_terrain(block)
                                                     and (shapes is None or shapes.get(block.name, "cube") == "cube"))):
            continue
        if not _is_air(session.get(x, y + 1, z)) or y + 1 > high[1]:
            continue
        changed += session.set(x, y + 1, z, snow)
        if block.name in _SNOWY:
            changed += session.set(x, y, z, _with(block, snowy="true"))
    return changed


# ---------------------------------------------------------------- plants

FLOWERS = ("dandelion", "poppy", "azure_bluet", "oxeye_daisy", "cornflower", "allium", "red_tulip",
           "orange_tulip", "white_tulip", "pink_tulip", "lily_of_the_valley", "blue_orchid")


def _ground_tops(session, low, high):
    return {pos: y for pos, y in column_tops(
        session, low, high, lambda state: state.name not in AIR_NAMES and _replaceable(state) is False).items()}


def scatter_plants(session: EditSession, low, high, kind: str, density: float, rng) -> int:
    """Grass and/or flowers on grass blocks with air above. kind: grass,
    flowers or mixed. density: percent of the free grass blocks."""
    check_size(low, high)
    tops = _ground_tops(session, low, high)
    changed = 0
    chance = max(0.0, min(100.0, float(density))) / 100.0
    for (x, z), y in sorted(tops.items()):
        block = session.get(x, y, z)
        if block is None or block.name not in ("minecraft:grass_block", "minecraft:moss_block"):
            continue
        if y + 1 > high[1] or not _is_air(session.get(x, y + 1, z)) or rng.random() >= chance:
            continue
        roll = rng.random()
        if kind == "flowers" or (kind == "mixed" and roll < 0.25):
            changed += session.set(x, y + 1, z, BlockState("minecraft:" + rng.choice(FLOWERS)))
        elif roll < 0.85 or y + 2 > high[1] or not _is_air(session.get(x, y + 2, z)):
            changed += session.set(x, y + 1, z, BlockState("minecraft:short_grass"))
        else:
            changed += session.set(x, y + 1, z, BlockState("minecraft:tall_grass", (("half", "lower"),)))
            changed += session.set(x, y + 2, z, BlockState("minecraft:tall_grass", (("half", "upper"),)))
    return changed


TREE_KINDS = ("oak", "birch", "spruce", "jungle", "cherry", "mixed")


def tree_blocks(kind: str, x: int, y: int, z: int, rng):
    """{(x, y, z): 'log' | 'leaves'} of one tree standing on (x, y - 1, z)."""
    blocks = {}

    def leaf(px, py, pz):
        blocks.setdefault((px, py, pz), "leaves")

    if kind == "spruce":
        height = rng.randint(7, 10)
        top = y + height - 1  # the highest log
        radii = (0, 1, 1, 2, 1, 2, 1, 2, 2, 1, 2)
        for i, py in enumerate(range(top + 1, y + 2, -1)):
            radius = radii[min(i, len(radii) - 1)]
            for dx in range(-radius, radius + 1):
                for dz in range(-radius, radius + 1):
                    if dx * dx + dz * dz <= radius * radius + (0 if radius == 2 else radius):
                        leaf(x + dx, py, z + dz)
        for py in range(y, top + 1):
            blocks[(x, py, z)] = "log"
        return blocks
    if kind == "cherry":
        height = rng.randint(4, 6)
        for py in range(y, y + height):
            blocks[(x, py, z)] = "log"
        top = y + height
        for py in range(top - 2, top + 2):
            radius = 3 if py < top else 2
            for dx in range(-radius, radius + 1):
                for dz in range(-radius, radius + 1):
                    if dx * dx + dz * dz <= radius * radius + 1 and (rng.random() > 0.15 or dx * dx + dz * dz < 4):
                        leaf(x + dx, py, z + dz)
        return blocks
    low_h, high_h = {"oak": (4, 6), "birch": (5, 7), "jungle": (6, 9)}.get(kind, (4, 6))
    height = rng.randint(low_h, high_h)
    top = y + height - 1
    for py in range(top - 2, top + 2):
        radius = 2 if py < top else 1
        for dx in range(-radius, radius + 1):
            for dz in range(-radius, radius + 1):
                corner = abs(dx) == radius and abs(dz) == radius
                if corner and (py == top + 1 or rng.random() < 0.5):
                    continue
                leaf(x + dx, py, z + dz)
    for py in range(y, top + 1):
        blocks[(x, py, z)] = "log"
    return blocks


def _leaf_distances(blocks):
    """Leaf distance (1-7) from the nearest log, as the game keeps it."""
    distance = {}
    queue = deque()
    for pos, part in blocks.items():
        if part == "log":
            distance[pos] = 0
            queue.append(pos)
    while queue:
        x, y, z = queue.popleft()
        d = distance[(x, y, z)]
        if d >= 7:
            continue
        for dx, dy, dz in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)):
            nxt = (x + dx, y + dy, z + dz)
            if blocks.get(nxt) == "leaves" and nxt not in distance:
                distance[nxt] = d + 1
                queue.append(nxt)
    return distance


def plant_trees(session: EditSession, low, high, kind: str, density: float, rng, spacing: int = 4) -> int:
    """Grow trees on the ground (grass, dirt, podzol, moss...) of the
    selection. density: percent chance per free ground column; trees keep
    ``spacing`` blocks apart. Leaves get real distances, so they behave as
    natural leaves in the game (they fall when the tree is cut down)."""
    check_size(low, high)
    tops = _ground_tops(session, low, high)
    chance = max(0.0, min(100.0, float(density))) / 100.0
    planted = []
    changed = 0
    kinds = ("oak", "birch", "spruce") if kind == "mixed" else (kind,)
    for (x, z), y in sorted(tops.items()):
        block = session.get(x, y, z)
        if block is None or block.name not in GROUND or rng.random() >= chance:
            continue
        if any(abs(x - px) < spacing and abs(z - pz) < spacing for px, pz in planted):
            continue
        species = rng.choice(kinds)
        blocks = tree_blocks(species, x, y + 1, z, rng)
        if any(by > min(high[1], session.max_y) for _bx, by, _bz in blocks):
            continue
        trunk = [pos for pos, part in blocks.items() if part == "log"]
        if not all(_replaceable(session.get(*pos)) for pos in trunk):
            continue
        planted.append((x, z))
        log = BlockState(f"minecraft:{species}_log", (("axis", "y"),))
        distances = _leaf_distances(blocks)
        if block.name in ("minecraft:grass_block", "minecraft:mycelium", "minecraft:podzol", "minecraft:moss_block"):
            changed += session.set(x, y, z, BlockState("minecraft:dirt"))
        for pos, part in blocks.items():
            if part == "log":
                changed += session.set(*pos, log)
                continue
            if not _is_air(session.get(*pos)):
                continue
            d = distances.get(pos)
            persistent = "true" if d is None else "false"
            leaves = BlockState(f"minecraft:{species}_leaves", tuple(sorted(
                (("distance", str(min(7, d or 7))), ("persistent", persistent), ("waterlogged", "false")))))
            changed += session.set(*pos, leaves)
    return changed


# ---------------------------------------------------------------- find

def find_blocks(session: EditSession, low, high, name: str, limit: int = 5000):
    """Positions of the blocks called ``name`` in the box (at most limit),
    and how many there are in all."""
    found, total = [], 0
    low_y, high_y = max(low[1], session.min_y), min(high[1], session.max_y)
    for chunk_x in range(low[0] >> 4, (high[0] >> 4) + 1):
        for chunk_z in range(low[2] >> 4, (high[2] >> 4) + 1):
            chunk = session._chunk(chunk_x << 4, chunk_z << 4)
            if chunk is None:
                continue
            for section_y in range(low_y >> 4, (high_y >> 4) + 1):
                data = chunk.read_section(section_y)
                if data is None:
                    continue
                indices, states = data
                wanted = [i for i, state in enumerate(states) if state.name == name]
                if not wanted:
                    continue
                ys, zs, xs = np.nonzero(np.isin(indices, wanted))
                wx, wy, wz = xs + (chunk_x << 4), ys + section_y * 16, zs + (chunk_z << 4)
                inside = ((wx >= low[0]) & (wx <= high[0]) & (wy >= low_y) & (wy <= high_y)
                          & (wz >= low[2]) & (wz <= high[2]))
                total += int(inside.sum())
                for px, py, pz in zip(wx[inside].tolist(), wy[inside].tolist(), wz[inside].tolist()):
                    if len(found) < limit:
                        found.append((px, py, pz))
    return found, total


def nearest_first(positions, origin):
    return sorted(positions, key=lambda p: math.dist(p, origin))
