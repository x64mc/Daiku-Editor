"""Brush and region operations, after WorldEdit's brushes and //replace.

Every function edits through an EditSession and returns the number of blocks
it changed. ``pattern`` is a patterns.Pattern, ``mask`` a patterns mask or None
(every block). ``rng`` is a random.Random, so a pattern's mix is reproducible.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache

import numpy as np

from daiku.editing.patterns import AIR_NAMES, FLUID_NAMES
from daiku.editing.session import AIR, EditSession

BRUSH_MODES = ("fill", "paint", "replace", "erase", "smooth", "topsoil", "flood", "raise", "lower", "erode",
               "grow", "scatter")
# Modes that work on the ground's columns in a circle (no shape rows).
COLUMN_MODES = ("smooth", "raise", "lower", "scatter")
SCATTER_KINDS = ("trees", "plants", "ores")
TREE_KINDS = ("mixed", "oak", "birch", "spruce", "jungle", "cherry")
BRUSH_SHAPES = ("sphere", "cube", "cylinder")

_NEIGHBORS = ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1))

# Blocks that are not terrain for //smooth: plants, trees, snow layers.
_NOT_TERRAIN_SUFFIXES = ("_leaves", "_log", "_wood", "_stem", "_hyphae", "_sapling", "_flower",
                         "_tulip", "_mushroom", "_roots", "_vines", "_carpet")
_NOT_TERRAIN = frozenset(f"minecraft:{name}" for name in (
    "short_grass", "tall_grass", "fern", "large_fern", "dead_bush", "seagrass", "tall_seagrass",
    "kelp", "kelp_plant", "sugar_cane", "bamboo", "cactus", "vine", "snow", "dandelion", "poppy",
    "blue_orchid", "allium", "azure_bluet", "oxeye_daisy", "cornflower", "lily_of_the_valley",
    "sunflower", "lilac", "rose_bush", "peony", "lily_pad", "sweet_berry_bush", "pink_petals",
    "moss_carpet", "glow_lichen", "bush", "firefly_bush", "leaf_litter", "short_dry_grass",
    "tall_dry_grass", "wildflowers", "cactus_flower"))


def is_terrain(state) -> bool:
    name = state.name
    return (name not in AIR_NAMES and name not in FLUID_NAMES and name not in _NOT_TERRAIN
            and not name.endswith(_NOT_TERRAIN_SUFFIXES))


CUTS = ("none", "+y", "-y", "+x", "-x", "+z", "-z")
MAX_RADIUS = 64


@dataclass(frozen=True)
class BrushShape:
    """A brush shape: ``kind`` (sphere = ellipsoid, cube = box, cylinder =
    elliptic cylinder standing on Y) with a radius per axis (x, y, z).
    ``hollow`` > 0 keeps only a shell that many blocks thick; ``cut`` keeps
    half of the shape (``"+y"`` the upper half, ``"-x"`` the west half...);
    ``yaw`` turns it about Y and ``pitch`` tilts it, in degrees. The cut and
    the axes belong to the shape, so they turn with it."""
    kind: str = "sphere"
    radii: tuple = (4, 4, 4)
    hollow: int = 0
    cut: str = "none"
    yaw: float = 0.0
    pitch: float = 0.0

    @classmethod
    def uniform(cls, kind, radius):
        r = int(radius)
        return cls(kind, (r, r, r))

    @property
    def extent(self) -> int:
        """The largest distance from the centre a block of the shape can be."""
        return int(_extents(self).max())


def rotation_matrix(yaw: float, pitch: float) -> np.ndarray:
    """Shape axes -> world: tilt about X by ``pitch``, then turn about Y by ``yaw``."""
    a, b = math.radians(yaw), math.radians(pitch)
    ca, sa, cb, sb = math.cos(a), math.sin(a), math.cos(b), math.sin(b)
    # Whole-degree right angles give exact 0/1 so a turned box stays square.
    ca, sa, cb, sb = (round(v) if abs(v - round(v)) < 1e-12 else v for v in (ca, sa, cb, sb))
    turn = np.array([[ca, 0.0, sa], [0.0, 1.0, 0.0], [-sa, 0.0, ca]])
    tilt = np.array([[1.0, 0.0, 0.0], [0.0, cb, -sb], [0.0, sb, cb]])
    return turn @ tilt


def _extents(spec: BrushShape) -> np.ndarray:
    half = np.array(spec.radii, dtype=np.float64) + 0.5
    reach = np.abs(rotation_matrix(spec.yaw, spec.pitch)) @ half
    return np.floor(reach + 1e-9).astype(int)


def inside_shape(kind: str, local, radii) -> np.ndarray:
    """Whether shape-space points (3, ...) lie inside the solid. WorldEdit's
    sphere tests against (r + 0.5)^2, so radius 0 is one block and edges are round."""
    hx, hy, hz = (float(r) + 0.5 for r in radii)
    x, y, z = local
    if kind == "cube":
        return (np.abs(x) <= hx) & (np.abs(y) <= hy) & (np.abs(z) <= hz)
    if kind == "cylinder":
        return ((x / hx) ** 2 + (z / hz) ** 2 <= 1.0 + 1e-9) & (np.abs(y) <= hy)
    return (x / hx) ** 2 + (y / hy) ** 2 + (z / hz) ** 2 <= 1.0 + 1e-9


def _erode(solid: np.ndarray) -> np.ndarray:
    """Blocks of ``solid`` whose six neighbours are all in it too."""
    padded = np.pad(solid, 1)
    core = padded[1:-1, 1:-1, 1:-1].copy()
    for axis in range(3):
        for step in (1, -1):
            core &= np.roll(padded, step, axis=axis)[1:-1, 1:-1, 1:-1]
    return core


@lru_cache(maxsize=32)
def _shape_array(spec: BrushShape) -> np.ndarray:
    ex, ey, ez = _extents(spec)
    gx, gy, gz = np.meshgrid(np.arange(-ex, ex + 1), np.arange(-ey, ey + 1), np.arange(-ez, ez + 1),
                             indexing="ij")
    world = np.stack((gx, gy, gz)).astype(np.float64)
    matrix = rotation_matrix(spec.yaw, spec.pitch)
    local = np.einsum("ji,j...->i...", matrix, world)  # matrix.T @ world
    solid = inside_shape(spec.kind, local, spec.radii)
    if spec.hollow > 0:
        # A shell: peel the solid's surface ``hollow`` times. Peeling by
        # neighbours keeps the shell watertight at any angle.
        core = solid
        for _ in range(int(spec.hollow)):
            core = _erode(core)
            if not core.any():
                break
        solid = solid & ~core
    if spec.cut != "none":
        axis = "xyz".index(spec.cut[1])
        coordinate = local[axis]
        solid &= (coordinate >= -1e-9) if spec.cut[0] == "+" else (coordinate <= 1e-9)
    offsets = np.argwhere(solid) - np.array([ex, ey, ez])
    offsets.flags.writeable = False
    return offsets


def _ellipse(axis_a, axis_b, ra, rb, at=None, steps=48):
    points = []
    for i in range(steps + 1):
        angle = i * math.tau / steps
        point = [0.0, 0.0, 0.0] if at is None else list(at)
        point[axis_a] = math.cos(angle) * ra
        point[axis_b] = math.sin(angle) * rb
        points.append(point)
    return points


def _segment(a, b, steps=8):
    return [[a[k] + (b[k] - a[k]) * i / steps for k in range(3)] for i in range(steps + 1)]


def _outline(kind, half, cut):
    """Shape-space polylines outlining a solid with these half sizes."""
    hx, hy, hz = half
    lines = []
    if kind == "cube":
        corners = [(sx * hx, sy * hy, sz * hz) for sx in (-1, 1) for sy in (-1, 1) for sz in (-1, 1)]
        for i, a in enumerate(corners):
            for b in corners[i + 1:]:
                if sum(abs(a[k] - b[k]) > 1e-9 for k in range(3)) == 1:
                    lines.append(_segment(a, b))
    elif kind == "cylinder":
        for y in (-hy, 0.0, hy):
            lines.append(_ellipse(0, 2, hx, hz, (0.0, y, 0.0)))
        for sx, sz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            lines.append(_segment((sx * hx, -hy, sz * hz), (sx * hx, hy, sz * hz)))
    else:
        lines += [_ellipse(0, 2, hx, hz), _ellipse(0, 1, hx, hy), _ellipse(1, 2, hy, hz)]
    if cut != "none" and kind != "sphere":
        # The face the cut leaves: the shape's cross-section on the cut plane.
        axis = "xyz".index(cut[1])
        if kind == "cylinder" and axis == 1:
            pass  # the middle ring is already there
        else:
            a, b = [k for k in range(3) if k != axis]
            ra, rb = half[a], half[b]
            corners = [(-ra, -rb), (ra, -rb), (ra, rb), (-ra, rb), (-ra, -rb)]
            for (a0, b0), (a1, b1) in zip(corners, corners[1:]):
                p, q = [0.0] * 3, [0.0] * 3
                p[a], p[b], q[a], q[b] = a0, b0, a1, b1
                lines.append(_segment(p, q))
    return lines


def _clip(lines, cut):
    """Split polylines to the half of shape space the cut keeps."""
    if cut == "none":
        return lines
    axis, sign = "xyz".index(cut[1]), (1.0 if cut[0] == "+" else -1.0)
    out = []
    for line in lines:
        current = []
        for p, q in zip(line, line[1:]):
            dp, dq = p[axis] * sign, q[axis] * sign
            if dp >= -1e-9 and not current:
                current.append(p)
            if (dp >= -1e-9) != (dq >= -1e-9):
                t = dp / (dp - dq)
                crossing = [p[k] + (q[k] - p[k]) * t for k in range(3)]
                current.append(crossing)
                if dq < -1e-9:
                    out.append(current)
                    current = []
                else:
                    current = [crossing]
            if dq >= -1e-9:
                current.append(q)
        if len(current) > 1:
            out.append(current)
    return out


def shape_wireframe(spec: BrushShape):
    """Polylines outlining the brush, in world offsets from the centre block's
    middle: [(points, inner)], ``inner`` for the hollow inside's outline."""
    matrix = rotation_matrix(spec.yaw, spec.pitch)
    half = [float(r) + 0.5 for r in spec.radii]
    result = [(line, False) for line in _clip(_outline(spec.kind, half, spec.cut), spec.cut)]
    if spec.hollow > 0:
        inner = [h - spec.hollow for h in half]
        if min(inner) > 0:
            result += [(line, True) for line in _clip(_outline(spec.kind, inner, spec.cut), spec.cut)]
    return [((np.array(line) @ matrix.T).tolist(), inner) for line, inner in result]


