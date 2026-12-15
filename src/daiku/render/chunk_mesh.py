"""Build a compact, culled cube mesh for a Java chunk on a worker thread."""

from __future__ import annotations

import threading
from dataclasses import dataclass

import numpy as np

from daiku.render.block_models import state_quads, tint_color
from daiku.world.chunk import PaletteContainer
from daiku.world.legacy_chunks import biome_color_name


NON_CUBES = {"air", "cave_air", "void_air"}
BIOME_GRASS = {"short_grass", "grass", "tall_grass", "fern", "large_fern"}  # "grass": before 1.20.3
TINTED_GRASS_BLOCKS = BIOME_GRASS | {"sugar_cane", "seagrass", "tall_seagrass"}
TRANSPARENT_CUBES = {"water", "bubble_column", "ice", "packed_ice", "blue_ice", "glass",
                     "tinted_glass", "slime_block", "honey_block"}


def is_see_through(block_path: str) -> bool:
    """Whole cubes you can see through (water, glass of every colour, ice...):
    they never hide the faces of the blocks behind them."""
    return block_path in TRANSPARENT_CUBES or block_path.endswith("_stained_glass")


def is_glass_like(block_path: str) -> bool:
    """See-through cubes other than water: drawn in their own pass after every
    opaque face, blended by their texture's alpha, so what is behind shows."""
    return is_see_through(block_path) and block_path not in WATER_BLOCKS


# The atlas tile of the game's missing texture (magenta and black squares).
MISSING_TEXTURE = "mcedit:missing"


def shows_missing_texture(name: str) -> bool:
    """Blocks the game's textures do not know: a mod's, or an unknown old id."""
    return not name.startswith("minecraft:") or name.startswith("minecraft:legacy_")


OPAQUE_BATCH = (255, 255, 255)
TRANSLUCENT_BATCH = "translucent"
GLASS_BATCH = "glass"
MODEL_BATCH = "model"  # stairs, plants... seen from both sides, never back-face culled


def _batches(opaque_parts, translucent_parts, glass_parts=(), model_parts=()):
    batches = {}
    if opaque_parts:
        batches[OPAQUE_BATCH] = np.concatenate(opaque_parts, axis=0).reshape(-1)
    if model_parts:
        batches[MODEL_BATCH] = np.concatenate(model_parts, axis=0).reshape(-1)
    if glass_parts:
        batches[GLASS_BATCH] = np.concatenate(glass_parts, axis=0).reshape(-1)
    if translucent_parts:
        batches[TRANSLUCENT_BATCH] = np.concatenate(translucent_parts, axis=0).reshape(-1)
    return batches


@dataclass(frozen=True)
class ChunkGeometry:
    chunk_x: int
    chunk_z: int
    batches: dict[tuple[int, int, int], np.ndarray]
    face_count: int


def _block_color(name: str) -> tuple[int, int, int]:
    block = name.partition(":")[2]
    if block in ("grass_block", "moss_block", "mossy_cobblestone") or block.endswith("_leaves"):
        return 102, 145, 73
    if block in ("water", "bubble_column") or block.endswith("_water"):
        return 67, 112, 176
    if block == "lava":
        return 226, 103, 28
    if "glass" in block or "ice" in block:
        return 148, 196, 208
    if any(part in block for part in ("flower", "tulip", "rose", "orchid", "allium", "daisy")):
        return 179, 104, 144
    if any(part in block for part in ("torch", "lantern", "candle", "fire")):
        return 238, 173, 67
    if block in ("dirt", "coarse_dirt", "rooted_dirt", "mud", "podzol"):
        return 120, 83, 54
    if "deepslate" in block or "blackstone" in block:
        return 74, 76, 82
    if "sand" in block or "sandstone" in block:
        return 204, 190, 126
    if "wood" in block or "log" in block or "stem" in block or "planks" in block:
        return 139, 105, 67
    if "ore" in block:
        return 137, 133, 123
    if block in ("snow_block", "quartz_block", "calcite", "diorite"):
        return 218, 222, 225
    if block in ("netherrack", "nether_bricks", "red_nether_bricks"):
        return 131, 63, 58
    if block in ("end_stone", "end_stone_bricks"):
        return 190, 188, 122
    if block in ("cobblestone", "mossy_cobblestone", "gravel"):
        return 111, 112, 108
    if "copper" in block:
        return 184, 112, 72
    if "wool" in block or "concrete" in block or "terracotta" in block:
        return 156, 108, 115
    return 137, 137, 133


def _is_full_cube(name: str, block_shapes=None) -> bool:
    block = name.partition(":")[2]
    return block not in NON_CUBES and (block_shapes or {}).get(name) not in ("cross", "model")


def _occludes_neighbor(name: str) -> bool:
    block = name.partition(":")[2]
    return not (block.endswith("_leaves") or is_see_through(block))


# Facing classes, after MCEdit's exposedMaterialMap: every opaque cube shares
# class 1, so faces between two opaque blocks are never built; each transparent
# cube type (water, glass, leaves...) has its own class, so water next to water
# - in this chunk or across a chunk border - has no face between them.
FACING_AIR = 0
FACING_OPAQUE = 1
_transparent_classes: dict[str, int] = {}
_transparent_lock = threading.Lock()


def facing_class(name: str, block_shapes=None) -> int:
    if not _is_full_cube(name, block_shapes):
        return FACING_AIR
    if _occludes_neighbor(name):
        return FACING_OPAQUE
    found = _transparent_classes.get(name)
    if found is None:
        with _transparent_lock:
            found = _transparent_classes.setdefault(name, min(255, len(_transparent_classes) + 2))
    return found


