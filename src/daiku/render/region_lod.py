"""Coarse terrain for a whole region, drawn past the surface tiles.

View distances past 24 chunks would need tens of thousands of chunk meshes.
Far away a block is under a pixel wide, so there one mesh per region (32x32
chunks) is enough: the terrain surface sampled in square cells of 4, 8 or 16
blocks, each cell one flat colour (that of its highest blocks' top textures,
biome-tinted) at its highest block, with sides down to the lower neighbour.
What floats (a ship or an aircraft in the air, a wide overhang) is a cell of
its own over the ground: a box from its underside to its top.

Vertices are 16 bytes, [x y z] float32 + [r g b a] uint8, drawn untextured.
They are ordered by chunk, so the editor can skip the chunks it draws in
finer detail. This module must not import pygame or OpenGL: it runs in the
mesh worker processes.
"""

from __future__ import annotations

import numpy as np

from daiku.render.chunk_mesh import (TINTED_GRASS_BLOCKS, WATER_BLOCKS, _biome_tint, _block_color,
                                      _is_full_cube, _section_indices, shows_missing_texture)

CHUNKS = 32  # chunks per region side
COLUMNS = CHUNKS * 16  # block columns per region side
NO_HEIGHT = -(1 << 20)
SKIRT = 16  # side depth where the neighbour is unknown (another region, no chunk)
MISSING_COLOR = (124, 0, 124)  # the missing texture's magenta and black, averaged
SHADE = {"east": 0.72, "west": 0.76, "south": 0.82, "north": 0.66}
UNDERSIDE_SHADE = 0.5  # as the bottom faces of the chunk meshes
# A cell stands as high as its highest block and takes its colour from the
# columns within this many blocks of that one: a cell with one tree, or the edge
# of a building, on bare ground is then not a tall post in the ground's colour.
# None: the average of all its columns.
COLOR_BAND = 2
FLOAT_GAP = 3     # air this tall between a thing and what is under it: the thing floats, if the air is open
FLOAT_CHUNKS = 3  # what floats is told from the ground within this many chunks of where the ground shows
FLOAT_STEPS = FLOAT_CHUNKS * 16 - 1  # how many columns in under a floating thing its air is followed,
FLOAT_SLOPE = 4   # and how many for each block of the air's height: nobody sees far in under a low roof
FAR_LEAF_REACH = 32  # leaves this far over the ground are still one body with it: no tree floats far away


def cell_size_for(distance_chunks: float) -> int:
    """Cell edge in blocks for a region whose nearest chunk is this far away."""
    if distance_chunks <= 40:
        return 4
    if distance_chunks <= 96:
        return 8
    return 16


def _tint_kind(name: str, block_tints) -> str | None:
    path = name.partition(":")[2]
    if path in WATER_BLOCKS:
        return "water"
    if path == "grass_block":
        return "grass"
    kind = (block_tints or {}).get(name, {}).get("top")
    if path.endswith("_leaves") and kind is None:
        return "foliage"
    if kind is None and path in TINTED_GRASS_BLOCKS:
        return "grass"
    return kind if kind in ("grass", "foliage", "water") else None


class LodColors:
    """Untinted colour and tint kind of each block's top, cached per name."""

    def __init__(self, block_faces=None, texture_colors=None, block_tints=None,
                 block_shapes=None, biome_colors=None, grass_colormap=None, foliage_colormap=None):
        self.block_faces = block_faces or {}
        self.texture_colors = texture_colors or {}
        self.block_tints = block_tints or {}
        self.block_shapes = block_shapes or {}
        self.biome_colors = biome_colors
        self.grass_colormap = grass_colormap
        self.foliage_colormap = foliage_colormap
        self._cache: dict[str, tuple[tuple[int, int, int], str | None]] = {}

    def of(self, name: str):
        found = self._cache.get(name)
        if found is None:
            faces = self.block_faces.get(name, {})
            path = faces.get("top") or faces.get("up") or next(iter(faces.values()), None)
            rgb = self.texture_colors.get(path) if path else None
            kind = _tint_kind(name, self.block_tints)
            if rgb is None:
                rgb = MISSING_COLOR if shows_missing_texture(name) else _block_color(name)
                kind = None
            found = self._cache[name] = (tuple(int(c) for c in rgb), kind)
        return found

    def tint(self, kind, chunk, x, y, z, name):
        return _biome_tint(kind, chunk, x, y, z, self.biome_colors, self.grass_colormap,
                           self.foliage_colormap, name.partition(":")[2])


