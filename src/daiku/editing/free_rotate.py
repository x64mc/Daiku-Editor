"""Turn a copy around the vertical axis by any angle (not only 90° steps),
for buildings set along a slanted road.

Each layer is turned on its own (floors stay flat). Every block of the new
grid takes the block under its centre in the original (no holes), and then
the usual hand fixes are made automatically:

* walls that end up touching only at corners are closed (no see-through
  diagonal cracks);
* chests, beds, torches, signs, ladders, buttons... are moved, not copied:
  each appears once, and things on a wall are put back against a wall;
* facing blocks (stairs, doors, logs...) point the nearest 90° way; signs,
  banners and heads turn in their 22.5° steps;
* fences, panes, walls, stairs corners and doors are joined up again.
"""
from __future__ import annotations

import copy
import math

import nbtlib
import numpy as np

from daiku.editing.schematic import Schematic, _transform_entity, transform_state
from daiku.world.chunk import BlockState

AIR = BlockState("minecraft:air")
_SIDES = {"north": (0, -1), "south": (0, 1), "west": (-1, 0), "east": (1, 0)}
_OPPOSITE = {"north": "south", "south": "north", "west": "east", "east": "west"}
# On a wall: the block behind them (opposite their facing) holds them up.
_WALL_HUNG = ("wall_torch", "_wall_sign", "_wall_banner", "_wall_head", "_wall_skull", "_wall_fan",
              "minecraft:ladder", "tripwire_hook")
_SMALL = ("torch", "_sign", "_banner", "_button", "lever", "ladder", "rail", "_carpet", "_pressure_plate",
          "flower_pot", "potted_", "_head", "_skull", "candle", "lantern", "tripwire", "redstone_wire",
          "_coral_fan", "snow", "_sapling", "_flower", "grass", "fern", "vine")


def _name(state):
    return state.name


def _wall_hung(state) -> bool:
    name = state.name
    if name.endswith(("_button", ":lever")) or name == "minecraft:lever":
        return dict(state.properties).get("face") == "wall"
    return name.endswith(_WALL_HUNG) or name == "minecraft:ladder"


def _snapped_state(state, turns, steps16):
    """The state pointing the nearest 90° way (rotation=0..15: 22.5° steps)."""
    new = state
    for _ in range(turns):
        new = transform_state(new, "rotate")
    props = dict(state.properties)
    if "rotation" in props and str(props["rotation"]).isdigit():
        fixed = dict(new.properties)
        fixed["rotation"] = str((int(props["rotation"]) - steps16) % 16)
        new = BlockState(new.name, tuple(sorted(fixed.items())))
    return new


def rotated_size(size, degrees):
    width, height, length = size
    c, s = abs(math.cos(math.radians(degrees))), abs(math.sin(math.radians(degrees)))
    return (max(1, math.ceil(width * c + length * s - 1e-6)), height,
            max(1, math.ceil(width * s + length * c - 1e-6)))