# How much of a chunk a mesh holds.
DETAIL_FULL = 0     # every face next to an open cell: caves and closed rooms too
# A surface tile: the cube faces that can be seen from outside the ground, with
# every model (stairs, fences...) as a whole cube, no plants and nothing under
# water. What floats (an aircraft, a ship's flared hull) has its own underside
# and the ground under it, as in a full mesh; a tree's leaves hang down to the
# ground (LEAF_REACH), so a tree is one solid body.
DETAIL_SURFACE = 1
DETAIL_OUTSIDE = 2  # only what can be seen from outside the ground (a trial: DAIKU_OUTSIDE_FACES)

OUTSIDE_STEPS = 32  # how far into a cave or a building an outside mesh follows the open cells
OUTSIDE_BELOW = 8   # blocks under a chunk's lowest open ground where a neighbour's cave still counts
OUTSIDE_ROW = 12    # of the 16 cells along a chunk's side: this many open ones make a row "wide open"
OUTSIDE_CHUNKS = 6  # how many chunks away the open sky is looked for through wide open rows
LEAF_REACH = 10     # a surface tile's leaves hang this far down to the ground: a tree is one solid body

# The cells of each neighbour in a padded chunk [y, z, x], and the chunk's own cells next to them.
_RING = {"east": (slice(1, 17), 17), "west": (slice(1, 17), 0),
         "south": (17, slice(1, 17)), "north": (0, slice(1, 17))}
_RIM = {"east": (slice(1, 17), 16), "west": (slice(1, 17), 1),
        "south": (16, slice(1, 17)), "north": (1, slice(1, 17))}


def seen_from_outside(padded: np.ndarray, ring_from=None, no_chunk=()) -> np.ndarray:
    """The cells of a chunk that can be seen from outside the ground, as a mask
    of `padded`: facing classes [y, z, x] with one cell of each neighbour around
    them and one layer under and over them.

    Anything but an opaque cube is open. An open cell is seen when nothing
    opaque is above it, or when it is within OUTSIDE_STEPS steps of such a cell
    through open cells (under an overhang, in a cave mouth, behind a door or a
    window). Only the chunk and the touching columns of its neighbours are
    known here, so a hollow that comes in from inside a neighbour counts as
    seen where it crosses the border no lower than OUTSIDE_BELOW blocks under
    this chunk's lowest open ground; deeper ones are left out.

    `ring_from` gives, for a side, a lower layer of `padded` from which that
    neighbour's open cells count as seen (the caller knows the sky comes down
    that far over there). The sides in `no_chunk` have no chunk: the edge of
    the world shows only as far down as the hollows do, not to the bottom."""
    open_cells = padded != FACING_OPAQUE
    open_cells[0] = False  # nothing is seen from under the world
    layers = open_cells.reshape(len(open_cells), -1)
    top = int(np.flatnonzero(~layers.all(axis=1))[-1]) + 2  # from here up every cell is open sky
    # The four corner columns belong to no neighbour that was read.
    corners = ((0, 0, 17, 17), (0, 17, 0, 17))
    open_cells[:, corners[0], corners[1]] = False
    reached = np.ones(open_cells.shape, dtype=bool)
    reached[:, corners[0], corners[1]] = False
    reached[:top] = np.logical_and.accumulate(open_cells[top - 1::-1], axis=0)[::-1]
    own = reached[:top, 1:17, 1:17].reshape(top, -1).any(axis=1)
    lowest = int(own.argmax()) if own.any() else top  # this chunk's lowest ground under the sky
    first = max(1, lowest - OUTSIDE_BELOW)
    for side, (zs, xs) in _RING.items():
        start = first
        if side in no_chunk:
            open_cells[:first, zs, xs] = False
            reached[:first, zs, xs] = False
        elif ring_from and ring_from.get(side) is not None:
            start = max(1, min(first, int(ring_from[side])))
        if start < top:
            reached[start:top, zs, xs] |= open_cells[start:top, zs, xs]
    started = np.flatnonzero(reached[:top].reshape(top, -1).any(axis=1))
    base = max(0, int(started[0]) - OUTSIDE_STEPS) if len(started) else top  # no step goes deeper
    seen, passable = reached[base:top], open_cells[base:top]
    for _ in range(OUTSIDE_STEPS):
        grown = seen.copy()
        grown[1:] |= seen[:-1]
        grown[:-1] |= seen[1:]
        grown[:, 1:] |= seen[:, :-1]
        grown[:, :-1] |= seen[:, 1:]
        grown[:, :, 1:] |= seen[:, :, :-1]
        grown[:, :, :-1] |= seen[:, :, 1:]
        grown &= passable
        if np.array_equal(grown, seen):
            break
        seen[...] = grown
    return reached


def _closes_surface(name: str, block_shapes=None) -> bool:
    """What the outside of a surface tile stops at: opaque cubes, models (a
    tile draws them as whole cubes), water (nothing under it is shown) and
    leaves (a tree is one solid body). Glass and ice are looked through."""
    if (block_shapes or {}).get(name) == "model":
        return True
    if not _is_full_cube(name, block_shapes):
        return False
    path = name.partition(":")[2]
    return _occludes_neighbor(name) or path in WATER_BLOCKS or path.endswith("_leaves")


def _surface_classes() -> tuple[list[int], list[int]]:
    """The facing classes of (water, leaves) met so far."""
    with _transparent_lock:
        known = tuple(_transparent_classes.items())
    water = [value for name, value in known if name.partition(":")[2] in WATER_BLOCKS]
    leaves = [value for name, value in known if name.endswith("_leaves")]
    return water, leaves