class ChunkColumns:
    """The block columns [z, x] of a chunk, with world y or NO_HEIGHT. Its
    sections are read from the top down, and only as far as is asked for: most
    of a chunk is the ground under its surface. Plants and models are skipped,
    as in the surface tiles."""

    def __init__(self, chunk, block_shapes=None):
        self.chunk = chunk
        self.block_shapes = block_shapes
        self._order = sorted(chunk._sections_by_y, reverse=True)
        self._read = 0     # how many of them are read
        self._solid = {}   # section y: [y, z, x] bool, of the sections with a full block
        self._blocks = {}  # section y: (name id of each palette entry, [y, z, x] palette indices)
        self._name_ids: dict[str, int] = {}

    @property
    def names(self) -> list:
        """The block names the ids stand for."""
        return list(self._name_ids)

    def _read_next(self) -> bool:
        if self._read == len(self._order):
            return False
        section_y = self._order[self._read]
        self._read += 1
        section = self.chunk._sections_by_y[section_y]
        container = section.get("block_states", section.get("BlockStates"))
        if container is None:
            return True
        if section_y not in self.chunk._palette_cache:
            # Most sections of a tall world are one block, air: those are not unpacked.
            only = container.get("palette", container.get("Palette"))
            if only is not None and len(only) == 1 and not _is_full_cube(str(only[0].get("Name", "minecraft:air")),
                                                                         self.block_shapes):
                return True
        palette, indices = _section_indices(self.chunk, section_y, container)
        palette_names = [str(entry.get("Name", "minecraft:air")) for entry in palette]
        lut = np.fromiter((_is_full_cube(name, self.block_shapes) for name in palette_names),
                          dtype=bool, count=len(palette_names))
        if lut.any():
            local_ids = np.fromiter((self._name_ids.setdefault(name, len(self._name_ids)) for name in palette_names),
                                    dtype=np.int32, count=len(palette_names))
            self._solid[section_y] = lut[indices]
            self._blocks[section_y] = (local_ids, indices)
        return True

    def tops(self):
        """(heights, ids): the top full block of every column and its name's id."""
        heights = np.full((16, 16), NO_HEIGHT, dtype=np.int32)
        ids = np.zeros((16, 16), dtype=np.int32)
        remaining = np.ones((16, 16), dtype=bool)
        at = 0
        while remaining.any() and (at < self._read or self._read_next()):
            section_y = self._order[at]
            at += 1
            solid = self._solid.get(section_y)
            if solid is None:
                continue
            found = solid.any(axis=0) & remaining
            if not found.any():
                continue
            zs, xs = np.nonzero(found)
            ys = (15 - np.argmax(solid[::-1], axis=0))[zs, xs]
            heights[zs, xs] = section_y * 16 + ys
            local_ids, indices = self._blocks[section_y]
            ids[zs, xs] = local_ids[indices[ys, zs, xs]]
            remaining &= ~found
        return heights, ids

    def _ids_at(self, zs, xs, ys):
        ids = np.zeros(len(ys), dtype=np.int32)
        sections = ys >> 4
        for section_y in np.unique(sections):
            here = sections == section_y
            local_ids, indices = self._blocks[int(section_y)]
            ids[here] = local_ids[indices[ys[here] & 15, zs[here], xs[here]]]
        return ids

    def gaps(self, ground: int):
        """(floor, under, floor_ids), or None: the columns with at least
        FLOAT_GAP blocks of air between two full blocks, where the upper one
        (`under`) is at least 2 over `ground`; `floor` is the lower one. The
        tallest such gap of a column is taken. Leaves no more than
        FAR_LEAF_REACH blocks over what is under them have no gap: a tree is
        one body."""
        while self._read < len(self._order) and self._order[self._read] * 16 + 15 > ground:
            self._read_next()
        while self._solid:
            low = self._order[self._read - 1]
            count = (max(self._solid) - low + 1) * 16
            columns = np.zeros((16, 16, count), dtype=np.int8)  # [z, x, y]
            for section_y, solid in self._solid.items():
                start = (section_y - low) * 16
                columns[:, :, start:start + 16] = solid.transpose(1, 2, 0)
            change = np.diff(columns.reshape(256, count), axis=1)  # 1: air under a block, -1: a block under air
            column, level = np.nonzero(change)  # (by column, then from the bottom up)
            first = np.ones(len(column), dtype=bool)
            first[1:] = column[1:] != column[:-1]
            wanted = (change[column, level] > 0) & (level + 1 + low * 16 >= ground + 2)
            open_below = np.zeros(256, dtype=bool)  # the columns whose air goes on under what is read
            open_below[column[wanted & first]] = True
            if open_below.any() and self._read < len(self._order):
                while open_below.any() and self._read_next():
                    solid = self._solid.get(self._order[self._read - 1])
                    if solid is not None:
                        open_below &= ~solid.any(axis=0).reshape(256)
                continue
            over = np.flatnonzero(wanted & ~first)  # (a column's changes take turns: a block under air is before it)
            tall = level[over] - level[over - 1]
            over = over[tall >= FLOAT_GAP]
            if not len(over):
                return None
            column, tall = column[over], level[over] - level[over - 1]
            zs, xs = column >> 4, column & 15
            floor, under = level[over - 1] + low * 16, level[over] + 1 + low * 16
            leaves = [index for name, index in self._name_ids.items() if name.endswith("_leaves")]
            keep = np.ones(len(over), dtype=bool)
            if leaves:
                keep = ~(np.isin(self._ids_at(zs, xs, under), leaves) & (tall <= FAR_LEAF_REACH))
            # The tallest of each column: the last of it, ordered by height.
            order = np.lexsort((tall, column))
            order = order[keep[order]]
            if not len(order):
                return None
            order = order[np.r_[column[order][1:] != column[order][:-1], True]]
            found = [np.full((16, 16), NO_HEIGHT, dtype=np.int32), np.full((16, 16), NO_HEIGHT, dtype=np.int32),
                     np.zeros((16, 16), dtype=np.int32)]
            found[0][zs[order], xs[order]] = floor[order]
            found[1][zs[order], xs[order]] = under[order]
            found[2][zs[order], xs[order]] = self._ids_at(zs[order], xs[order], floor[order])
            return tuple(found)
        return None