def rotate_y(schematic: Schematic, degrees: float, block_shapes=None, close_gaps=True,
             reattach=True) -> Schematic:
    """A new Schematic turned ``degrees`` counter-clockwise seen from above
    (the same way as the 90° Turn: north goes to west)."""
    degrees = float(degrees) % 360.0
    blocks = schematic.blocks
    height, length, width = blocks.shape
    theta = math.radians(degrees)
    c, s = math.cos(theta), math.sin(theta)
    if abs(c) < 1e-9:
        c = 0.0
    if abs(s) < 1e-9:
        s = 0.0
    turns = int(round(degrees / 90.0)) % 4
    steps16 = int(round(degrees / 22.5))
    new_width, _h, new_length = rotated_size(schematic.size, degrees)
    src_cx, src_cz = width / 2.0, length / 2.0
    dst_cx, dst_cz = new_width / 2.0, new_length / 2.0

    def forward(x, z):
        """Source point -> destination point (continuous)."""
        dx, dz = x - src_cx, z - src_cz
        return c * dx + s * dz + dst_cx, -s * dx + c * dz + dst_cz

    # ---- palette: snapped states, plus air ----
    palette = [_snapped_state(state, turns, steps16) for state in schematic.palette]
    air = next((i for i, st in enumerate(palette) if st.name == "minecraft:air"), None)
    if air is None:
        palette.append(AIR)
        air = len(palette) - 1
    count = len(palette)
    names = [st.name for st in schematic.palette] + ["minecraft:air"] * (count - len(schematic.palette))
    shapes = block_shapes or {}
    small = np.array([n.endswith(_SMALL) or ":" + n.split(":")[-1] in _SMALL
                      or shapes.get(n) == "cross" for n in names], dtype=bool)
    small[air] = False
    hung = np.array([_wall_hung(st) for st in schematic.palette] + [False] * (count - len(schematic.palette)),
                    dtype=bool)
    is_bed = np.array([n.endswith("_bed") for n in names], dtype=bool)
    is_door = np.array([(n.endswith("_door") and not n.endswith("trapdoor")) or n.endswith("_fence_gate")
                        for n in names], dtype=bool)
    is_air = np.array([n in ("minecraft:air", "minecraft:cave_air", "minecraft:void_air") for n in names],
                      dtype=bool)

    # Blocks moved one by one: block entities, wall-hung things, beds.
    entity_at = {tuple(int(v) for v in pos): tag for pos, tag in schematic.block_entities}
    point_src = np.zeros(blocks.shape, dtype=bool)
    if hung.any() or is_bed.any() or is_door.any():
        point_src |= (hung | is_bed | is_door)[blocks]
    for (x, y, z) in entity_at:
        if 0 <= x < width and 0 <= y < height and 0 <= z < length:
            point_src[y, z, x] = True

    # ---- every destination column samples the source under its centre ----
    gx, gz = np.meshgrid(np.arange(new_width) + 0.5 - dst_cx, np.arange(new_length) + 0.5 - dst_cz)
    sx = np.floor(c * gx - s * gz + src_cx).astype(np.int64)   # inverse of forward()
    sz = np.floor(s * gx + c * gz + src_cz).astype(np.int64)
    inside = (sx >= 0) & (sx < width) & (sz >= 0) & (sz < length)
    sxc, szc = np.clip(sx, 0, width - 1), np.clip(sz, 0, length - 1)
    out = blocks[:, szc, sxc].astype(np.int64)          # [y][z'][x']
    moved = point_src[:, szc, sxc]
    out[:, ~inside] = air
    out[moved] = air
    exact = degrees % 90.0 == 0.0

    # ---- doors and gates: once each, set into the wall, a way through kept ----
    keep_clear = np.zeros(out.shape, dtype=bool)
    ys, zs, xs = np.nonzero(point_src & is_door[blocks])
    for y, z, x in zip(ys.tolist(), zs.tolist(), xs.tolist()):
        index = int(blocks[y, z, x])
        if dict(schematic.palette[index].properties).get("half") == "upper":
            continue  # goes with its lower half
        fx, fz = forward(x + 0.5, z + 0.5)
        fx, fz = min(max(int(math.floor(fx)), 0), new_width - 1), min(max(int(math.floor(fz)), 0), new_length - 1)
        column = [(y, index)]
        if y + 1 < height and is_door[int(blocks[y + 1, z, x])] and names[int(blocks[y + 1, z, x])] == names[index]:
            column.append((y + 1, int(blocks[y + 1, z, x])))
        facing = dict(palette[index].properties).get("facing", "north")
        dx, dz = _SIDES.get(facing, (0, -1))
        for cy, cindex in column:
            out[cy, fz, fx] = cindex
            keep_clear[cy, fz, fx] = True
            for sx_, sz_ in ((fx + dx, fz + dz), (fx - dx, fz - dz)):
                if 0 <= sx_ < new_width and 0 <= sz_ < new_length:
                    if not small[out[cy, sz_, sx_]] and not keep_clear[cy, sz_, sx_]:
                        out[cy, sz_, sx_] = air
                    keep_clear[cy, sz_, sx_] = True

    # ---- close corner-only cracks in walls ----
    filled = 0
    if close_gaps and not exact and new_width > 1 and new_length > 1:
        solid = ~(small | is_air | is_bed)[out]
        empty = (out == air) & ~keep_clear
        zz, xx = np.meshgrid(np.arange(new_length - 1), np.arange(new_width - 1), indexing="ij")
        for a, b, e1, e2 in (((0, 0), (1, 1), (0, 1), (1, 0)), ((0, 1), (1, 0), (0, 0), (1, 1))):
            def at(arr, d):
                return arr[:, d[0]:d[0] + new_length - 1, d[1]:d[1] + new_width - 1]
            crack = at(solid, a) & at(solid, b) & ~at(solid, e1) & ~at(solid, e2)
            if not crack.any():
                continue
            # Fill the empty corner nearer the middle (the inside of a wall).
            d1 = (zz + e1[0] + 0.5 - dst_cz) ** 2 + (xx + e1[1] + 0.5 - dst_cx) ** 2
            d2 = (zz + e2[0] + 0.5 - dst_cz) ** 2 + (xx + e2[1] + 0.5 - dst_cx) ** 2
            pick_first = np.broadcast_to(d1 <= d2, crack.shape)
            for choose, e in ((pick_first, e1), (~pick_first, e2)):
                where = crack & choose & at(empty, e)
                if not where.any():
                    continue
                ys, zs, xs = np.nonzero(where)
                # The wall's own block: not a door from the other corner.
                first, second = at(out, a)[ys, zs, xs], at(out, b)[ys, zs, xs]
                material = np.where(is_door[first], second, first)
                keep = ~is_door[material]
                out[ys[keep], zs[keep] + e[0], xs[keep] + e[1]] = material[keep]
                filled += int(keep.sum())
            solid = ~(small | is_air | is_bed)[out]
            empty = (out == air) & ~keep_clear

    # ---- move the one-of-a-kind blocks ----
    new_entities = []

    def free_spot(y, x, z):
        if 0 <= x < new_width and 0 <= z < new_length and out[y, z, x] == air and not keep_clear[y, z, x]:
            return x, z
        for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nx, nz = x + dx, z + dz
            if 0 <= nx < new_width and 0 <= nz < new_length and out[y, nz, nx] == air:
                return nx, nz
        return None

    def put(y, x, z, index, source_pos):
        out[y, z, x] = index
        tag = entity_at.get(source_pos)
        if tag is not None:
            data = copy.deepcopy(tag)
            new_entities.append(((x, y, z), data))

    ys, zs, xs = np.nonzero(point_src & ~is_door[blocks])
    for y, z, x in zip(ys.tolist(), zs.tolist(), xs.tolist()):
        index = int(blocks[y, z, x])
        props = dict(schematic.palette[index].properties)
        if is_bed[index]:
            if props.get("part") != "foot":
                continue  # placed with its foot
            fx, fz = forward(x + 0.5, z + 0.5)
            fx, fz = int(math.floor(fx)), int(math.floor(fz))
            facing = dict(palette[index].properties).get("facing", "north")
            hdx, hdz = _SIDES.get(facing, (0, -1))
            sdx, sdz = _SIDES.get(props.get("facing", "north"), (0, -1))
            head_src = (x + sdx, y, z + sdz)
            spots = [(fx, fz), (fx - hdx, fz - hdz), (fx + hdz, fz - hdx), (fx - hdz, fz + hdx)]
            for bx, bz in spots:
                hx, hz = bx + hdx, bz + hdz
                if all(0 <= px < new_width and 0 <= pz < new_length and out[y, pz, px] == air
                       for px, pz in ((bx, bz), (hx, hz))):
                    put(y, bx, bz, index, (x, y, z))
                    hs = head_src
                    if 0 <= hs[0] < width and 0 <= hs[2] < length and is_bed[int(blocks[hs[1], hs[2], hs[0]])]:
                        put(y, hx, hz, int(blocks[hs[1], hs[2], hs[0]]), hs)
                    break
            continue
        fx, fz = forward(x + 0.5, z + 0.5)
        spot = free_spot(y, int(math.floor(fx)), int(math.floor(fz)))
        if spot is not None:
            put(y, spot[0], spot[1], index, (x, y, z))

    # ---- things on walls go back against a wall ----
    reattached = dropped = 0
    if reattach and not exact:
        solid = ~(small | is_air | is_bed)[out]
        ys, zs, xs = np.nonzero(hung[out])
        for y, z, x in zip(ys.tolist(), zs.tolist(), xs.tolist()):
            state = palette[int(out[y, z, x])]
            props = dict(state.properties)
            facing = props.get("facing")
            if facing not in _SIDES:
                continue

            def holds(direction):
                dx, dz = _SIDES[direction]
                nx, nz = x + dx, z + dz
                return 0 <= nx < new_width and 0 <= nz < new_length and bool(solid[y, nz, nx])
            behind = _OPPOSITE[facing]
            if holds(behind):
                continue
            # The nearest other side with a wall: either neighbour of the
            # old one first, the far side last.
            left = {"north": "west", "west": "south", "south": "east", "east": "north"}[behind]
            right = _OPPOSITE[left]
            for side in (left, right, facing):
                if holds(side):
                    props["facing"] = _OPPOSITE[side]
                    new_state = BlockState(state.name, tuple(sorted(props.items())))
                    if new_state not in palette:
                        palette.append(new_state)
                    out[y, z, x] = palette.index(new_state)
                    reattached += 1
                    break
            else:
                out[y, z, x] = air
                new_entities[:] = [(p, t) for p, t in new_entities if p != (x, y, z)]
                dropped += 1

    # ---- entities: exact positions, turned by the exact angle ----
    entities = []
    for (ex, ey, ez), tag in schematic.entities:
        data = tag
        for _ in range(turns):  # which wall a frame or painting hangs on
            _p, data = _transform_entity((ex, ey, ez), data, "rotate", schematic.size, lambda a, b, cc: (a, b, cc))
        data = copy.deepcopy(data)
        data.pop("mcedit_next:original", None)  # turned: the kept original no longer matches
        nx, nz = forward(ex, ez)

        def set_yaw(entity):
            rotation = entity.get("Rotation")
            if rotation is not None and len(rotation) == 2:
                yaw = (float(rotation[0]) - degrees + turns * 90.0) % 360.0  # _transform_entity turned 90s
                entity["Rotation"] = nbtlib.List[nbtlib.Float]([nbtlib.Float(yaw), nbtlib.Float(float(rotation[1]))])
            for rider in entity.get("Passengers") or ():
                set_yaw(rider)
        set_yaw(data)
        if all(key in data for key in ("TileX", "TileY", "TileZ")):
            data["TileX"], data["TileZ"] = nbtlib.Int(int(math.floor(nx))), nbtlib.Int(int(math.floor(nz)))
        if "block_pos" in data:
            bp = [int(v) for v in data["block_pos"]]
            data["block_pos"] = nbtlib.IntArray([int(math.floor(nx)), bp[1], int(math.floor(nz))])
        entities.append(((nx, ey, nz), data))

    used = out.max() + 1 if out.size else 1
    dtype = np.uint16 if max(used, len(palette)) < 65536 else np.uint32
    result = Schematic(out.astype(dtype), palette, new_entities, schematic.origin, schematic.version + 1,
                       schematic.name, entities=entities)
    from daiku.editing.shapes import update_shapes
    update_shapes(result, block_shapes)
    result.fix_report = {"gaps_closed": filled, "reattached": reattached, "dropped": dropped}
    return result