def _hang_leaves(padded: np.ndarray, grid: np.ndarray, leaf_classes) -> None:
    """Surface tiles: fill the air under leaves with those leaves, down to the
    ground, where it is no more than LEAF_REACH blocks. A tree is then one
    solid body, which takes a fraction of the faces of its trunk, the underside
    of its leaves and the ground in their shade. Leaves higher up than that
    (on something that floats) stay where they are.

    `padded` [y, z, x] holds facing classes with the neighbours' cells around
    the chunk's, `grid` the chunk's own block ids; both are changed in place."""
    if not leaf_classes:
        return
    leaves = np.isin(padded, leaf_classes)
    rows = np.flatnonzero(leaves.reshape(len(padded), -1).any(axis=1))
    if not len(rows):
        return
    # Only the layers with leaves and those within reach under them are looked at.
    first, last = max(0, int(rows[0]) - LEAF_REACH - 1), int(rows[-1]) + 1
    part, leaves = padded[first:last], leaves[first:last]
    count = len(part)
    air = part == FACING_AIR
    levels = np.arange(count, dtype=np.intp)[:, None, None]
    above = np.minimum.accumulate(np.where(air, count, levels)[::-1], axis=0)[::-1]  # the next block up
    below = np.maximum.accumulate(np.where(air, -1, levels), axis=0)                 # the next block down
    source = np.minimum(above, count - 1)
    fill = (air & (above < count) & (below >= 0) & (above - below - 1 <= LEAF_REACH)
            & np.take_along_axis(leaves, source, axis=0))
    if not fill.any():
        return
    cells = np.nonzero(fill)
    sources = source[cells]
    part[cells] = part[sources, cells[1], cells[2]]
    own = (cells[1] >= 1) & (cells[1] <= 16) & (cells[2] >= 1) & (cells[2] <= 16)
    ys, zs, xs = cells[0][own] + first - 1, cells[1][own] - 1, cells[2][own] - 1  # as grid's
    inside = (ys >= 0) & (ys < len(grid))
    ys, zs, xs = ys[inside], zs[inside], xs[inside]
    grid[ys, zs, xs] = grid[np.clip(sources[own][inside] + first - 1, 0, len(grid) - 1), zs, xs]


def _outside_of_surface(flood: np.ndarray, min_y: int, no_chunk, look_further=None) -> np.ndarray:
    """seen_from_outside for a surface tile. `flood` is the padded chunk with
    everything the outside stops at as an opaque cube.

    A chunk that lies wholly under something that floats (a ship in the air)
    has no open ground of its own to start from, so the air under it is left
    unseen. Where that air is wide open at a side of the chunk (at least two
    rows of OUTSIDE_ROW cells, which a cave seldom is), `look_further` is
    asked: it gets {side: (lowest, highest y of those rows)} and answers with
    {side: the level the sky comes down to in that direction}. The air of
    those sides then counts as outside from that level up."""
    seen = seen_from_outside(flood, None, no_chunk)
    if look_further is None:
        return seen
    open_cells = flood[1:-1] != FACING_OPAQUE
    unseen = {}
    for side, ring in _RING.items():
        if side in no_chunk:
            continue
        rim = _RIM[side]
        gap = open_cells[:, rim[0], rim[1]] & open_cells[:, ring[0], ring[1]] & ~seen[1:-1, rim[0], rim[1]]
        rows = np.flatnonzero(gap.sum(axis=1) >= OUTSIDE_ROW)
        if len(rows) >= 2:
            unseen[side] = (min_y + int(rows[0]), min_y + int(rows[-1]))
    levels = look_further(unseen) if unseen else None
    if not levels:
        return seen
    ring_from = {side: int(level) - min_y + 1 - OUTSIDE_BELOW for side, level in levels.items()}
    return seen_from_outside(flood, ring_from, no_chunk)


def _border_is_open(closed: np.ndarray, edge, edge_min_y: int, other, other_min_y: int,
                    low: int, high: int) -> bool:
    """Whether the border between two chunks is wide open (a row of at least
    OUTSIDE_ROW cells that are air on both sides) somewhere from y `low` to
    `high`: `edge` and `other` are their touching columns [y, i] of facing
    classes (`other` None: no chunk there, all air), `closed` says which classes
    stop the air."""
    if high < low:
        return False
    both = np.ones((high + 1 - low, 16), dtype=bool)  # above and below what a column holds: air
    for column, column_min_y in ((edge, edge_min_y), (other, other_min_y)):
        if column is None:
            continue
        first, last = max(low, column_min_y), min(high + 1, column_min_y + len(column))
        if first < last:
            both[first - low:last - low] &= ~closed[column[first - column_min_y:last - column_min_y]]
    return bool((both.sum(axis=1) >= OUTSIDE_ROW).any())


def _only_air(chunk, section_y, container) -> bool:
    """Whether a section is nothing but air, as most sections of a tall world
    are: one palette entry, which is seen without unpacking anything."""
    if section_y in chunk._palette_cache:
        return False  # (edited, or an older format's: read as it is now)
    palette = container.get("palette", container.get("Palette"))
    return (palette is not None and len(palette) == 1
            and str(palette[0].get("Name", "minecraft:air")).partition(":")[2] in NON_CUBES)


def _section_indices(chunk, section_y, container) -> tuple[list, np.ndarray]:
    """Palette and [y, z, x] palette indices; reuses the chunk's edit cache so
    unsaved edits are what gets drawn."""
    palette = chunk._palette_cache.get(section_y)
    if palette is None:
        palette = PaletteContainer(container)
    return palette.palette, np.asarray(palette.indices, dtype=np.uint16).reshape((16, 16, 16))