def _column_colors(chunk, cell: int, colors: LodColors, names, ids, levels):
    """rgb [z, x, 3] float of the blocks `ids` at the heights `levels` (NO_HEIGHT:
    none), biome-tinted with one tint per cell of `cell` x `cell` columns."""
    rgb = np.zeros((16, 16, 3), dtype=np.float32)
    if not names:
        return rgb
    k = 16 // cell
    known = [colors.of(name) for name in names]  # (rgb, tint kind)
    rgb[:] = np.asarray([colour for colour, _kind in known], dtype=np.float32)[ids]
    kinds = {kind for _colour, kind in known if kind is not None}
    if not kinds:
        return rgb

    def by_cell(values):
        """[k, k, cell * cell]: the columns of each cell."""
        return values.reshape(k, cell, k, cell).transpose(0, 2, 1, 3).reshape(k, k, cell * cell)

    shown = levels != NO_HEIGHT
    cell_ids, cell_levels = by_cell(ids), by_cell(levels).max(axis=2)
    for kind in kinds:
        of_kind = np.fromiter((other == kind for _colour, other in known), dtype=bool, count=len(known))
        mask = of_kind[ids] & shown
        if not mask.any():
            continue
        # Biomes vary per 4x4x4 cell; one tint per LOD cell is plenty. It is that
        # of the cell's first column of the kind (spruce and birch have their own).
        cell_mask = by_cell(mask)
        first = np.take_along_axis(cell_ids, cell_mask.argmax(axis=2)[:, :, None], axis=2)[:, :, 0]
        tints = np.full((k, k, 3), 255.0, dtype=np.float32)
        for cz, cx in zip(*np.nonzero(cell_mask.any(axis=2))):
            tints[cz, cx] = colors.tint(kind, chunk, chunk.chunk_x * 16 + int(cx) * cell + cell // 2,
                                        int(cell_levels[cz, cx]), chunk.chunk_z * 16 + int(cz) * cell + cell // 2,
                                        names[first[cz, cx]])
        tints = np.repeat(np.repeat(tints / np.float32(255.0), cell, axis=0), cell, axis=1)
        rgb *= np.where(mask[:, :, None], tints, np.float32(1.0))
    return rgb