# ---------------------------------------------------------------- 3 axes

def _axis_matrix(axis, degrees):
    """Turns with the same sense as the 90° buttons: Y north->west (Turn Y),
    X up->south (Roll X), Z up->west (Roll Z)."""
    t = math.radians(degrees)
    c, s = math.cos(t), math.sin(t)
    if axis == "y":
        return np.array(((c, 0, s), (0, 1, 0), (-s, 0, c)))
    if axis == "x":
        return np.array(((1, 0, 0), (0, c, -s), (0, s, c)))
    return np.array(((c, -s, 0), (s, c, 0), (0, 0, 1)))


def turn_matrix(ax, ay, az):
    """Tilt around X, then Z, then turn around Y (in that order)."""
    return _axis_matrix("y", ay) @ _axis_matrix("z", az) @ _axis_matrix("x", ax)


_CUBE_TURNS = None


def _cube_turns():
    """The 24 quarter-turn rotations: {matrix: kinds to apply in order}."""
    global _CUBE_TURNS
    if _CUBE_TURNS is None:
        gens = {"rotate": np.rint(_axis_matrix("y", 90)).astype(int),
                "roll": np.rint(_axis_matrix("x", 90)).astype(int)}
        start = np.eye(3, dtype=int)
        found = {start.tobytes(): (start, [])}
        queue = [start]
        while queue:
            m = queue.pop(0)
            for kind, g in gens.items():
                n = g @ m
                key = n.tobytes()
                if key not in found:
                    found[key] = (n, found[m.tobytes()][1] + [kind])
                    queue.append(n)
        # Upside-down turns are written as a flip (and a mirror) rather than
        # two rolls: rolling a slab or stair sideways is refused, which kept
        # them as they were; a flip turns top and bottom halves over.
        upside_down = np.diag((1, -1, -1))  # 180° around X = flip + mirror_z
        turn = np.eye(3, dtype=int)
        for k in range(4):
            m = turn @ upside_down
            found[m.tobytes()] = (m, ["flip", "mirror_z"] + ["rotate"] * k)
            turn = gens["rotate"] @ turn
        _CUBE_TURNS = list(found.values())
    return _CUBE_TURNS