MAX_STAMP_BLOCKS = 500_000


@dataclass(eq=False)
class Stamp:
    """A copied build used as a brush: its blocks that are not air, as
    offsets from the middle of its bottom layer, with their block states."""
    offsets: np.ndarray  # (n, 3) int64 dx, dy, dz
    states: list
    size: tuple  # width x, height y, length z

    @classmethod
    def from_schematic(cls, schematic) -> "Stamp":
        blocks = schematic.blocks  # [y][z][x]
        solid = ~np.isin(blocks, schematic.ids_named(AIR_NAMES))
        ys, zs, xs = np.nonzero(solid)
        width, height, length = schematic.size
        offsets = np.stack((xs - width // 2, ys, zs - length // 2), axis=1).astype(np.int64)
        palette = schematic.palette
        states = [palette[i] for i in blocks[ys, zs, xs].tolist()]
        return cls(offsets, states, (width, height, length))

    def placed(self, center, standing: bool) -> np.ndarray:
        """Block positions with the stamp on ``center``: standing on top of
        it, or with its middle there."""
        cx, cy, cz = center
        base_y = cy + 1 if standing else cy - self.size[1] // 2
        return self.offsets + np.array((cx, base_y, cz), dtype=np.int64)

    def box(self, center, standing: bool):
        """(low, high) corners of the stamp's box, in block coordinates."""
        cx, cy, cz = center
        width, height, length = self.size
        low = (cx - width // 2, cy + 1 if standing else cy - height // 2, cz - length // 2)
        return low, (low[0] + width - 1, low[1] + height - 1, low[2] + length - 1)


def stamp(session: EditSession, stamp_shape: Stamp, center, mask, standing=True) -> int:
    """Place the stamp's own blocks (air in it leaves the world alone)."""
    changed = 0
    for (x, y, z), state in zip(stamp_shape.placed(center, standing).tolist(), stamp_shape.states):
        if mask is not None:
            block = session.get(x, y, z)
            if block is None or not mask(block):
                continue
        changed += session.set(x, y, z, state)
    return changed


def shape_offsets(shape, radius: int = 0):
    """Offsets (dx, dy, dz) inside a brush: ``shape`` is a BrushShape, or a
    kind name with one ``radius`` for every axis."""
    spec = shape if isinstance(shape, BrushShape) else BrushShape.uniform(shape, radius)
    return [tuple(int(v) for v in row) for row in _shape_array(spec)]


def _brush_positions(center, shape, radius=0):
    spec = shape if isinstance(shape, BrushShape) else BrushShape.uniform(shape, radius)
    points = _shape_array(spec) + np.array(center, dtype=np.int64)
    return [tuple(int(v) for v in row) for row in points]


def fill(session: EditSession, positions, pattern, mask, rng) -> int:
    changed = 0
    for x, y, z in positions:
        block = session.get(x, y, z)
        if block is None or (mask is not None and not mask(block)):
            continue
        changed += session.set(x, y, z, pattern.pick(rng))
    return changed


def replace(session: EditSession, positions, pattern, mask, rng) -> int:
    """//replace: without a mask, replaces every block that is not air."""
    changed = 0
    for x, y, z in positions:
        block = session.get(x, y, z)
        if block is None:
            continue
        if mask is None:
            if block.name in AIR_NAMES:
                continue
        elif not mask(block):
            continue
        changed += session.set(x, y, z, pattern.pick(rng))
    return changed


# "waterlogged" never appears in block state model files, so it is not in
# block_properties; these blocks have it.
_WATERLOGGABLE_SUFFIXES = ("_stairs", "_slab", "_fence", "_wall", "_pane", "_trapdoor", "_sign",
                           "_lantern", "_bars", "_chain", "candle", "_coral", "_coral_fan",
                           "_shelf", "_grate", "_rod")
_WATERLOGGABLE = frozenset(f"minecraft:{name}" for name in (
    "lantern", "soul_lantern", "chain", "ladder", "scaffolding", "conduit", "light", "glass_pane",
    "iron_bars", "lightning_rod", "end_rod", "pointed_dripstone", "small_dripleaf", "big_dripleaf",
    "mangrove_roots", "hanging_roots", "heavy_core", "decorated_pot", "chest", "trapped_chest",
    "ender_chest", "sea_pickle", "amethyst_cluster", "copper_grate", "barrier"))


def _has_property(name: str, key: str, valid) -> bool:
    if key in valid:
        return True
    return key == "waterlogged" and (name in _WATERLOGGABLE or name.endswith(_WATERLOGGABLE_SUFFIXES))


def block_matches(block, find, any_subtype: bool) -> bool:
    """MCEdit's Find: the same block; with Any Subtype (or a find block given
    without properties, as the picker gives it) in any of its states. Find
    properties given are all matched; ones left out match any value (a find
    block of snow[layers=4] matches whatever else it has, such as waterlogged)."""
    if block.name != find.name:
        return False
    if any_subtype or not find.properties:
        return True
    have = dict(block.properties)
    return all(have.get(key) == value for key, value in find.properties)


def replace_matching(session: EditSession, positions, find, target, rng, any_subtype=False,
                     keep_data=False, chance=100.0, block_properties=None) -> int:
    """MCEdit's Replace: every ``find`` block becomes ``target``.

    keep_data ("Keep Data Intact") carries the old block's states (facing,
    half, axis...) over where the new block has them; ``block_properties`` maps
    a block ID to its property names. ``chance`` (0-100) replaces only that
    share of the matching blocks, picked at random.
    """
    changed = 0
    for x, y, z in positions:
        block = session.get(x, y, z)
        if block is None:
            continue
        state = replacement_for(block, find, target, any_subtype, keep_data, block_properties)
        if state is None:
            continue
        if chance < 100.0 and rng.random() * 100.0 >= chance:
            continue
        changed += session.set(x, y, z, state)
    return changed


def replacement_for(block, find, target, any_subtype=False, keep_data=False, block_properties=None,
                    match=None, keep_variant=False, known=None):
    """What MCEdit's Replace turns ``block`` into, or None if it does not match.

    ``match`` (a mask) finds the blocks instead of ``find``: a family or a
    list. ``keep_variant`` keeps the found block's colour or wood type
    (families.keep_variant): red_wool -> red_terracotta when the target is a
    terracotta; ``known`` is the set of block IDs that exist."""
    if match is not None:
        if not match(block):
            return None
    elif not block_matches(block, find, any_subtype):
        return None
    if keep_variant:
        from daiku.editing.families import keep_variant as recolour
        target = recolour(target, block.name, known)
    if not (keep_data and block.properties):
        return target
    valid = (block_properties or {}).get(target.name, frozenset())
    merged = dict(target.properties)
    merged.update((key, value) for key, value in block.properties
                  if _has_property(target.name, key, valid))
    return type(target)(target.name, tuple(sorted(merged.items())))


def paint(session: EditSession, positions, pattern, mask, rng) -> int:
    """Recolour the surface: blocks that touch air, a fluid or a plant get the
    pattern, so terrain is coated without digging into it."""
    targets = []
    for x, y, z in positions:
        block = session.get(x, y, z)
        if block is None or block.name in AIR_NAMES or block.name in FLUID_NAMES:
            continue
        # Without a mask only terrain is painted, not the plants standing on it.
        if not (mask(block) if mask is not None else is_terrain(block)):
            continue
        for dx, dy, dz in _NEIGHBORS:
            neighbor = session.get(x + dx, y + dy, z + dz)
            if neighbor is not None and not is_terrain(neighbor):
                targets.append((x, y, z))
                break
    # Decide all targets first, so painted blocks do not change the test.
    return sum(session.set(x, y, z, pattern.pick(rng)) for x, y, z in targets)


def erase(session: EditSession, positions, mask) -> int:
    changed = 0
    for x, y, z in positions:
        block = session.get(x, y, z)
        if block is None or block.name in AIR_NAMES or (mask is not None and not mask(block)):
            continue
        changed += session.set(x, y, z, AIR)
    return changed


def _gaussian_kernel():
    row = np.array([1.0, 4.0, 6.0, 4.0, 1.0])
    kernel = np.outer(row, row)
    return kernel / kernel.sum()


def smooth(session: EditSession, center, radius: int, iterations: int, mask=None) -> int:
    """WorldEdit's //smooth (HeightMap + GaussianKernel(5, 1.0)): build the
    terrain height map of the brush's columns, blur it, then shift each column
    up or down to the new height so its top layer (grass, sand) stays on top."""
    cx, cy, cz = center
    r = int(radius)
    limit = (r + 0.5) ** 2
    return smooth_grid(session, cx - r, cz - r, 2 * r + 1, 2 * r + 1,
                       max(session.min_y, cy - r), min(session.max_y, cy + r), iterations, mask,
                       inside=lambda ix, iz: (ix - r) ** 2 + (iz - r) ** 2 <= limit)


def smooth_grid(session: EditSession, x0: int, z0: int, size_x: int, size_z: int, low_y: int, high_y: int,
                iterations: int, mask=None, inside=None, tops=None) -> int:
    """//smooth over the columns x0..x0+size_x-1, z0..z0+size_z-1 between
    low_y and high_y. ``inside(ix, iz)`` limits the columns that move (the
    brush's circle); ``tops`` ({(x, z): y}) gives known terrain heights."""
    low_y, high_y = max(session.min_y, low_y), min(session.max_y, high_y)
    terrain = mask if mask is not None else is_terrain
    heights = _terrain_heights(session, x0, z0, size_x, size_z, low_y, high_y, terrain, tops)
    known = ~np.isnan(heights)
    if not known.any():
        return 0
    # Columns with no terrain in range count as the bottom of the range.
    field = np.where(known, heights, low_y - 1).astype(np.float64)
    kernel = _gaussian_kernel()
    for _ in range(max(1, int(iterations))):
        padded = np.pad(field, 2, mode="edge")
        blurred = np.zeros_like(field)
        for kz in range(5):
            for kx in range(5):
                blurred += kernel[kz, kx] * padded[kz:kz + size_z, kx:kx + size_x]
        field = blurred
    return _move_columns(session, x0, z0, heights, field, low_y, high_y, terrain, inside)


def _terrain_heights(session, x0, z0, size_x, size_z, low_y, high_y, terrain, tops=None):
    """float[z, x] of the top terrain block of each column (nan: none in range)."""
    heights = np.full((size_z, size_x), np.nan)
    for iz in range(size_z):
        for ix in range(size_x):
            x, z = x0 + ix, z0 + iz
            if tops is not None:
                y = tops.get((x, z))
                if y is not None and low_y <= y <= high_y:
                    heights[iz, ix] = y
                continue
            for y in range(high_y, low_y - 1, -1):
                block = session.get(x, y, z)
                if block is None:
                    break
                if terrain(block):
                    heights[iz, ix] = y
                    break
    return heights


def _move_columns(session, x0, z0, heights, field, low_y, high_y, terrain, inside=None) -> int:
    """Shift each column up or down so its top goes from ``heights`` to
    ``field`` (rounded); the top layer and a plant on it move along."""
    size_z, size_x = heights.shape
    known = ~np.isnan(heights)
    changed = 0
    for iz in range(size_z):
        for ix in range(size_x):
            if not known[iz, ix] or (inside is not None and not inside(ix, iz)):
                continue
            x, z = x0 + ix, z0 + iz
            old_top = int(heights[iz, ix])
            new_top = int(math.floor(field[iz, ix] + 0.5))
            new_top = max(low_y, min(high_y, new_top))
            if new_top == old_top:
                continue
            column = {y: session.get(x, y, z) for y in range(low_y, high_y + 2)}
            above = column.get(old_top + 1)
            filler = above if above is not None and above.name in FLUID_NAMES else AIR
            # A plant standing on the column moves with its top.
            plant = (above if above is not None and above.name not in AIR_NAMES
                     and above.name not in FLUID_NAMES and not terrain(above) else None)
            shift = new_top - old_top
            if shift > 0:
                # Raise: move the column up from the bottom of the range.
                for y in range(new_top, low_y + shift - 1, -1):
                    source = column.get(y - shift)
                    if source is not None:
                        changed += session.set(x, y, z, source)
            else:
                # Lower: move the column down, then clear above the new top.
                for y in range(low_y, new_top + 1):
                    source = column.get(y - shift)
                    if source is not None:
                        changed += session.set(x, y, z, source)
                for y in range(new_top + 1, old_top + 2 if plant is not None else old_top + 1):
                    changed += session.set(x, y, z, filler)
            if plant is not None and new_top + 1 <= high_y:
                changed += session.set(x, new_top + 1, z, plant)
    return changed


def raise_lower(session: EditSession, center, radius: int, amount: int, mask=None) -> int:
    """WorldPainter's Raise / Lower Terrain: the ground under the brush's
    circle rises (amount > 0) or sinks, most in the middle, smoothly to
    nothing at the edge; the top layer stays on top."""
    cx, cy, cz = center
    r = max(0, int(radius))
    size = 2 * r + 1
    reach = r + abs(int(amount)) + 2
    low_y, high_y = max(session.min_y, cy - reach), min(session.max_y, cy + reach)
    terrain = mask if mask is not None else is_terrain
    heights = _terrain_heights(session, cx - r, cz - r, size, size, low_y, high_y, terrain)
    if np.isnan(heights).all():
        return 0
    offsets = np.arange(-r, r + 1, dtype=np.float64)
    distance = np.sqrt(offsets[None, :] ** 2 + offsets[:, None] ** 2) / (r + 0.5)
    falloff = np.clip(1.0 - distance ** 2, 0.0, 1.0) ** 1.5  # a round hill, flat at the edge
    field = heights + amount * falloff
    field = np.clip(field, low_y, high_y - 1)
    return _move_columns(session, cx - r, cz - r, heights, field, low_y, high_y, terrain,
                         inside=lambda ix, iz: falloff[iz, ix] > 0)


def _solid(state) -> bool:
    return state is not None and state.name not in AIR_NAMES and state.name not in FLUID_NAMES


def erode(session: EditSession, positions, passes: int = 1, mask=None) -> int:
    """FAWE's erode brush: blocks with 3 or more open sides (air or water)
    are worn away; ``passes`` times. Sharp corners and spikes go first."""
    changed = 0
    inside = set(positions)
    for _ in range(max(1, int(passes))):
        worn = []
        for x, y, z in inside:
            block = session.get(x, y, z)
            if not _solid(block) or (mask is not None and not mask(block)):
                continue
            open_sides = sum(not _solid(session.get(x + dx, y + dy, z + dz)) for dx, dy, dz in _NEIGHBORS)
            if open_sides >= 3:
                worn.append((x, y, z, block))
        if not worn:
            break
        for x, y, z, _block in worn:
            # A block under water becomes water, not a hole of air.
            above = session.get(x, y + 1, z)
            changed += session.set(x, y, z, above if above is not None and above.name in FLUID_NAMES else AIR)
    return changed


def grow(session: EditSession, positions, passes: int = 1, pattern=None, rng=None) -> int:
    """FAWE's fill (dilate) brush: air with 4 or more solid sides is filled
    with the most common of those blocks (or the pattern); ``passes`` times.
    Dents and holes close up."""
    changed = 0
    inside = set(positions)
    for _ in range(max(1, int(passes))):
        grown = []
        for x, y, z in inside:
            block = session.get(x, y, z)
            if block is None or _solid(block):
                continue
            around = [session.get(x + dx, y + dy, z + dz) for dx, dy, dz in _NEIGHBORS]
            solid = [state for state in around if _solid(state)]
            if len(solid) >= 4:
                if pattern is not None:
                    grown.append((x, y, z, pattern.pick(rng)))
                else:
                    grown.append((x, y, z, max(set(solid), key=solid.count)))
        if not grown:
            break
        for x, y, z, state in grown:
            changed += session.set(x, y, z, state)
    return changed


_ORE_HOSTS = frozenset(f"minecraft:{name}" for name in (
    "stone", "deepslate", "andesite", "diorite", "granite", "tuff", "netherrack", "end_stone"))


def scatter(session: EditSession, center, radius: int, kind: str, density: float, rng,
            tree_kind: str = "mixed", pattern=None, mask=None) -> int:
    """WorldPainter-style spray: trees or grass and flowers on the ground
    under the brush, or ores (the pattern) here and there in the stone."""
    from daiku.editing import terrain
    cx, cy, cz = center
    r = max(1, int(radius))
    low, high = (cx - r, cy - r, cz - r), (cx + r, cy + r, cz + r)
    if kind == "trees":
        return terrain.plant_trees(session, low, high, tree_kind, density, rng)
    if kind == "plants":
        return terrain.scatter_plants(session, low, high, "mixed", density, rng)
    changed = 0
    limit = (r + 0.5) ** 2
    for dy in range(-r, r + 1):
        for dz in range(-r, r + 1):
            for dx in range(-r, r + 1):
                if dx * dx + dy * dy + dz * dz > limit or rng.random() * 100.0 >= density:
                    continue
                x, y, z = cx + dx, cy + dy, cz + dz
                block = session.get(x, y, z)
                if block is None or not (mask(block) if mask is not None else block.name in _ORE_HOSTS):
                    continue
                changed += session.set(x, y, z, pattern.pick(rng))
    return changed


def topsoil(session: EditSession, positions, pattern, mask, rng, depth: int = 1) -> int:
    """MCEdit's Topsoil brush: ground blocks within ``depth`` of the surface
    (something that is not ground above them) take the pattern."""
    targets = []
    depth = max(1, int(depth))
    for x, y, z in positions:
        block = session.get(x, y, z)
        if block is None or not is_terrain(block) or (mask is not None and not mask(block)):
            continue
        for dy in range(1, depth + 1):
            above = session.get(x, y + dy, z)
            if above is None or not is_terrain(above):
                targets.append((x, y, z))
                break
    return sum(session.set(x, y, z, pattern.pick(rng)) for x, y, z in targets)


def flood_fill(session: EditSession, center, offsets, pattern, rng) -> int:
    """MCEdit's Flood Fill brush: the clicked block and every block of the
    same kind touching it (inside the brush) take the pattern."""
    start = session.get(*center)
    if start is None:
        return 0
    inside = {(center[0] + dx, center[1] + dy, center[2] + dz) for dx, dy, dz in offsets}
    seen = {tuple(center)}
    queue = [tuple(center)]
    region = []
    while queue:
        x, y, z = queue.pop()
        region.append((x, y, z))
        for dx, dy, dz in _NEIGHBORS:
            nxt = (x + dx, y + dy, z + dz)
            if nxt in seen or nxt not in inside:
                continue
            seen.add(nxt)
            if session.get(*nxt) == start:
                queue.append(nxt)
    return sum(session.set(x, y, z, pattern.pick(rng)) for x, y, z in region)


def apply_brush(session: EditSession, mode: str, shape: str, center, radius: int,
                pattern, mask, rng, smooth_iterations: int = 2, own_blocks: bool = True,
                options=None) -> int:
    """``shape`` is a kind name (with ``radius``), a BrushShape or a Stamp.
    A Stamp in fill mode with ``own_blocks`` places its own blocks standing
    on the clicked block; otherwise its blocks' places take the pattern
    (or are erased, painted...) with its middle on the clicked block.
    ``smooth_iterations`` is the mode's strength: smooth passes, topsoil
    depth, how far raise / lower move the ground, erode / grow passes, the
    scatter density (percent). ``options``: scatter's "kind" and "tree"."""
    options = options or {}
    if mode == "smooth":
        return smooth(session, center, radius, smooth_iterations, mask)
    if mode in ("raise", "lower"):
        amount = smooth_iterations if mode == "raise" else -smooth_iterations
        return raise_lower(session, center, radius, amount, mask)
    if mode == "scatter":
        return scatter(session, center, radius, options.get("kind", "trees"), smooth_iterations, rng,
                       options.get("tree", "mixed"), pattern, mask)
    if isinstance(shape, Stamp):
        if mode == "fill" and own_blocks:
            return stamp(session, shape, center, mask, standing=True)
        points = shape.placed(center, standing=False)
        if mode == "flood":
            offsets = (points - np.array(center, dtype=np.int64)).tolist()
            return flood_fill(session, center, offsets, pattern, rng)
        positions = [tuple(p) for p in points.tolist()]
    elif mode == "flood":
        return flood_fill(session, center, shape_offsets(shape, radius), pattern, rng)
    else:
        positions = _brush_positions(center, shape, radius)
    if mode == "topsoil":
        return topsoil(session, positions, pattern, mask, rng, smooth_iterations)
    if mode == "fill":
        return fill(session, positions, pattern, mask, rng)
    if mode == "paint":
        return paint(session, positions, pattern, mask, rng)
    if mode == "replace":
        return replace(session, positions, pattern, mask, rng)
    if mode == "erase":
        return erase(session, positions, mask)
    if mode == "erode":
        return erode(session, positions, smooth_iterations, mask)
    if mode == "grow":
        return grow(session, positions, smooth_iterations, pattern, rng)
    raise ValueError(f"unknown brush mode: {mode}")