def _read_chunk(world, region, dimension, chunk_x, chunk_z):
    """A chunk without adding it to the world's chunk cache: a region is 1024
    chunks, which would push out the ones the editor is using."""
    from daiku.world.chunk import JavaChunk
    with world._regions_lock:
        cached = world._chunk_cache.get((dimension, chunk_x, chunk_z))
        if cached is not None:
            return cached
        tag = region.read_chunk(chunk_x & 31, chunk_z & 31)
    if tag is None:
        return None
    return JavaChunk(tag, region, chunk_x & 31, chunk_z & 31, world.codec)


def region_columns(world, dimension: str, region_x: int, region_z: int, cell: int,
                   colors: LodColors, block_shapes=None) -> dict:
    """What a region's far terrain is made from, for each of its block columns
    [z, x] (512 x 512): "heights" (the top block, NO_HEIGHT without one), "rgb"
    (its colour) and, where a chunk has gaps (see ChunkColumns.gaps), "floor",
    "under" and "floor_rgb"; without any these three are None.

    A chunk's gaps are looked for over the lowest ground within FLOAT_CHUNKS
    chunks of it (open_gaps finds none open that is not over it), so a row of
    chunks is kept until the rows that far past it are read."""
    region = world.open_region(region_x, region_z, dimension)
    with world._regions_lock:
        indices = sorted(region.records)
    all_heights = np.full((COLUMNS, COLUMNS), NO_HEIGHT, dtype=np.int32)
    found = {"heights": all_heights, "rgb": np.zeros((COLUMNS, COLUMNS, 3), dtype=np.float32),
             "floor": None, "under": None, "floor_rgb": None}
    waiting: dict[int, list] = {}  # local z: the (local x, ChunkColumns) of a row, read as far as their tops

    def look_for_gaps(row: int) -> None:
        for local_x, columns in waiting.pop(row, ()):
            around = all_heights[max(0, row - FLOAT_CHUNKS) * 16:(row + FLOAT_CHUNKS + 1) * 16,
                                 max(0, local_x - FLOAT_CHUNKS) * 16:(local_x + FLOAT_CHUNKS + 1) * 16]
            own = all_heights[row * 16:row * 16 + 16, local_x * 16:local_x * 16 + 16]
            known = around[around != NO_HEIGHT]
            if not len(known) or int(own.max()) < int(known.min()) + 2:
                continue  # nothing of this chunk is over the ground around it
            try:
                gaps = columns.gaps(int(known.min()))
                if gaps is None:
                    continue
                # (one tint for the chunk: this is the ground under something)
                floor_rgb = _column_colors(columns.chunk, 16, colors, columns.names, gaps[2], gaps[0])
            except Exception:
                continue
            if found["floor"] is None:
                found["floor"] = np.full((COLUMNS, COLUMNS), NO_HEIGHT, dtype=np.int32)
                found["under"] = np.full((COLUMNS, COLUMNS), NO_HEIGHT, dtype=np.int32)
                found["floor_rgb"] = np.zeros((COLUMNS, COLUMNS, 3), dtype=np.float32)
            rows, across = slice(row * 16, row * 16 + 16), slice(local_x * 16, local_x * 16 + 16)
            found["floor"][rows, across], found["under"][rows, across] = gaps[0], gaps[1]
            found["floor_rgb"][rows, across] = floor_rgb

    for index in indices:  # (row after row)
        local_x, local_z = index % CHUNKS, index // CHUNKS
        for row in [row for row in waiting if row < local_z - FLOAT_CHUNKS]:
            look_for_gaps(row)
        try:
            chunk = _read_chunk(world, region, dimension, region_x * CHUNKS + local_x,
                                region_z * CHUNKS + local_z)
            if chunk is None or not chunk._sections_by_y:
                continue
            columns = ChunkColumns(chunk, block_shapes)
            heights, ids = columns.tops()
            rgb = _column_colors(chunk, cell, colors, columns.names, ids, heights)
        except Exception:
            continue  # a damaged chunk leaves a hole, as in the chunk meshes
        rows, across = slice(local_z * 16, local_z * 16 + 16), slice(local_x * 16, local_x * 16 + 16)
        all_heights[rows, across] = heights
        found["rgb"][rows, across] = rgb
        waiting.setdefault(local_z, []).append((local_x, columns))
    for row in sorted(waiting):
        look_for_gaps(row)
    return found