def _close_plane_cracks(out, solid_of, empty_of, keep_door, center_a, center_b):
    """Close corner-only contacts in the planes of the last two axes of
    ``out`` (a view: writes go to the real array). Returns blocks added."""
    _n, size_a, size_b = out.shape
    if size_a < 2 or size_b < 2:
        return 0
    filled = 0
    aa, bb = np.meshgrid(np.arange(size_a - 1), np.arange(size_b - 1), indexing="ij")
    for a, b, e1, e2 in (((0, 0), (1, 1), (0, 1), (1, 0)), ((0, 1), (1, 0), (0, 0), (1, 1))):
        solid, empty = solid_of(out), empty_of(out)

        def at(arr, d):
            return arr[:, d[0]:d[0] + size_a - 1, d[1]:d[1] + size_b - 1]
        crack = at(solid, a) & at(solid, b) & ~at(solid, e1) & ~at(solid, e2)
        if not crack.any():
            continue
        d1 = (aa + e1[0] + 0.5 - center_a) ** 2 + (bb + e1[1] + 0.5 - center_b) ** 2
        d2 = (aa + e2[0] + 0.5 - center_a) ** 2 + (bb + e2[1] + 0.5 - center_b) ** 2
        pick_first = np.broadcast_to(d1 <= d2, crack.shape)
        for choose, e in ((pick_first, e1), (~pick_first, e2)):
            where = crack & choose & at(empty, e)
            if not where.any():
                continue
            ks, as_, bs = np.nonzero(where)
            first, second = at(out, a)[ks, as_, bs], at(out, b)[ks, as_, bs]
            material = np.where(keep_door[first], second, first)
            keep = ~keep_door[material]
            out[ks[keep], as_[keep] + e[0], bs[keep] + e[1]] = material[keep]
            filled += int(keep.sum())
            empty = empty_of(out)
    return filled