def chunk_facing_edges(chunk, block_shapes=None):
    """The facing class of the outermost block column on each side of a chunk.

    MCEdit pads a chunk with one block from each neighbour before testing faces
    (getAreaBlocks); a neighbour only needs to contribute these four slices, so
    they are computed once per chunk and cached. Returns (min_y, {side: [y, i]},
    sky_level): the slices go from min_y up to the highest block of the four
    (over them is air), and sky_level is the lowest y at which one of the chunk's columns
    has open sky over it (the lowest point of its ground, for a surface tile:
    see _closes_surface).
    """
    if chunk is None:
        return None
    if not chunk._sections_by_y:
        empty = np.zeros((0, 16), dtype=np.uint8)
        return 0, {"east": empty, "west": empty, "north": empty, "south": empty}, 0
    min_section = min(chunk._sections_by_y)
    max_section = max(chunk._sections_by_y)
    height = (max_section - min_section + 1) * 16
    edges = {side: np.zeros((height, 16), dtype=np.uint8)
             for side in ("east", "west", "north", "south")}
    sky_level = None
    covered = np.zeros((16, 16), dtype=bool)  # the columns whose top was found in a higher section
    for section_y in sorted(chunk._sections_by_y, reverse=True):
        section = chunk._sections_by_y[section_y]
        container = section.get("block_states", section.get("BlockStates"))
        if container is None or _only_air(chunk, section_y, container):
            continue
        palette, indices = _section_indices(chunk, section_y, container)
        names = [str(entry.get("Name", "minecraft:air")) for entry in palette]
        lut = np.fromiter((facing_class(name, block_shapes) for name in names),
                          dtype=np.uint8, count=len(names))
        start = (section_y - min_section) * 16
        rows = slice(start, start + 16)
        edges["east"][rows] = lut[indices[:, :, 15]]
        edges["west"][rows] = lut[indices[:, :, 0]]
        edges["south"][rows] = lut[indices[:, 15, :]]
        edges["north"][rows] = lut[indices[:, 0, :]]
        if covered.all():
            continue
        closes = np.fromiter((_closes_surface(name, block_shapes) for name in names),
                             dtype=bool, count=len(names))
        if not closes.any():
            continue
        closed = closes[indices]  # [y, z, x]
        found = closed.any(axis=0) & ~covered
        if found.any():
            tops = 15 - np.argmax(closed[::-1], axis=0)
            level = section_y * 16 + int(tops[found].min()) + 1
            sky_level = level if sky_level is None else min(sky_level, level)
            covered |= found
    if sky_level is None or not covered.all():
        sky_level = min_section * 16  # a column with nothing in it
    # Most of a tall world is the air over the ground: the rows over the highest
    # block of the four sides are left out (these are kept for thousands of chunks).
    used = max([1] + [int(np.flatnonzero(edge.any(axis=1))[-1]) + 1 for edge in edges.values() if edge.any()])
    if used < height:
        edges = {side: edge[:used].copy() for side, edge in edges.items()}
    return min_section * 16, edges, sky_level


_OPPOSITE = {"east": "west", "west": "east", "north": "south", "south": "north"}
_NEIGHBOR_OFFSETS = {"east": (1, 0), "west": (-1, 0), "north": (0, -1), "south": (0, 1)}


def load_chunk_geometry(world, dimension, chunk_x: int, chunk_z: int,
                        block_textures=None, texture_regions=None, white_uv=None,
                        block_shapes=None, biome_colors=None, grass_colormap=None,
                        block_tints=None, foliage_colormap=None, block_models=None, detail=DETAIL_FULL):
    """Open a chunk and its neighbours' edges and build its geometry; `detail`
    is one of DETAIL_FULL, DETAIL_SURFACE, DETAIL_OUTSIDE.

    Runs in the editor's thread pool and in mesh worker processes alike.
    """
    chunk = world.open_chunk(chunk_x, chunk_z, dimension)
    if chunk is None:
        return None
    detail = int(detail)
    neighbor_occlusion = {}
    # Each side needs only the facing classes of the neighbour's touching
    # column; those slices are cached per chunk, so a neighbour is parsed
    # at most once for all four chunks around it.
    boundary_cache = world._render_boundary_cache

    def get_edges(cx, cz, known_chunk=None):
        # Entries carry the region record they were read from: an edit
        # saved while this job ran replaces the record, so a slice of the
        # old chunk stored afterwards is never used again.
        boundary_key = (dimension, cx, cz)
        with world._regions_lock:
            record = world._chunk_record(cx, cz, dimension)
            entry = boundary_cache.get(boundary_key)
            if entry is not None and entry[0] is record:
                boundary_cache.move_to_end(boundary_key)
                return entry[1]
        edge_chunk = known_chunk or world.open_chunk(cx, cz, dimension)
        data = chunk_facing_edges(edge_chunk, block_shapes)
        if edge_chunk is not None and edge_chunk.dirty:
            return data  # mid-edit: not the saved record's slice
        with world._regions_lock:
            boundary_cache[boundary_key] = (record, data)
            while len(boundary_cache) > world._render_boundary_cache_limit:
                boundary_cache.popitem(last=False)
        return data

    get_edges(chunk_x, chunk_z, chunk)
    for face_name, (dx, dz) in _NEIGHBOR_OFFSETS.items():
        neighbor_data = get_edges(chunk_x + dx, chunk_z + dz)
        if neighbor_data is not None:
            neighbor_occlusion[face_name] = (neighbor_data[0], neighbor_data[1][_OPPOSITE[face_name]])

    def look_further(unseen):
        """For a surface tile under something that floats (see
        _outside_of_surface): {side: the level the open sky comes down to in
        that direction}, looking up to OUTSIDE_CHUNKS chunks along a straight
        line for as long as the borders between them are wide open at the
        unseen levels. A side where it does not come down to them is left out."""
        water, leaves = _surface_classes()
        closed = np.zeros(256, dtype=bool)
        closed[[FACING_OPAQUE, *water, *leaves]] = True
        found = {}
        for side, (low, high) in unseen.items():
            dx, dz = _NEIGHBOR_OFFSETS[side]
            before = None
            for distance in range(1, OUTSIDE_CHUNKS + 1):
                if before is not None and not _border_is_open(closed, before[1][side], before[0],
                                                              None, 0, low, high):
                    break  # (checked before the next chunk is read at all)
                here = get_edges(chunk_x + dx * distance, chunk_z + dz * distance)
                if here is None:
                    found[side] = low  # the edge of the world: all air
                    break
                if before is not None and not _border_is_open(closed, before[1][side], before[0],
                                                              here[1][_OPPOSITE[side]], here[0], low, high):
                    break
                if here[2] <= high:
                    found[side] = here[2]
                    break
                before = here
        return found

    if detail != DETAIL_SURFACE:
        look_further = None
        # 1.12 and older: fences, panes, walls, stairs... drawn as the game
        # works them out from their neighbours (not stored in those worlds).
        # A surface tile draws them as whole cubes, whatever their shape.
        from daiku.render.legacy_shapes import shaped_view
        chunk = shaped_view(chunk, lambda dx, dz: world.open_chunk(chunk_x + dx, chunk_z + dz, dimension),
                            block_shapes)
    return build_chunk_geometry(chunk, block_textures, texture_regions, white_uv,
                                block_shapes, biome_colors, grass_colormap,
                                block_tints, foliage_colormap, block_models, detail,
                                neighbor_occlusion, look_further)