_BESIDE = (("east", (0, 1)), ("west", (0, -1)), ("south", (1, 0)), ("north", (-1, 0)))  # face, (dz, dx)


def _beside(array: np.ndarray, outside):
    """{face: the value of each entry's neighbour on that side}; `outside` past the edge."""
    side = len(array)
    padded = np.full((side + 2, side + 2), outside, dtype=array.dtype)
    padded[1:-1, 1:-1] = array
    return {face: padded[1 + dz:side + 1 + dz, 1 + dx:side + 1 + dx] for face, (dz, dx) in _BESIDE}


def open_gaps(heights: np.ndarray, floor, under):
    """Which columns' gaps (the air from `floor` up to `under`) are open to the
    outside, so that what is over them floats: those next to a column whose
    top block is lower than the gap's top, and those within FLOAT_STEPS columns
    of such a one through gaps that share a level, as long as a gap is no
    more than FLOAT_SLOPE columns in for each block of its height. A cave
    under the ground is closed, and so are the far end of a cave with a mouth
    and the middle of something wider than twice FLOAT_STEPS. None if no gap
    is open.

    Where there is no chunk, and past the region's edge, nothing is known:
    no gap is open from there."""
    if floor is None:
        return None
    gap = under != NO_HEIGHT
    opened = np.zeros(gap.shape, dtype=bool)
    for top in _beside(heights, NO_HEIGHT).values():
        opened |= gap & (top != NO_HEIGHT) & (top <= under - 2)
    if not opened.any():
        return None
    low, high = floor + 1, under - 1  # the air of each gap
    lows, highs = _beside(low, -NO_HEIGHT), _beside(high, NO_HEIGHT)
    shared = {face: gap & (np.maximum(low, lows[face]) <= np.minimum(high, highs[face])) for face in lows}
    reach = (under - floor - 1) * FLOAT_SLOPE
    for step in range(1, FLOAT_STEPS + 1):
        grown = opened.copy()
        near = reach >= step
        for face, beside in _beside(opened, False).items():
            grown |= shared[face] & beside & near
        if np.array_equal(grown, opened):
            break
        opened = grown
    return opened