def rotate_xyz(schematic: Schematic, ax: float, ay: float, az: float, block_shapes=None,
               close_gaps=True) -> Schematic:
    """Turned by any angle around X, Z and Y (tilts for slopes, bridges,
    ramps). With no tilt this is rotate_y, with all of its fixes."""
    ax, ay, az = (float(v) % 360.0 for v in (ax, ay, az))
    if ax == 0.0 and az == 0.0:
        return rotate_y(schematic, ay, block_shapes)
    blocks = schematic.blocks
    height, length, width = blocks.shape
    R = turn_matrix(ax, ay, az)
    R[np.abs(R) < 1e-12] = 0.0
    exact = all(v % 90.0 == 0.0 for v in (ax, ay, az))
    Rinv = R.T
    src_c = np.array((width / 2.0, height / 2.0, length / 2.0))
    corners = np.array([(x, y, z) for x in (0, width) for y in (0, height) for z in (0, length)], float) - src_c
    turned = corners @ R.T
    extent = turned.max(axis=0) - turned.min(axis=0)
    new_w, new_h, new_l = (max(1, math.ceil(v - 1e-6)) for v in extent)
    dst_c = np.array((new_w / 2.0, new_h / 2.0, new_l / 2.0))

    # Facing blocks point the nearest quarter-turn way.
    best = max(_cube_turns(), key=lambda item: float(np.trace(item[0].T @ R)))
    kinds = best[1]

    def snapped(state):
        for kind in kinds:
            state = transform_state(state, kind)
        return state
    palette = [snapped(state) for state in schematic.palette]
    air = next((i for i, st in enumerate(palette) if st.name == "minecraft:air"), None)
    if air is None:
        palette.append(AIR)
        air = len(palette) - 1
    count = len(palette)
    names = [st.name for st in schematic.palette] + ["minecraft:air"] * (count - len(schematic.palette))
    shapes = block_shapes or {}
    small = np.array([n.endswith(_SMALL) or shapes.get(n) == "cross" for n in names], dtype=bool)
    small[air] = False
    is_air = np.array([n in ("minecraft:air", "minecraft:cave_air", "minecraft:void_air") for n in names], dtype=bool)
    one_of = np.array([n.endswith(("_bed", "_door")) or n.endswith("_fence_gate") for n in names], dtype=bool)
    one_of |= np.array([_wall_hung(st) for st in schematic.palette] + [False] * (count - len(schematic.palette)),
                       dtype=bool)
    is_door = np.array([n.endswith("_door") and not n.endswith("trapdoor") for n in names], dtype=bool)
    entity_at = {tuple(int(v) for v in pos): tag for pos, tag in schematic.block_entities}
    point_src = one_of[blocks]
    for (x, y, z) in entity_at:
        if 0 <= x < width and 0 <= y < height and 0 <= z < length:
            point_src[y, z, x] = True

    # Every new block takes the old block under its centre, a layer at a time.
    out = np.full((new_h, new_l, new_w), air, dtype=np.int64)
    gx, gz = np.meshgrid(np.arange(new_w) + 0.5 - dst_c[0], np.arange(new_l) + 0.5 - dst_c[2])
    for y in range(new_h):
        gy = y + 0.5 - dst_c[1]
        sx = np.floor(Rinv[0, 0] * gx + Rinv[0, 1] * gy + Rinv[0, 2] * gz + src_c[0]).astype(np.int64)
        sy = np.floor(Rinv[1, 0] * gx + Rinv[1, 1] * gy + Rinv[1, 2] * gz + src_c[1]).astype(np.int64)
        sz = np.floor(Rinv[2, 0] * gx + Rinv[2, 1] * gy + Rinv[2, 2] * gz + src_c[2]).astype(np.int64)
        inside = (sx >= 0) & (sx < width) & (sy >= 0) & (sy < height) & (sz >= 0) & (sz < length)
        if not inside.any():
            continue
        layer = np.full(gx.shape, air, dtype=np.int64)
        picked = blocks[sy[inside], sz[inside], sx[inside]].astype(np.int64)
        moved = point_src[sy[inside], sz[inside], sx[inside]]
        picked[moved] = air
        layer[inside] = picked
        out[y] = layer

    filled = 0
    if close_gaps and not exact:
        def solid_of(arr):
            return ~(small | is_air)[arr]

        def empty_of(arr):
            return arr == air
        # Cracks in the floors (Y layers) and in both upright planes.
        filled += _close_plane_cracks(out, solid_of, empty_of, is_door, dst_c[2], dst_c[0])
        filled += _close_plane_cracks(np.moveaxis(out, 1, 0), solid_of, empty_of, is_door, dst_c[1], dst_c[0])
        filled += _close_plane_cracks(np.moveaxis(out, 2, 0), solid_of, empty_of, is_door, dst_c[1], dst_c[2])

    # One-of-a-kind blocks are moved once each, with their contents.
    new_entities = []
    ys, zs, xs = np.nonzero(point_src)
    for y, z, x in zip(ys.tolist(), zs.tolist(), xs.tolist()):
        p = R @ (np.array((x + 0.5, y + 0.5, z + 0.5)) - src_c) + dst_c
        fx, fy, fz = (int(math.floor(v)) for v in p)
        for dx, dy, dz in ((0, 0, 0), (1, 0, 0), (-1, 0, 0), (0, 0, 1), (0, 0, -1), (0, 1, 0), (0, -1, 0)):
            nx, ny, nz = fx + dx, fy + dy, fz + dz
            if 0 <= nx < new_w and 0 <= ny < new_h and 0 <= nz < new_l and out[ny, nz, nx] == air:
                out[ny, nz, nx] = int(blocks[y, z, x])
                tag = entity_at.get((x, y, z))
                if tag is not None:
                    new_entities.append(((nx, ny, nz), copy.deepcopy(tag)))
                break

    entities = []
    for (ex, ey, ez), tag in schematic.entities:
        p = R @ (np.array((ex, ey, ez), float) - src_c) + dst_c
        data = copy.deepcopy(tag)

        def set_yaw(entity):
            rotation = entity.get("Rotation")
            if rotation is not None and len(rotation) == 2:
                yaw = (float(rotation[0]) - ay) % 360.0
                entity["Rotation"] = nbtlib.List[nbtlib.Float]([nbtlib.Float(yaw), nbtlib.Float(float(rotation[1]))])
            for rider in entity.get("Passengers") or ():
                set_yaw(rider)
        set_yaw(data)
        for keys in (("TileX", "TileY", "TileZ"),):
            if all(k in data for k in keys):
                for k, v in zip(keys, p):
                    data[k] = nbtlib.Int(int(math.floor(v)))
        if "block_pos" in data:
            data["block_pos"] = nbtlib.IntArray([int(math.floor(v)) for v in p])
        entities.append(((float(p[0]), float(p[1]), float(p[2])), data))

    dtype = np.uint16 if len(palette) < 65536 else np.uint32
    result = Schematic(out.astype(dtype), palette, new_entities, schematic.origin, schematic.version + 1,
                       schematic.name, entities=entities)
    from daiku.editing.shapes import update_shapes
    update_shapes(result, block_shapes)
    result.fix_report = {"gaps_closed": filled, "reattached": 0, "dropped": 0}
    return result


def align_angles(a, b, follow_slope=False):
    """(ax, ay, az) that lay the copy's X axis along a -> b (block
    positions): the turn around Y, and with follow_slope the tilt too."""
    dx, dy, dz = (b[i] - a[i] for i in range(3))
    horizontal = math.hypot(dx, dz)
    if horizontal < 1e-9:
        return 0.0, 0.0, 0.0
    ay = round(math.degrees(math.atan2(-dz, dx)), 2) % 360.0
    az = round(math.degrees(math.atan2(dy, horizontal)), 2) % 360.0 if follow_slope else 0.0
    return 0.0, ay, az