def chunk_vertices(geometry):
    """(vertices, ends) or None if empty. Vertices are interleaved float32
    [x y z u v r g b] quads in four runs, and ends holds where each one stops:
    cube faces (may be back-face culled), models and plants (two-sided),
    glass and ice, water. Glass and water are drawn after every chunk's
    opaque faces."""
    if geometry is None or not geometry.batches:
        return None
    runs = [geometry.batches.get(key) for key in (OPAQUE_BATCH, MODEL_BATCH, GLASS_BATCH, TRANSLUCENT_BATCH)]
    parts = [np.asarray(part, dtype=np.float32).reshape((-1, 8)) for part in runs if part is not None]
    vertices = np.concatenate(parts) if len(parts) > 1 else parts[0].copy()
    vertices[:, 5:8] *= (1.0 / 255.0)
    ends, total = [], 0
    for run in runs:
        total += 0 if run is None else len(run) // 8
        ends.append(total)
    return np.ascontiguousarray(vertices), tuple(ends)


def _biome_grass_tint(chunk, x, y, z, biome_colors, grass_colormap):
    biome_name = biome_color_name(chunk.get_biome(x % 16, y, z % 16))
    biome = (biome_colors or {}).get(biome_name, (biome_colors or {}).get("minecraft:plains", {}))
    override = biome.get("grass_color")
    if override is not None:
        return ((int(override) >> 16) & 255, (int(override) >> 8) & 255, int(override) & 255)
    if grass_colormap is None:
        return 128, 178, 56
    temperature = min(1.0, max(0.0, biome.get("temperature", 0.5) - (y - 64) * 0.00166675))
    humidity = min(1.0, max(0.0, biome.get("downfall", 0.5))) * temperature
    color = tuple(int(channel) for channel in grass_colormap[
        int((1.0 - temperature) * 255), int((1.0 - humidity) * 255)])
    if biome.get("grass_color_modifier") == "dark_forest":
        return tuple(((channel & 0xFE) + dark) // 2
                     for channel, dark in zip(color, (0x28, 0x34, 0x0A)))
    return color


WATER_BLOCKS = {"water", "bubble_column"}
DEFAULT_WATER_COLOR = 0x3F76E4  # plains and most biomes


def _biome_water_tint(chunk, x, y, z, biome_colors):
    biome_name = biome_color_name(chunk.get_biome(x % 16, y, z % 16))
    biome = (biome_colors or {}).get(biome_name, {})
    value = biome.get("water_color")
    value = DEFAULT_WATER_COLOR if value is None else int(value)
    return (value >> 16) & 255, (value >> 8) & 255, value & 255


def _biome_tint(kind, chunk, x, y, z, biome_colors, grass_colormap, foliage_colormap, block_path):
    if kind == "water":
        return _biome_water_tint(chunk, x, y, z, biome_colors)
    if kind == "foliage":
        return _biome_foliage_tint(chunk, x, y, z, biome_colors, foliage_colormap, block_path)
    return _biome_grass_tint(chunk, x, y, z, biome_colors, grass_colormap)


def _biome_foliage_tint(chunk, x, y, z, biome_colors, foliage_colormap, block_path):
    if block_path.startswith("spruce_") and block_path.endswith("_leaves"):
        return 97, 153, 97
    if block_path.startswith("birch_") and block_path.endswith("_leaves"):
        return 128, 167, 85
    biome_name = biome_color_name(chunk.get_biome(x % 16, y, z % 16))
    biome = (biome_colors or {}).get(biome_name, (biome_colors or {}).get("minecraft:plains", {}))
    override = biome.get("foliage_color")
    if override is not None:
        return ((int(override) >> 16) & 255, (int(override) >> 8) & 255, int(override) & 255)
    if foliage_colormap is None:
        return 90, 150, 50
    temperature = min(1.0, max(0.0, biome.get("temperature", 0.5) - (y - 64) * 0.00166675))
    humidity = min(1.0, max(0.0, biome.get("downfall", 0.5))) * temperature
    return tuple(int(channel) for channel in foliage_colormap[
        int((1.0 - temperature) * 255), int((1.0 - humidity) * 255)])