def _level_quads(x0, z0, cell: int, y, up: bool = True):
    """The corners [n, 4, 3] of level quads over the cells at x0, z0, facing up or
    down: wound as the chunk meshes' faces are, clockwise as seen from outside."""
    corners = np.empty((len(x0), 4, 3), dtype=np.float32)
    corners[:, :, 1] = np.asarray(y, dtype=np.float32)[:, None]
    for corner, (dx, dz) in enumerate(((0, 0), (1, 0), (1, 1), (0, 1)) if up else ((0, 1), (1, 1), (1, 0), (0, 0))):
        corners[:, corner, 0] = x0 + dx * cell
        corners[:, corner, 2] = z0 + dz * cell
    return corners


def _side_quads(face: str, bx, bz, cell: int, bottom, top):
    """The corners [n, 4, 3] of that side of the cells at bx, bz, from `bottom` up to `top`."""
    corners = np.empty((len(bx), 4, 3), dtype=np.float32)
    if face == "east":
        xs = bx + cell
        pattern = ((xs, bottom, bz), (xs, bottom, bz + cell), (xs, top, bz + cell), (xs, top, bz))
    elif face == "west":
        pattern = ((bx, bottom, bz + cell), (bx, bottom, bz), (bx, top, bz), (bx, top, bz + cell))
    elif face == "south":
        zs = bz + cell
        pattern = ((bx + cell, bottom, zs), (bx, bottom, zs), (bx, top, zs), (bx + cell, top, zs))
    else:
        pattern = ((bx, bottom, bz), (bx + cell, bottom, bz), (bx + cell, top, bz), (bx, top, bz))
    for corner, (px, py, pz) in enumerate(pattern):
        corners[:, corner, 0] = px
        corners[:, corner, 1] = py
        corners[:, corner, 2] = pz
    return corners