def build_chunk_geometry(chunk, block_textures=None, texture_regions=None, white_uv=None,
                         block_shapes=None, biome_colors=None, grass_colormap=None,
                         block_tints=None, foliage_colormap=None, block_models=None,
                         detail=DETAIL_FULL, neighbor_occlusion=None, look_further=None) -> ChunkGeometry:
    """Convert section palettes into exposed cube faces without touching OpenGL.

    `neighbor_occlusion` is {side: (min_y, the neighbour's touching column of
    facing classes [y, i])}, see chunk_facing_edges; `look_further` (see
    _outside_of_surface) only serves a surface tile."""
    if not chunk._sections_by_y:
        return ChunkGeometry(chunk.chunk_x, chunk.chunk_z, {}, 0)
    surface_only = detail == DETAIL_SURFACE
    seen = None  # but for DETAIL_FULL: the padded cells that can be seen from outside the ground

    min_section = min(chunk._sections_by_y)
    max_section = max(chunk._sections_by_y)
    min_y = min_section * 16
    height = (max_section - min_section + 1) * 16
    palette_ids: dict[str, int] = {}
    colors: dict[int, tuple[int, int, int]] = {0: (0, 0, 0)}
    block_names: dict[int, str] = {0: ""}
    grid = np.zeros((height, 16, 16), dtype=np.uint16)
    facing = np.zeros((height, 16, 16), dtype=np.uint8)
    cross_instances = []
    model_instances = {}  # (name, properties) -> [y, z, x] arrays

    for section_y, section in chunk._sections_by_y.items():
        container = section.get("block_states", section.get("BlockStates"))
        if container is None or _only_air(chunk, section_y, container):
            continue
        palette_entries, section_array = _section_indices(chunk, section_y, container)
        category_map = []
        facing_map = []
        for palette_index, entry in enumerate(palette_entries):
            name = str(entry.get("Name", "minecraft:air"))
            shape = (block_shapes or {}).get(name)
            # A surface tile draws a model as a whole cube, so there it hides its neighbours' faces.
            facing_map.append(FACING_OPAQUE if surface_only and shape == "model"
                              else facing_class(name, block_shapes))
            if shape == "model" and not surface_only and block_models:
                category_map.append(0)
                found = np.argwhere(section_array == palette_index)
                if len(found):
                    found[:, 0] += (section_y - min_section) * 16
                    props = tuple(sorted((str(k), str(v)) for k, v in entry.get("Properties", {}).items()))
                    model_instances.setdefault((name, props), []).append(found)
                continue
            if not _is_full_cube(name, block_shapes) and shape != "model":
                category_map.append(0)
                if shape == "cross" and not surface_only:
                    positions = np.argwhere(section_array == palette_index)
                    for y_index, z, x in positions:
                        cross_instances.append((chunk.chunk_x * 16 + int(x),
                                                section_y * 16 + int(y_index),
                                                chunk.chunk_z * 16 + int(z), name))
                continue
            if name not in palette_ids:
                palette_id = len(palette_ids) + 1
                palette_ids[name] = palette_id
                colors[palette_id] = _block_color(name)
                block_names[palette_id] = name
            category_map.append(palette_ids[name])
        start = (section_y - min_section) * 16
        grid[start:start + 16] = np.take(np.asarray(category_map, dtype=np.uint16), section_array)
        facing[start:start + 16] = np.take(np.asarray(facing_map, dtype=np.uint8), section_array)

    face_masks = []
    # MCEdit's getAreaBlocks/getFacingBlockIndices: pad the chunk with one
    # block of each neighbour (from cached edge slices), then a face is
    # exposed where the facing class changes. Faces against an opaque
    # neighbour are dropped as well. Axes are [y, z, x]; a missing
    # neighbour pads with air, like MCEdit's ZeroChunk.
    padded = np.zeros((height + 2, 18, 18), dtype=np.uint8)
    padded[1:-1, 1:17, 1:17] = facing
    neighbor_occlusion = neighbor_occlusion or {}
    no_chunk = set(_RING)
    for side, target in _RING.items():
        source = neighbor_occlusion.get(side)
        if source is None:
            continue
        neighbor_min_y, neighbor_edge = int(source[0]), source[1]
        if len(neighbor_edge):
            no_chunk.discard(side)
        start = max(min_y, neighbor_min_y)
        end = min(min_y + height, neighbor_min_y + len(neighbor_edge))
        if start < end:
            padded[1 + start - min_y:1 + end - min_y, target[0], target[1]] = \
                neighbor_edge[start - neighbor_min_y:end - neighbor_min_y]
    if surface_only:
        water_classes, leaf_classes = _surface_classes()
        _hang_leaves(padded, grid, leaf_classes)
        flood = np.where(np.isin(padded, water_classes + leaf_classes), np.uint8(FACING_OPAQUE), padded)
        seen = _outside_of_surface(flood, min_y, no_chunk, look_further)
    elif detail == DETAIL_OUTSIDE:
        seen = seen_from_outside(padded)
    # The layers of the chunk that can have a face: all of them, or only those
    # next to a cell that is seen (the ground far under the surface is not).
    first_layer, last_layer = 0, height
    if seen is not None:
        layers = np.flatnonzero(seen.reshape(len(seen), -1).any(axis=1))
        first_layer = max(0, int(layers[0]) - 2) if len(layers) else 0
        last_layer = min(height, int(layers[-1]) + 1) if len(layers) else 0
    near = padded[first_layer:last_layer + 2]
    near_grid = grid[first_layer:last_layer]
    solid = near_grid != 0
    center = near[1:-1, 1:17, 1:17]
    inner, low, high = slice(1, -1), slice(0, 16), slice(2, 18)
    for face_name, beside in (("east", (inner, slice(1, 17), high)),
                              ("west", (inner, slice(1, 17), low)),
                              ("south", (inner, high, slice(1, 17))),
                              ("north", (inner, low, slice(1, 17))),
                              ("top", (slice(2, None), slice(1, 17), slice(1, 17))),
                              ("bottom", (slice(0, -2), slice(1, 17), slice(1, 17)))):
        neighbor = near[beside]
        face_mask = solid & (center != neighbor) & (neighbor != FACING_OPAQUE)
        if seen is not None:
            face_mask &= seen[first_layer:last_layer + 2][beside]  # a face into a closed hollow is left out
        face_masks.append((face_name, face_mask))

    batch_parts = []
    face_count = 0
    shade = {"top": 1.0, "south": 0.82, "west": 0.76, "north": 0.66,
             "east": 0.72, "bottom": 0.5}
    face_offsets = {
        "east": ((1,0,0),(1,0,1),(1,1,1),(1,1,0)),
        "west": ((0,0,1),(0,0,0),(0,1,0),(0,1,1)),
        "south": ((1,0,1),(0,0,1),(0,1,1),(1,1,1)),
        "north": ((0,0,0),(1,0,0),(1,1,0),(0,1,0)),
        "top": ((0,1,0),(1,1,0),(1,1,1),(0,1,1)),
        "bottom": ((0,0,1),(1,0,1),(1,0,0),(0,0,0)),
    }
    face_uvs = np.asarray(((0,0),(1,0),(1,1),(0,1)), dtype=np.float32)
    translucent_parts = []
    glass_parts = []
    model_parts = []
    missing_uv = (texture_regions or {}).get(MISSING_TEXTURE)

    def face_region(block_name, face_name):
        """The atlas area of a face's texture; the missing texture for a mod's block."""
        texture = (block_textures or {}).get(block_name, {}).get(face_name)
        region = (texture_regions or {}).get(texture) if texture else None
        if region is None and missing_uv is not None and shows_missing_texture(block_name):
            return missing_uv
        return region

    def emit_quads(origins, face_name, uv_region, color, target=None):
        target = batch_parts if target is None else target
        count = len(origins)
        if not count:
            return
        u0, v0, u1, v1 = uv_region or (white_uv or (0.0, 0.0, 1.0, 1.0))
        offsets = np.asarray(face_offsets[face_name], dtype=np.float32)
        positions = origins[:, None, :] + offsets[None, :, :]
        uvs = np.empty((4, 2), dtype=np.float32)
        uvs[:, 0] = u0 + (u1 - u0) * face_uvs[:, 0]
        uvs[:, 1] = v0 + (v1 - v0) * face_uvs[:, 1]
        uvs = np.broadcast_to(uvs, (count, 4, 2))
        if isinstance(color, np.ndarray) and color.ndim == 2:  # one colour per quad
            colors_array = np.broadcast_to(color.astype(np.float32)[:, None, :], (count, 4, 3))
        else:
            colors_array = np.broadcast_to(np.asarray(color, dtype=np.float32), (count, 4, 3))
        target.append(np.concatenate((positions, uvs, colors_array), axis=2).reshape(-1, 8))

    def tint_kind_for(block_name, block_path, face_name):
        if block_path in WATER_BLOCKS:
            return "water"
        kind = (block_tints or {}).get(block_name, {}).get(face_name)
        if block_path == "grass_block" and face_name == "top":
            return "grass"
        if block_path.endswith("_leaves") and kind is None:
            return "foliage"
        if kind is None and block_path in TINTED_GRASS_BLOCKS:
            return "grass"
        return kind if kind in ("grass", "foliage", "water") else None

    def biome_colors_for(kind, block_path, world_x, world_y, world_z, light):
        """Per-quad biome tint as an (n, 3) array; biomes vary per 4x4x4 cell,
        so one lookup serves every block of a cell."""
        cache = {}
        out = np.empty((len(world_x), 3), dtype=np.float32)
        for i, (x, y, z) in enumerate(zip(world_x.tolist(), world_y.tolist(), world_z.tolist())):
            cell = (x >> 2, y >> 2, z >> 2)
            color = cache.get(cell)
            if color is None:
                color = cache[cell] = _biome_tint(kind, chunk, x, y, z, biome_colors,
                                                  grass_colormap, foliage_colormap, block_path)
            out[i] = color
        out *= light
        return out

    for face_name, face_mask in face_masks:
        positions = np.argwhere(face_mask)
        if not len(positions):
            continue
        categories = near_grid[face_mask]
        for category in np.unique(categories):
            selected = positions[categories == category]
            category = int(category)
            block_name = block_names[category]
            uv_region = face_region(block_name, face_name)
            block_path = block_name.partition(":")[2]
            tint_kind = tint_kind_for(block_name, block_path, face_name)
            origins = np.column_stack((selected[:, 2] + chunk.chunk_x * 16,
                                       selected[:, 0] + (min_y + first_layer),
                                       selected[:, 1] + chunk.chunk_z * 16)).astype(np.int64)
            if tint_kind is not None:
                color = biome_colors_for(tint_kind, block_path, origins[:, 0], origins[:, 1],
                                         origins[:, 2], shade[face_name])
            elif uv_region:
                light = int(255 * shade[face_name])
                color = (light, light, light)
            else:
                color = tuple(int(channel * shade[face_name]) for channel in colors[category])
            # Water and glass are drawn after all opaque faces, so what is
            # behind them is already there to show through. A surface tile
            # keeps water opaque: it has no sea floor under it.
            target = (translucent_parts if block_path in WATER_BLOCKS and not surface_only
                      else glass_parts if is_glass_like(block_path) else None)
            emit_quads(origins.astype(np.float32), face_name, uv_region, color, target)
            face_count += len(selected)

    # Stairs, slabs, fences, doors... from the game's models. A face with a
    # cullface is dropped where that side touches an opaque cube.
    for (name, props), found in model_instances.items():
        quads = state_quads(block_models, name, props, texture_regions or {}, white_uv)
        if quads is None or not len(quads):
            continue
        cells = np.concatenate(found) if len(found) > 1 else found[0]
        if seen is not None:
            cells = cells[seen[cells[:, 0] + 1, cells[:, 1] + 1, cells[:, 2] + 1]]
            if not len(cells):
                continue
        py, pz, px = cells[:, 0] + 1, cells[:, 1] + 1, cells[:, 2] + 1
        neighbors = np.stack((padded[py, pz, px + 1], padded[py, pz, px - 1], padded[py, pz + 1, px],
                              padded[py, pz - 1, px], padded[py + 1, pz, px], padded[py - 1, pz, px]), axis=1)
        origins = np.column_stack((cells[:, 2] + chunk.chunk_x * 16, cells[:, 0] + min_y,
                                   cells[:, 1] + chunk.chunk_z * 16)).astype(np.float32)
        block_path = name.partition(":")[2]
        fixed_tint = tint_color(name, dict(props))
        biome_tint = None
        for n in range(len(quads)):
            cull = int(quads.cull[n])
            keep = np.ones(len(cells), dtype=bool) if cull < 0 else neighbors[:, cull] != FACING_OPAQUE
            count = int(keep.sum())
            if not count:
                continue
            shade_value = float(quads.shade[n])
            if quads.tinted[n] and fixed_tint is not None:
                color = tuple(channel * shade_value for channel in fixed_tint)
            elif quads.tinted[n]:
                if biome_tint is None:
                    kind = "foliage" if block_path.endswith("_leaves") or block_path == "vine" else "grass"
                    biome_tint = biome_colors_for(kind, block_path, origins[:, 0].astype(np.int64),
                                                  origins[:, 1].astype(np.int64),
                                                  origins[:, 2].astype(np.int64), 1.0)
                color = biome_tint[keep] * shade_value
            elif quads.textured[n]:
                color = (255 * shade_value,) * 3
            else:
                color = tuple(channel * shade_value for channel in _block_color(name))
            positions = origins[keep][:, None, :] + quads.positions[n][None, :, :]
            uvs = np.broadcast_to(quads.uvs[n], (count, 4, 2))
            if isinstance(color, np.ndarray):
                colors_array = np.broadcast_to(color.astype(np.float32)[:, None, :], (count, 4, 3))
            else:
                colors_array = np.broadcast_to(np.asarray(color, dtype=np.float32), (count, 4, 3))
            model_parts.append(np.concatenate((positions, uvs, colors_array), axis=2).reshape(-1, 8))
            face_count += count

    for x, y, z, name in cross_instances:
        if seen is not None and not seen[y - min_y + 1, z - chunk.chunk_z * 16 + 1, x - chunk.chunk_x * 16 + 1]:
            continue
        faces = (block_textures or {}).get(name, {})
        texture = next(iter(faces.values()), None)
        uv_region = (texture_regions or {}).get(texture) if texture else None
        block_path = name.partition(":")[2]
        tint_kind = next(iter((block_tints or {}).get(name, {}).values()), None)
        if tint_kind == "grass" or block_path in TINTED_GRASS_BLOCKS:
            color = _biome_grass_tint(chunk, x, y, z, biome_colors, grass_colormap)
        elif tint_kind == "foliage" or block_path.endswith("_leaves"):
            color = _biome_foliage_tint(chunk, x, y, z, biome_colors,
                                        foliage_colormap, block_path)
        elif uv_region:
            color = (255, 255, 255)
        else:
            color = _block_color(name)
        u0, v0, u1, v1 = uv_region or (white_uv or (0.0, 0.0, 1.0, 1.0))
        quads = (
            ((x, y, z), (x + 1, y, z + 1), (x + 1, y + 1, z + 1), (x, y + 1, z)),
            ((x + 1, y, z), (x, y, z + 1), (x, y + 1, z + 1), (x + 1, y + 1, z)),
        )
        for vertices in quads:
            positions = np.asarray(vertices, dtype=np.float32).reshape((1, 4, 3))
            uvs = np.empty((1, 4, 2), dtype=np.float32)
            uvs[0, :, 0] = u0 + (u1 - u0) * face_uvs[:, 0]
            uvs[0, :, 1] = v0 + (v1 - v0) * face_uvs[:, 1]
            colors_array = np.broadcast_to(np.asarray(color, dtype=np.float32), (1, 4, 3))
            model_parts.append(np.concatenate((positions, uvs, colors_array), axis=2).reshape(-1, 8))
            face_count += 1

    return ChunkGeometry(chunk.chunk_x, chunk.chunk_z,
                         _batches(batch_parts, translucent_parts, glass_parts, model_parts), face_count)