def region_mesh(found: dict, region_x: int, region_z: int, cell: int):
    """(vertices uint8 [n, 16], first int32 [1024], count int32 [1024]) from
    region_columns' answer, chunk index local_z * 32 + local_x; None if the
    region holds no terrain."""
    heights, rgb = found["heights"], found["rgb"]
    floats = open_gaps(heights, found["floor"], found["under"])  # the columns of what floats
    ground, ground_rgb = heights, rgb  # what stands on the ground: all, or what is under those
    if floats is not None:
        ground = np.where(floats, found["floor"], heights)
        ground_rgb = np.where(floats[:, :, None], found["floor_rgb"], rgb)
    side = COLUMNS // cell
    k = 16 // cell

    def cells(values, how):
        return how(values.reshape(side, cell, side, cell), axis=(1, 3))

    def colour(of, levels, tops, where):
        """The mean colour of each cell's columns `where`, of those near its top."""
        if COLOR_BAND is not None and cell > 1:
            where = where & (levels >= np.repeat(np.repeat(tops, cell, axis=0), cell, axis=1) - COLOR_BAND)
        sums = (of * where[:, :, None]).reshape(side, cell, side, cell, 3).sum(axis=(1, 3))
        return sums / np.maximum(cells(where, np.sum), 1)[:, :, None]

    tops_of = cells(ground, np.max)  # [side, side]: each cell's highest block
    filled = tops_of != NO_HEIGHT
    if not filled.any():
        return None
    cell_rgb = colour(ground_rgb, ground, tops_of, ground != NO_HEIGHT)

    origin_x, origin_z = region_x * COLUMNS, region_z * COLUMNS
    cz, cx = np.nonzero(filled)
    tops = tops_of[cz, cx].astype(np.float32) + 1.0
    x0 = origin_x + cx.astype(np.float32) * cell
    z0 = origin_z + cz.astype(np.float32) * cell
    chunk_of_cell = (cz // k) * CHUNKS + (cx // k)
    quads = [(_level_quads(x0, z0, cell, tops), cell_rgb[cz, cx], chunk_of_cell)]  # corners, rgb, chunk index
    for face, beside in _beside(tops_of, NO_HEIGHT).items():
        neighbor = beside[cz, cx]
        bottoms = np.where(neighbor == NO_HEIGHT, tops - SKIRT, neighbor + 1.0).astype(np.float32)
        lower = bottoms < tops
        if lower.any():
            quads.append((_side_quads(face, x0[lower], z0[lower], cell, bottoms[lower], tops[lower]),
                          cell_rgb[cz, cx][lower] * SHADE[face], chunk_of_cell[lower]))

    if floats is not None:
        # What floats: a box over each cell that has such columns, from the lowest
        # of their undersides to the highest of their tops.
        box_top = cells(np.where(floats, heights, NO_HEIGHT), np.max)
        box_under = np.maximum(cells(np.where(floats, found["under"], -NO_HEIGHT), np.min), tops_of + 1)
        boxed = (box_top != NO_HEIGHT) & (box_top >= box_under)
        box_rgb = colour(rgb, heights, box_top, floats)
        far = float(-NO_HEIGHT)
        upper = np.where(boxed, box_top + 1.0, -far).astype(np.float32)  # the levels a cell's box is between,
        lower = np.where(boxed, box_under, far).astype(np.float32)       # and its ground comes up to
        stands = np.where(filled, tops_of + 1.0, -far).astype(np.float32)
        cz, cx = np.nonzero(boxed)
        x0 = origin_x + cx.astype(np.float32) * cell
        z0 = origin_z + cz.astype(np.float32) * cell
        chunk_of_cell = (cz // k) * CHUNKS + (cx // k)
        top, bottom, colours = upper[cz, cx], lower[cz, cx], box_rgb[cz, cx]
        quads.append((_level_quads(x0, z0, cell, top), colours, chunk_of_cell))
        quads.append((_level_quads(x0, z0, cell, bottom, up=False), colours * UNDERSIDE_SHADE, chunk_of_cell))
        uppers, lowers, grounds = _beside(upper, -far), _beside(lower, far), _beside(stands, -far)
        for face in uppers:
            # A side shows where the neighbour's ground and box do not cover it:
            # under the neighbour's box and over it.
            start = np.maximum(bottom, grounds[face][cz, cx])
            beside_top = uppers[face][cz, cx]
            over = np.where(beside_top > -far, np.maximum(start, beside_top), top)  # (no box there: nothing over it)
            for low, high in ((start, np.minimum(top, lowers[face][cz, cx])), (over, top)):
                shown = high > low
                if shown.any():
                    quads.append((_side_quads(face, x0[shown], z0[shown], cell, low[shown], high[shown]),
                                  colours[shown] * SHADE[face], chunk_of_cell[shown]))

    all_corners = np.concatenate([q[0] for q in quads])
    all_rgb = np.concatenate([q[1] for q in quads])
    all_chunks = np.concatenate([q[2] for q in quads])
    order = np.argsort(all_chunks, kind="stable")
    all_corners, all_rgb, all_chunks = all_corners[order], all_rgb[order], all_chunks[order]
    quad_count = len(all_chunks)
    vertices = np.empty((quad_count * 4, 16), dtype=np.uint8)
    vertices[:, :12] = np.ascontiguousarray(all_corners.reshape(-1, 3)).view(np.uint8).reshape(-1, 12)
    colors8 = np.clip(all_rgb, 0, 255).astype(np.uint8)
    vertices[:, 12:15] = np.repeat(colors8, 4, axis=0)
    vertices[:, 15] = 255
    counts = np.bincount(all_chunks, minlength=CHUNKS * CHUNKS).astype(np.int32) * 4
    first = np.zeros(CHUNKS * CHUNKS, dtype=np.int32)
    first[1:] = np.cumsum(counts)[:-1]
    return vertices, first, counts


def build_region_lod(world, dimension: str, region_x: int, region_z: int, cell: int,
                     colors: LodColors, block_shapes=None):
    """A region's far terrain: region_mesh of its region_columns."""
    return region_mesh(region_columns(world, dimension, region_x, region_z, cell, colors, block_shapes),
                       region_x, region_z, cell)


def drop_region(world, dimension: str, region_x: int, region_z: int) -> None:
    """Forget a region a worker read for its LOD (they would pile up in memory)."""
    with world._regions_lock:
        world._regions.pop((dimension, region_x, region_z), None)
