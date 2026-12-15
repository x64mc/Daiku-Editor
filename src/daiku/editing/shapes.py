"""Neighbour-dependent block states for blocks read from pre-1.13 files.

A 1.12 .schematic stores only an id and 4 data bits: how a fence, pane,
iron bars or wall connects, a stair's corner shape, a door's hinge (kept in
its upper half), the kind of a tall flower's upper half, or which chests
form a double chest are not stored; the game works them out from the
neighbours when it loads old chunks (Block.updateShape). Without that, iron
bars stand apart as posts and walls (up=false, no sides) have no shape at
all. ``update_shapes`` does the same work on an imported schematic, with
the rules of FenceBlock, IronBarsBlock, WallBlock, FenceGateBlock,
RedStoneWireBlock, StairBlock, DoorBlock, DoublePlantBlock and ChestBlock,
and (``_update_more``) snowy grass, note block instruments, tripwire,
chorus plants, huge mushroom faces, vines, hanging moss, the heads of
kelp and vines, pointed dripstone, scaffolding and leaves' distance to a log.
"""
from __future__ import annotations

import numpy as np

from daiku.world.chunk import BlockState

# Horizontal directions as (name, dx, dz); clockwise seen from above.
DIRS = (("north", 0, -1), ("east", 1, 0), ("south", 0, 1), ("west", -1, 0))
_INDEX = {name: i for i, (name, _dx, _dz) in enumerate(DIRS)}
_OPPOSITE = (2, 3, 0, 1)
_CLOCKWISE = (1, 2, 3, 0)
_COUNTER = (3, 0, 1, 2)

# Block.isExceptionForConnection: full blocks that nothing attaches to.
_EXCEPTIONS = ("_leaves", "barrier", "carved_pumpkin", "jack_o_lantern", "melon", "pumpkin", "shulker_box")
# Not full cubes, by name, for when the game's models are not at hand.
_PARTIAL = ("_slab", "_stairs", "_fence", "_fence_gate", "_wall", "_pane", "_bars", "_door", "_trapdoor",
            "_sign", "_banner", "_button", "_pressure_plate", "_carpet", "torch", "rail", "_sapling", "ladder",
            "vine", "lever", "_bed", "chest", "cake", "cactus", "farmland", "dirt_path", "soul_sand", "snow",
            "_head", "_skull", "flower_pot", "potted_", "anvil", "cauldron", "hopper", "brewing_stand",
            "enchanting_table", "end_portal_frame", "daylight_detector", "repeater", "comparator", "redstone_wire",
            "lily_pad", "cobweb", "fire", "portal", "water", "lava", "air", "grass", "fern", "bush", "flower",
            "tulip", "poppy", "dandelion", "orchid", "allium", "bluet", "daisy", "mushroom", "wheat", "carrots",
            "potatoes", "beetroots", "_stem", "sugar_cane", "dead_bush", "nether_wart", "cocoa", "tripwire",
            "lilac", "peony", "rose_bush", "sunflower", "chorus_", "end_rod", "lantern", "bell", "scaffolding")
# BlockTags.WALL_POST_OVERRIDE: a wall under these keeps its post.
_POST_OVERRIDE = ("torch", "_sign", "_banner", "_pressure_plate")
_DOUBLE_PLANTS = {"minecraft:sunflower", "minecraft:lilac", "minecraft:rose_bush", "minecraft:peony",
                  "minecraft:tall_grass", "minecraft:large_fern"}


def _kind(name: str) -> str | None:
    if name.endswith("_wall") and not name.endswith(("_sign", "_banner", "_wall_torch", "_wall_head",
                                                     "_wall_skull", "_wall_fan")):
        return "wall"
    if name.endswith(("_pane", "_bars")):  # iron bars and the copper bars of 1.21.9
        return "pane"
    if name.endswith("_fence"):
        return "fence"
    return None


def _full_cube_test(block_shapes):
    if block_shapes:
        def full(name):
            return block_shapes.get(name) not in ("cross", "model") and not name.endswith(
                ("air", ":water", ":lava", "_portal", ":fire", ":light"))
    else:
        def full(name):
            return not any(part in name for part in _PARTIAL)
    return full


def update_shapes(schematic, block_shapes=None, keep_sides=False, chests=True, more=True):
    """Recompute neighbour-dependent states in place of the schematic's
    blocks. Returns how many blocks changed. ``block_shapes`` is the
    textures' {name: "cross"/"model"} map (anything else is a full cube).
    ``keep_sides`` (after a flip) keeps which sides connect, as blocks
    outside the schematic are not known, and works out only wall heights
    and posts, which depend on the block above. ``chests=False`` leaves
    single chests apart (a neighbour update in the game never pairs them;
    only placing one by hand does). ``more=False`` leaves out the states
    of ``_update_more`` (drawing an old chunk: the old game draws those
    blocks from their stored data)."""
    full_cube = _full_cube_test(block_shapes)
    palette = list(schematic.palette)
    blocks = schematic.blocks
    count = len(palette)
    props = [dict(state.properties) for state in palette]

    # Per palette entry (one extra entry = air, for outside the schematic).
    kind = [_kind(state.name) for state in palette] + [None]
    sturdy = np.zeros((count + 1, 4), dtype=bool)  # the face toward each direction is full
    wall = np.zeros(count + 1, dtype=bool)
    pane = np.zeros(count + 1, dtype=bool)
    fence_group = np.zeros(count + 1, dtype=np.int8)  # 1 wooden, 2 nether brick
    gate_axis = np.zeros(count + 1, dtype=np.int8)  # 1: facing along x, 2: along z
    post_override = np.zeros(count + 1, dtype=bool)
    full = np.zeros(count + 1, dtype=bool)
    for i, state in enumerate(palette):
        name, p = state.name, props[i]
        exception = any(part in name for part in _EXCEPTIONS)
        if full_cube(name):
            full[i] = True
            if not exception:
                sturdy[i, :] = True
        elif name.endswith("_slab") and p.get("type") == "double":
            full[i] = sturdy[i, :] = True
        elif name.endswith("_stairs") and p.get("facing") in _INDEX:
            sturdy[i, _INDEX[p["facing"]]] = True  # the tall back of the stair
        wall[i] = kind[i] == "wall"
        pane[i] = kind[i] == "pane"
        if kind[i] == "fence":
            fence_group[i] = 2 if name == "minecraft:nether_brick_fence" else 1
        if name.endswith("_fence_gate"):
            gate_axis[i] = 1 if p.get("facing") in ("east", "west") else 2
        post_override[i] = any(part in name for part in _POST_OVERRIDE)

    changed = 0
    targets = np.array([k is not None for k in kind])
    if targets[:count].any():
        changed += _update_connections(schematic, kind, props, sturdy, wall, pane,
                                       fence_group, gate_axis, post_override, full, keep_sides)
    if keep_sides:
        return changed
    if any(state.name == "minecraft:redstone_wire" for state in schematic.palette):
        changed += _update_redstone(schematic, full_cube)
    changed += _update_pointwise(schematic, list(schematic.palette), [dict(s.properties) for s in schematic.palette],
                                 chests)
    if more:
        changed += _update_more(schematic, full_cube)
    return changed


# ---- Redstone wire (RedStoneWireBlock.getConnectionState) ----

# Full blocks that do not conduct redstone (isRedstoneConductor = never).
_NOT_CONDUCTORS = ("glass", "_leaves", "redstone_block", "observer", "piston", "beacon", "sea_lantern",
                   "glowstone")
# Block.isSignalSource: wire connects to these from any side.
_SIGNAL_SOURCES = ("redstone_torch", "redstone_wall_torch", "lever", "_button", "_pressure_plate",
                   "redstone_block", "daylight_detector", "tripwire_hook", "trapped_chest", "comparator",
                   "detector_rail", "sculk_sensor", "target", "lectern", "lightning_rod")


def _redstone_tables(palette, full_cube):
    n = len(palette) + 1  # last: outside the schematic (air)
    wire = np.zeros(n, dtype=bool)
    conductor = np.zeros(n, dtype=bool)
    holds_wire = np.zeros(n, dtype=bool)  # wire can lie on top (sturdy top, hopper, trapdoor)
    face = np.zeros((n, 4), dtype=bool)  # full face toward each direction
    source = np.zeros((n, 4), dtype=bool)  # shouldConnectTo(state, direction)
    for i, state in enumerate(palette):
        name, p = state.name, dict(state.properties)
        short = name.split(":", 1)[-1]
        cube = full_cube(name)
        wire[i] = short == "redstone_wire"
        conductor[i] = cube and not any(part in short for part in _NOT_CONDUCTORS)
        holds_wire[i] = cube or short == "hopper" or short.endswith("_trapdoor") \
            or (short.endswith("_slab") and p.get("type") in ("top", "double")) \
            or (short.endswith("_stairs") and p.get("half") == "top")
        if cube or (short.endswith("_slab") and p.get("type") == "double"):
            face[i, :] = True
        elif short.endswith("_stairs") and p.get("facing") in _INDEX:
            face[i, _INDEX[p["facing"]]] = True
        if wire[i] or any(part in short for part in _SIGNAL_SOURCES):
            source[i, :] = True
        elif short == "repeater" and p.get("facing") in _INDEX:
            f = _INDEX[p["facing"]]
            source[i, f] = source[i, _OPPOSITE[f]] = True
        elif short == "observer" and p.get("facing") in _INDEX:
            source[i, _INDEX[p["facing"]]] = True
    return wire, conductor, holds_wire, face, source


def _find(blocks, wanted):
    """(ys, zs, xs) of the blocks whose palette index is wanted[index]
    (bool per entry), in y, z, x order: scanned a few layers at a time, so
    a box of hundreds of millions of blocks needs no full-size masks."""
    height, length, width = blocks.shape
    step = max(1, (8 << 20) // max(1, length * width))
    found = []
    for y0 in range(0, height, step):
        ys, zs, xs = np.nonzero(wanted[blocks[y0:y0 + step]])
        if ys.size:
            found.append((ys + y0, zs, xs))
    if not found:
        empty = np.zeros(0, dtype=np.int64)
        return empty, empty, empty
    return tuple(np.concatenate([part[k] for part in found]).astype(np.int64) for k in range(3))


def _gather(blocks, ys, zs, xs, outside):
    """Palette indices at the given positions; ``outside`` beyond the box."""
    height, length, width = blocks.shape
    inside = (ys >= 0) & (ys < height) & (zs >= 0) & (zs < length) & (xs >= 0) & (xs < width)
    out = np.full(ys.shape, outside, dtype=np.int64)
    out[inside] = blocks[ys[inside], zs[inside], xs[inside]]
    return out


def _update_redstone(schematic, full_cube):
    palette = list(schematic.palette)
    blocks = schematic.blocks
    count = len(palette)
    wire, conductor, holds_wire, face, source = _redstone_tables(palette, full_cube)
    where = _find(blocks, wire[:count])
    ys, zs, xs = where
    if not ys.size:
        return 0
    at = lambda dx, dz, dy=0: _gather(blocks, ys + dy, zs + dz, xs + dx, count)  # noqa: E731
    open_above = ~conductor[at(0, 0, 1)]
    side = np.zeros((4, ys.size), dtype=np.int8)  # 0 none, 1 side, 2 up
    for d, (_name, dx, dz) in enumerate(DIRS):
        nb = at(dx, dz)
        climbs = open_above & holds_wire[nb] & wire[at(dx, dz, 1)]
        flat = source[nb, d] | (~conductor[nb] & wire[at(dx, dz, -1)])
        side[d] = np.where(climbs, np.where(face[nb, _OPPOSITE[d]], 2, 1), np.where(flat, 1, 0))
    # A wire with one connection reaches across; a dot (no connection) stays a dot.
    on = side > 0
    ns_none, ew_none = ~on[0] & ~on[2], ~on[1] & ~on[3]
    dot = ns_none & ew_none
    for d, other_none in ((0, ew_none), (2, ew_none), (1, ns_none), (3, ns_none)):
        side[d] = np.where(~on[d] & other_none & ~dot, 1, side[d])

    codes = np.zeros(ys.size, dtype=np.int64)
    for d in range(4):
        codes |= side[d].astype(np.int64) << (2 * d)
    names = ("none", "side", "up")

    def make(_block, p, code):
        for d, (name, _dx, _dz) in enumerate(DIRS):
            p[name] = names[code >> (2 * d) & 3]
        return p
    return _apply_codes(schematic, where, codes, 8, make)


def _apply_codes(schematic, where, codes, code_bits, make):
    """Give the blocks at ``where`` new states: one per (old palette entry,
    code), built by ``make(name, properties, code)``."""
    palette = list(schematic.palette)
    blocks = schematic.blocks
    old = blocks[where].astype(np.int64)
    unique, inverse = np.unique(old << code_bits | codes, return_inverse=True)
    lut = np.empty(len(unique), dtype=np.int64)
    index = {state: i for i, state in enumerate(palette)}
    for j, key in enumerate(unique.tolist()):
        i, code = key >> code_bits, key & ((1 << code_bits) - 1)
        p = make(palette[i].name, dict(palette[i].properties), code)
        name = p.pop("_name", palette[i].name)  # a make may also rename (kelp -> kelp_plant)
        state = BlockState(name, tuple(sorted(p.items())))
        if state not in index:
            index[state] = len(palette)
            palette.append(state)
        lut[j] = index[state]
    new = lut[inverse]
    if len(palette) > np.iinfo(blocks.dtype).max:
        schematic.blocks = blocks = blocks.astype(np.uint32)
    blocks[where] = new
    schematic.palette[:] = palette
    return int((new != old).sum())


def _update_connections(schematic, kind, props, sturdy, wall, pane, fence_group,
                        gate_axis, post_override, full, keep_sides=False):
    """Worked out at the fences, panes and walls only (gathering their
    neighbours), so the memory needed follows their number, not the box's."""
    blocks = schematic.blocks
    count = len(kind) - 1  # the last entry: outside the schematic
    kinds = np.array([{"fence": 1, "pane": 2, "wall": 3}.get(k, 0) for k in kind], dtype=np.int8)
    where = _find(blocks, kinds[:count] > 0)
    ys, zs, xs = where
    if not ys.size:
        return 0
    at = lambda dx, dz, dy=0: _gather(blocks, ys + dy, zs + dz, xs + dx, count)  # noqa: E731
    centre = at(0, 0)
    my_kind = kinds[centre]
    my_fence = fence_group[centre]
    connect = np.zeros((4, ys.size), dtype=bool)
    if keep_sides:
        has = np.array([[p.get(name, "false") not in ("false", "none") for name, _dx, _dz in DIRS]
                        for p in props] + [[False] * 4], dtype=bool)
        for d in range(4):
            connect[d] = has[centre, d]
    for d, (_name, dx, dz) in enumerate(DIRS if not keep_sides else ()):
        nb = at(dx, dz)
        face = sturdy[nb, _OPPOSITE[d]]
        # FenceGateBlock.connectsToDirection: the gate's facing axis is across d.
        gate = gate_axis[nb] == (2 if dx else 1)
        fence_ok = ((fence_group[nb] != 0) & (fence_group[nb] == my_fence)) | gate | face
        pane_ok = pane[nb] | wall[nb] | face
        wall_ok = wall[nb] | pane[nb] | gate | face
        connect[d] = np.where(my_kind == 1, fence_ok, np.where(my_kind == 2, pane_ok, wall_ok))

    # Walls: a side is TALL when the block above covers it (a full block, or
    # a wall above connected the same way), and the post (up) per
    # WallBlock.shouldRaisePost, worked from the top layer down.
    above = at(0, 0, 1)
    is_wall = my_kind == 3
    # The entry right above each one, when that is one of these blocks too
    # (positions come in y, z, x order, so their flat indices are sorted).
    height, length, width = blocks.shape
    flat = (ys * length + zs) * width + xs
    found = np.searchsorted(flat, flat + length * width)
    has_above = found < flat.size
    has_above[has_above] = flat[found[has_above]] == flat[has_above] + length * width
    above_entry = np.where(has_above, found, 0)
    above_wall = has_above & is_wall[above_entry]
    tall = np.zeros_like(connect)
    for d in range(4):
        tall[d] = connect[d] & (full[above] | (above_wall & connect[d][above_entry]))
    n, e, s, w = connect
    none_n, none_e, none_s, none_w = ~n, ~e, ~s, ~w
    raise_shape = (none_n & none_s & none_w & none_e) | (none_n != none_s) | (none_w != none_e)
    tall_line = (tall[0] & tall[2]) | (tall[1] & tall[3])
    covered = full[above] | post_override[above]
    own = raise_shape | (~tall_line & covered)
    up = np.zeros(ys.size, dtype=bool)
    layer_starts = np.flatnonzero(np.concatenate(([True], ys[1:] != ys[:-1])))
    layer_ends = np.concatenate((layer_starts[1:], [ys.size]))
    for start, end in zip(layer_starts[::-1], layer_ends[::-1]):  # top layer first
        part = slice(start, end)
        above_up = above_wall[part] & up[above_entry[part]]
        up[part] = is_wall[part] & (above_up | own[part])

    # New states: one palette entry per (old entry, computed shape).
    bits = np.zeros(ys.size, dtype=np.int64)
    for d in range(4):
        bits |= connect[d].astype(np.int64) << d
        bits |= tall[d].astype(np.int64) << (4 + d)
    bits |= up.astype(np.int64) << 8

    def make(block, p, b):
        is_wall = _kind(block) == "wall"
        for d, (name, _dx, _dz) in enumerate(DIRS):
            if is_wall:
                p[name] = "none" if not b >> d & 1 else ("tall" if b >> (4 + d) & 1 else "low")
            else:
                p[name] = "true" if b >> d & 1 else "false"
        if is_wall:
            p["up"] = "true" if b >> 8 & 1 else "false"
        return p
    return _apply_codes(schematic, where, bits, 9, make)


def _update_pointwise(schematic, palette, props, chests=True):
    """Stairs corners, door halves, tall plant tops, double chests, and
    fence gates in walls: few blocks, done one at a time."""
    blocks = schematic.blocks
    height, length, width = blocks.shape
    index = {state: i for i, state in enumerate(palette)}
    names = [state.name for state in palette]
    changes = {}

    def at(x, y, z):
        if 0 <= x < width and 0 <= y < height and 0 <= z < length:
            return int(blocks[y, z, x])
        return None

    def set_state(pos, i, **updates):
        p = dict(props[i])
        p.update(updates)
        name = updates.pop("_name", None) or names[i]
        p.pop("_name", None)
        state = BlockState(name, tuple(sorted(p.items())))
        if state != palette[i]:
            changes[pos] = state

    def positions(test):
        wanted = np.array([test(names[i], props[i]) for i in range(len(palette))], dtype=bool)
        if not wanted.any():
            return []
        ys, zs, xs = _find(blocks, wanted)
        return zip(xs.tolist(), ys.tolist(), zs.tolist())

    def is_stairs(i):
        return i is not None and names[i].endswith("_stairs")

    for x, y, z in positions(lambda n, p: n.endswith("_stairs") and p.get("facing") in _INDEX):
        i = at(x, y, z)
        facing, half = _INDEX[props[i]["facing"]], props[i].get("half")

        def can_take(d):
            j = at(x + DIRS[d][1], y, z + DIRS[d][2])
            return not is_stairs(j) or props[j].get("facing") != props[i]["facing"] or props[j].get("half") != half

        shape = "straight"
        front = at(x + DIRS[facing][1], y, z + DIRS[facing][2])
        back = at(x + DIRS[_OPPOSITE[facing]][1], y, z + DIRS[_OPPOSITE[facing]][2])
        if is_stairs(front) and props[front].get("half") == half and props[front].get("facing") in _INDEX:
            d1 = _INDEX[props[front]["facing"]]
            if d1 % 2 != facing % 2 and can_take(_OPPOSITE[d1]):
                shape = "outer_left" if d1 == _COUNTER[facing] else "outer_right"
        if shape == "straight" and is_stairs(back) and props[back].get("half") == half \
                and props[back].get("facing") in _INDEX:
            d2 = _INDEX[props[back]["facing"]]
            if d2 % 2 != facing % 2 and can_take(d2):
                shape = "inner_left" if d2 == _COUNTER[facing] else "inner_right"
        set_state((x, y, z), i, shape=shape)

    # Doors: the lower half knows facing/open, the upper half hinge/powered.
    for x, y, z in positions(lambda n, p: n.endswith("_door") and p.get("half") == "lower"):
        lower, upper = at(x, y, z), at(x, y + 1, z)
        if upper is None or names[upper] != names[lower] or props[upper].get("half") != "upper":
            continue
        set_state((x, y, z), lower, hinge=props[upper].get("hinge", "left"),
                  powered=props[upper].get("powered", "false"))
        set_state((x, y + 1, z), upper, facing=props[lower].get("facing", "north"),
                  open=props[lower].get("open", "false"))

    # Tall flowers and grass: the upper half takes the kind of the lower.
    for x, y, z in positions(lambda n, p: n in _DOUBLE_PLANTS and p.get("half") == "lower"):
        lower, upper = at(x, y, z), at(x, y + 1, z)
        if upper is not None and names[upper] in _DOUBLE_PLANTS and props[upper].get("half") == "upper" \
                and names[upper] != names[lower]:
            set_state((x, y + 1, z), upper, _name=names[lower])

    # Double chests (ChestBlock: a LEFT half has its partner clockwise).
    paired = set()
    for x, y, z in positions(lambda n, p: chests and n in ("minecraft:chest", "minecraft:trapped_chest")
                             and p.get("type", "single") == "single" and p.get("facing") in _INDEX):
        if (x, y, z) in paired:
            continue
        i = at(x, y, z)
        facing = _INDEX[props[i]["facing"]]
        for d, kind in ((_CLOCKWISE[facing], "left"), (_COUNTER[facing], "right")):
            pos = (x + DIRS[d][1], y, z + DIRS[d][2])
            j = at(*pos)
            if j is not None and pos not in paired and names[j] == names[i] \
                    and props[j].get("facing") == props[i]["facing"] and props[j].get("type", "single") == "single":
                set_state((x, y, z), i, type=kind)
                set_state(pos, j, type="right" if kind == "left" else "left")
                paired.update(((x, y, z), pos))
                break

    # Fence gates lower themselves between walls.
    for x, y, z in positions(lambda n, p: n.endswith("_fence_gate") and p.get("facing") in _INDEX):
        i = at(x, y, z)
        facing = _INDEX[props[i]["facing"]]
        in_wall = False
        for d in (_CLOCKWISE[facing], _COUNTER[facing]):
            j = at(x + DIRS[d][1], y, z + DIRS[d][2])
            in_wall |= j is not None and _kind(names[j]) == "wall"
        set_state((x, y, z), i, in_wall="true" if in_wall else "false")

    if not changes:
        return 0
    for (x, y, z), state in changes.items():
        i = index.get(state)
        if i is None:
            i = index[state] = len(palette)
            palette.append(state)
            props.append(dict(state.properties))
            names.append(state.name)
        blocks[y, z, x] = i
    if len(palette) - 1 > np.iinfo(blocks.dtype).max:
        raise ValueError("too many block states")
    schematic.palette[:] = palette
    return len(changes)


def _write_changes(schematic, changes) -> int:
    """Set {(x, y, z): BlockState} in the schematic; returns how many."""
    if not changes:
        return 0
    palette = list(schematic.palette)
    index = {state: i for i, state in enumerate(palette)}
    for state in changes.values():
        if state not in index:
            index[state] = len(palette)
            palette.append(state)
    if len(palette) - 1 > np.iinfo(schematic.blocks.dtype).max:
        schematic.blocks = schematic.blocks.astype(np.uint32)
    blocks = schematic.blocks
    for (x, y, z), state in changes.items():
        blocks[y, z, x] = index[state]
    schematic.palette[:] = palette
    return len(changes)


# ---- More neighbour-dependent states (the updateShape of other blocks) ----

_SIX = (("north", 0, 0, -1), ("east", 1, 0, 0), ("south", 0, 0, 1), ("west", -1, 0, 0),
        ("up", 0, 1, 0), ("down", 0, -1, 0))
_SNOWY_BLOCKS = frozenset({"minecraft:grass_block", "minecraft:mycelium", "minecraft:podzol"})
_SNOW = frozenset({"minecraft:snow", "minecraft:snow_block", "minecraft:powder_snow"})  # BlockTags.SNOW
_MUSHROOM_BLOCKS = frozenset({"minecraft:brown_mushroom_block", "minecraft:red_mushroom_block",
                              "minecraft:mushroom_stem"})
# GrowingPlantBlock: (head, body, the way it grows). A head with more of the
# plant beyond it turns into body; a body with none turns into a head.
_PLANT_OF = {}
for _head, _body, _dy in (("kelp", "kelp_plant", 1), ("twisting_vines", "twisting_vines_plant", 1),
                          ("weeping_vines", "weeping_vines_plant", -1), ("cave_vines", "cave_vines_plant", -1)):
    _PLANT_OF["minecraft:" + _head] = _PLANT_OF["minecraft:" + _body] = \
        ("minecraft:" + _head, "minecraft:" + _body, _dy)
_AIR = BlockState("minecraft:air")
_EMPTY = ("minecraft:air", "minecraft:cave_air")

# NoteBlockInstrument: the sound comes from the block below (a mob head on
# top wins). The game sets it per block; these name rules follow those sets.
_INSTRUMENTS = ("harp", "basedrum", "snare", "hat", "bass", "flute", "bell", "guitar", "chime", "xylophone",
                "iron_xylophone", "cow_bell", "didgeridoo", "bit", "banjo", "pling", "zombie", "skeleton",
                "creeper", "dragon", "wither_skeleton", "piglin", "custom_head")
_HEAD_SOUNDS = {"zombie": "zombie", "skeleton": "skeleton", "creeper": "creeper", "dragon": "dragon",
                "wither_skeleton": "wither_skeleton", "piglin": "piglin", "player": "custom_head"}
_EXACT_SOUNDS = {"gold_block": "bell", "clay": "flute", "packed_ice": "chime", "bone_block": "xylophone",
                 "iron_block": "iron_xylophone", "soul_sand": "cow_bell", "pumpkin": "didgeridoo",
                 "carved_pumpkin": "didgeridoo", "jack_o_lantern": "didgeridoo", "emerald_block": "bit",
                 "hay_block": "banjo", "glowstone": "pling", "sea_lantern": "hat", "beacon": "hat",
                 "sand": "snare", "red_sand": "snare", "gravel": "snare", "suspicious_sand": "snare",
                 "suspicious_gravel": "snare", "bookshelf": "bass", "chiseled_bookshelf": "bass",
                 "crafting_table": "bass", "note_block": "bass", "jukebox": "bass", "chest": "bass",
                 "trapped_chest": "bass", "barrel": "bass", "composter": "bass", "loom": "bass",
                 "cartography_table": "bass", "fletching_table": "bass", "smithing_table": "bass",
                 "lectern": "bass", "beehive": "bass", "bee_nest": "bass", "daylight_detector": "bass",
                 "campfire": "bass", "soul_campfire": "bass", "brown_mushroom_block": "bass",
                 "red_mushroom_block": "bass", "mushroom_stem": "bass", "bamboo_block": "bass",
                 "stripped_bamboo_block": "bass"}
_WOODS = ("oak", "spruce", "birch", "jungle", "acacia", "dark_oak", "mangrove", "cherry", "pale_oak", "bamboo",
          "crimson", "warped")
_WOOD_PARTS = ("planks", "log", "wood", "hyphae", "stem", "slab", "stairs", "fence", "fence_gate", "door",
               "trapdoor", "sign", "wall_sign", "hanging_sign", "wall_hanging_sign", "pressure_plate", "button",
               "shelf", "mosaic", "mosaic_slab", "mosaic_stairs")
_STONY = ("stone", "cobble", "_ore", "deepslate", "netherrack", "obsidian", "brick", "basalt", "tuff", "calcite",
          "dripstone_block", "terracotta", "prismarine", "purpur", "quartz", "andesite", "diorite", "granite",
          "bedrock", "end_stone", "nylium", "magma", "coral_block", "concrete", "furnace", "smoker", "dispenser",
          "dropper", "observer", "spawner", "enchanting_table", "ender_chest", "respawn_anchor", "lodestone",
          "ancient_debris")


def _instrument(name: str) -> str:
    short = name.partition(":")[2]
    if short in _EXACT_SOUNDS:
        return _EXACT_SOUNDS[short]
    if short.endswith("_wool"):
        return "guitar"
    if short.endswith("concrete_powder"):
        return "snare"
    if "glass" in short:
        return "hat"
    wood = short.removeprefix("stripped_")
    if any(wood.startswith(kind + "_") and wood[len(kind) + 1:] in _WOOD_PARTS for kind in _WOODS):
        return "bass"
    if any(part in short for part in _STONY) and "redstone" not in short and "glowstone" not in short:
        return "basedrum"
    return "harp"


def _head_sound(name: str):
    short = name.partition(":")[2]
    for suffix in ("_wall_head", "_wall_skull", "_head", "_skull"):
        if short.endswith(suffix):
            return _HEAD_SOUNDS.get(short[:-len(suffix)])
    return None


def _is_log(name: str) -> bool:
    """BlockTags.LOGS: the logs and wood of every tree, stripped or not."""
    return name.endswith(("_log", "_wood", "_hyphae", "crimson_stem", "warped_stem"))


def _setup(schematic, test):
    """(where, at, table) for the blocks whose name passes ``test``, or None."""
    palette = schematic.palette
    count = len(palette)
    wanted = np.array([test(state.name) for state in palette], dtype=bool)
    if not wanted.any():
        return None
    where = _find(schematic.blocks, wanted)
    ys, zs, xs = where
    if not ys.size:
        return None
    states = list(palette) + [_AIR]  # the last: outside the box

    def at(dx, dy, dz):
        return _gather(schematic.blocks, ys + dy, zs + dz, xs + dx, count)

    def table(fn, dtype=bool):
        return np.array([fn(state) for state in states], dtype=dtype)
    return where, at, table


def _rule_snowy(schematic, _full_cube):
    found = _setup(schematic, lambda n: n in _SNOWY_BLOCKS)
    if found is None:
        return 0
    where, at, table = found
    codes = table(lambda s: s.name in _SNOW)[at(0, 1, 0)].astype(np.int64)
    return _apply_codes(schematic, where, codes, 1,
                        lambda _n, p, c: {**p, "snowy": "true" if c else "false"})


def _rule_note_block(schematic, _full_cube):
    found = _setup(schematic, lambda n: n == "minecraft:note_block")
    if found is None:
        return 0
    where, at, table = found
    below = table(lambda s: _INSTRUMENTS.index(_instrument(s.name)), np.int64)[at(0, -1, 0)]
    head = table(lambda s: _INSTRUMENTS.index(_head_sound(s.name)) if _head_sound(s.name) else -1,
                 np.int64)[at(0, 1, 0)]
    codes = np.where(head >= 0, head, below)
    return _apply_codes(schematic, where, codes, 5, lambda _n, p, c: {**p, "instrument": _INSTRUMENTS[c]})


def _rule_tripwire(schematic, _full_cube):
    found = _setup(schematic, lambda n: n == "minecraft:tripwire")
    if found is None:
        return 0
    where, at, table = found
    codes = np.zeros(where[0].size, dtype=np.int64)
    for d, (_name, dx, dz) in enumerate(DIRS):
        towards = DIRS[_OPPOSITE[d]][0]  # TripWireBlock.shouldConnectTo: a hook facing back at the wire
        ok = table(lambda s: s.name == "minecraft:tripwire" or (
            s.name == "minecraft:tripwire_hook" and dict(s.properties).get("facing") == towards))
        codes |= ok[at(dx, 0, dz)].astype(np.int64) << d

    def make(_n, p, c):
        for d, (name, _dx, _dz) in enumerate(DIRS):
            p[name] = "true" if c >> d & 1 else "false"
        return p
    return _apply_codes(schematic, where, codes, 4, make)


_HOOK_STEP = {"north": (0, -1), "south": (0, 1), "east": (1, 0), "west": (-1, 0)}


def tripwire_attached(state_at, cells) -> dict:
    """TripWireHookBlock.calculateState for the hooks and string at ``cells``:
    a hook is attached when, going the way it faces, an unbroken line of
    string (41 blocks at most) reaches a hook facing back; both hooks and
    that string are then attached. ``state_at(x, y, z)`` gives None where
    the block is not known, and lines reaching there are left as they are.
    Returns {cell: new state} for the blocks whose ``attached`` changes."""
    hooks = set()
    loose = []  # string: its line's hooks are looked for both ways
    for cell in cells:
        state = state_at(*cell)
        if state is None:
            continue
        if state.name == "minecraft:tripwire_hook":
            hooks.add(cell)
        elif state.name == "minecraft:tripwire":
            loose.append(cell)
    unsure = set()
    for x, y, z in loose:
        for dx, dz in _HOOK_STEP.values():
            for k in range(1, 42):
                state = state_at(x + dx * k, y, z + dz * k)
                if state is None:
                    unsure.add((x, y, z))
                    break
                if state.name == "minecraft:tripwire_hook":
                    hooks.add((x + dx * k, y, z + dz * k))
                    break
                if state.name != "minecraft:tripwire":
                    break
            else:
                unsure.add((x, y, z))
    attached = {}  # cell -> True / False, only where the line's end is known
    for x, y, z in hooks:
        facing = dict(state_at(x, y, z).properties).get("facing", "north")
        dx, dz = _HOOK_STEP.get(facing, (0, -1))
        wires, result, partner = [], False, None
        for k in range(1, 42):
            state = state_at(x + dx * k, y, z + dz * k)
            if state is None:
                result = None  # not known: left as it is
                break
            if state.name == "minecraft:tripwire_hook":
                result = k > 1 and dict(state.properties).get("facing") == _OPPOSITE_FACING.get(facing)
                partner = (x + dx * k, y, z + dz * k)
                break
            if state.name != "minecraft:tripwire":
                break
            wires.append((x + dx * k, y, z + dz * k))
        if result is None:
            unsure.update(wires)
            continue
        if result:
            for cell in wires + [(x, y, z), partner]:
                attached[cell] = True
        else:
            attached.setdefault((x, y, z), False)
            for cell in wires:
                attached.setdefault(cell, False)
    for cell in loose:  # string no hook holds
        if cell not in attached and cell not in unsure:
            attached[cell] = False
    changes = {}
    for cell, value in attached.items():
        state = state_at(*cell)
        p = dict(state.properties)
        p["attached"] = "true" if value else "false"
        new = BlockState(state.name, tuple(sorted(p.items())))
        if new != state:
            changes[cell] = new
    return changes


def _update_tripwire_attached(schematic):
    found = _setup(schematic, lambda n: n in ("minecraft:tripwire_hook", "minecraft:tripwire"))
    if found is None:
        return 0
    ys, zs, xs = found[0]
    palette, blocks = schematic.palette, schematic.blocks
    height, length, width = blocks.shape

    def state_at(x, y, z):
        if 0 <= x < width and 0 <= y < height and 0 <= z < length:
            return palette[int(blocks[y, z, x])]
        return None
    return _write_changes(schematic, tripwire_attached(state_at, list(zip(xs.tolist(), ys.tolist(), zs.tolist()))))


_OPPOSITE_FACING = {"north": "south", "south": "north", "east": "west", "west": "east"}


def _six_way(schematic, test, joins, code_make):
    found = _setup(schematic, test)
    if found is None:
        return 0
    where, at, table = found
    codes = np.zeros(where[0].size, dtype=np.int64)
    for d, (side, dx, dy, dz) in enumerate(_SIX):
        codes |= joins(side, table, at, dx, dy, dz).astype(np.int64) << d
    return _apply_codes(schematic, where, codes, 6, code_make)


def _rule_chorus(schematic, _full_cube):
    def joins(side, table, at, dx, dy, dz):
        plant = ("minecraft:chorus_plant", "minecraft:chorus_flower")
        ok = table(lambda s: s.name in plant or (side == "down" and s.name == "minecraft:end_stone"))
        return ok[at(dx, dy, dz)]

    def make(_n, p, c):
        for d, (side, *_delta) in enumerate(_SIX):
            p[side] = "true" if c >> d & 1 else "false"
        return p
    return _six_way(schematic, lambda n: n == "minecraft:chorus_plant", joins, make)


def _rule_mushroom(schematic, _full_cube):
    # HugeMushroomBlock: a face against the same block is hidden; the others
    # stay as they are (true for a block placed without its faces).
    names = {}

    def joins(_side, table, at, dx, dy, dz):
        ids = table(lambda s: names.setdefault(s.name, len(names)), np.int64)
        return ids[at(dx, dy, dz)] == ids[at(0, 0, 0)]

    def make(_n, p, c):
        for d, (side, *_delta) in enumerate(_SIX):
            p[side] = "false" if c >> d & 1 else p.get(side, "true")
        return p
    return _six_way(schematic, lambda n: n in _MUSHROOM_BLOCKS, joins, make)


def _rule_vine(schematic, full_cube):
    found = _setup(schematic, lambda n: n == "minecraft:vine")
    if found is None:
        return 0
    where, at, table = found
    codes = table(lambda s: full_cube(s.name) and s.name != "minecraft:air")[at(0, 1, 0)].astype(np.int64)

    def make(_n, p, c):
        if p.get("up") == "true" and not c:
            p["up"] = "false"  # VineBlock: the top hangs on a full block only
        return p
    return _apply_codes(schematic, where, codes, 1, make)


def _rule_hanging_moss(schematic, _full_cube):
    found = _setup(schematic, lambda n: n == "minecraft:pale_hanging_moss")
    if found is None:
        return 0
    where, at, table = found
    codes = table(lambda s: s.name == "minecraft:pale_hanging_moss")[at(0, -1, 0)].astype(np.int64)
    return _apply_codes(schematic, where, codes, 1, lambda _n, p, c: {**p, "tip": "false" if c else "true"})


def _rule_growing(schematic, _full_cube):
    found = _setup(schematic, lambda n: n in _PLANT_OF)
    if found is None:
        return 0
    where, at, table = found
    heads = sorted({head for head, _body, _dy in _PLANT_OF.values()})
    group = table(lambda s: heads.index(_PLANT_OF[s.name][0]) if s.name in _PLANT_OF else -1, np.int64)
    centre = group[at(0, 0, 0)]
    codes = (group[at(0, 1, 0)] == centre).astype(np.int64) | (group[at(0, -1, 0)] == centre).astype(np.int64) << 1

    def make(name, p, c):
        head, body, dy = _PLANT_OF[name]
        more = bool(c & 1) if dy > 0 else bool(c >> 1 & 1)
        if name == head and more:
            p.pop("age", None)
            p["_name"] = body
        elif name == body and not more:
            p["age"] = "0"
            p["_name"] = head
        return p
    return _apply_codes(schematic, where, codes, 2, make)


def _update_dripstone(schematic):
    """PointedDripstoneBlock.calculateDripstoneThickness, from each tip back."""
    found = _setup(schematic, lambda n: n == "minecraft:pointed_dripstone")
    if found is None:
        return 0
    ys, zs, xs = found[0]
    palette, blocks = schematic.palette, schematic.blocks
    height, length, width = blocks.shape

    def state_at(x, y, z):
        if 0 <= x < width and 0 <= y < height and 0 <= z < length:
            state = palette[int(blocks[y, z, x])]
            if state.name == "minecraft:pointed_dripstone":
                return state
        return None

    def direction(state):
        return dict(state.properties).get("vertical_direction", "up") if state is not None else None

    thickness = {}
    cells = sorted(zip(xs.tolist(), ys.tolist(), zs.tolist()),
                   key=lambda c: -c[1] if direction(state_at(*c)) == "up" else c[1])
    changes = {}
    for x, y, z in cells:
        state = state_at(x, y, z)
        mine = direction(state)
        step = 1 if mine == "up" else -1
        ahead = state_at(x, y + step, z)
        if ahead is not None and direction(ahead) != mine:
            value = "tip_merge"
        elif ahead is None:
            value = "tip"
        else:
            next_value = thickness.get((x, y + step, z), dict(ahead.properties).get("thickness", "tip"))
            if next_value in ("tip", "tip_merge"):
                value = "frustum"
            else:
                behind = state_at(x, y - step, z)
                value = "base" if behind is None or direction(behind) != mine else "middle"
        thickness[(x, y, z)] = value
        if dict(state.properties).get("thickness") != value:
            p = dict(state.properties)
            p["thickness"] = value
            p.setdefault("vertical_direction", mine)
            changes[(x, y, z)] = BlockState(state.name, tuple(sorted(p.items())))
    return _write_changes(schematic, changes)


def _update_scaffolding(schematic, full_cube):
    """ScaffoldingBlock.getDistance and isBottom, until nothing changes."""
    found = _setup(schematic, lambda n: n == "minecraft:scaffolding")
    if found is None:
        return 0
    ys, zs, xs = found[0]
    palette, blocks = schematic.palette, schematic.blocks
    height, length, width = blocks.shape
    cells = sorted(zip(xs.tolist(), ys.tolist(), zs.tolist()), key=lambda c: c[1])
    distance = {cell: int(dict(palette[int(blocks[cell[1], cell[2], cell[0]])].properties).get("distance", 7))
                for cell in cells}

    def name_at(x, y, z):
        if 0 <= x < width and 0 <= y < height and 0 <= z < length:
            return palette[int(blocks[y, z, x])].name
        return None

    for _ in range(16):
        moved = False
        for x, y, z in cells:
            below = name_at(x, y - 1, z)
            if below == "minecraft:scaffolding":
                value = distance[(x, y - 1, z)]
            elif below is not None and below not in _EMPTY and full_cube(below):
                value = 0
            else:
                value = 7
            if value > 0:
                for _name, dx, dz in DIRS:
                    if (x + dx, y, z + dz) in distance:
                        value = min(value, distance[(x + dx, y, z + dz)] + 1)
            if value != distance[(x, y, z)]:
                distance[(x, y, z)] = value
                moved = True
        if not moved:
            break
    changes = {}
    for x, y, z in cells:
        state = palette[int(blocks[y, z, x])]
        p = dict(state.properties)
        value = distance[(x, y, z)]
        p["distance"] = str(value)
        p["bottom"] = "true" if value > 0 and name_at(x, y - 1, z) != "minecraft:scaffolding" else "false"
        p.setdefault("waterlogged", "false")
        new = BlockState(state.name, tuple(sorted(p.items())))
        if new != state:
            changes[(x, y, z)] = new
    return _write_changes(schematic, changes)


def _update_leaves(schematic):
    """LeavesBlock.updateDistance: steps to the nearest log (7: none near,
    and leaves that are not persistent then decay). Blocks at the box's
    edge keep their stored distance, as what lies beyond is not known."""
    palette = schematic.palette
    is_leaf = np.array([state.name.endswith("_leaves") for state in palette], dtype=bool)
    if not is_leaf.any():
        return 0
    found = _find(schematic.blocks, is_leaf)
    if not found[0].size:
        return 0
    blocks = schematic.blocks
    shape = blocks.shape
    low = [max(0, int(axis.min()) - 1) for axis in found]
    high = [min(shape[k], int(found[k].max()) + 2) for k in range(3)]
    crop = blocks[low[0]:high[0], low[1]:high[1], low[2]:high[2]]
    is_log = np.array([_is_log(state.name) for state in palette], dtype=bool)
    stored = np.array([min(7, max(1, int(dict(state.properties).get("distance", "7"))))
                       if is_leaf[i] and dict(state.properties).get("distance", "7").isdigit() else 7
                       for i, state in enumerate(palette)], dtype=np.int8)
    leaf = is_leaf[crop]
    dist = np.where(leaf, stored[crop], np.where(is_log[crop], 0, 7)).astype(np.int8)
    inner = leaf.copy()
    for axis in range(3):  # at the schematic's own faces: kept
        if low[axis] == 0:
            inner[(slice(None),) * axis + (0,)] = False
        if high[axis] == shape[axis]:
            inner[(slice(None),) * axis + (-1,)] = False
    for _ in range(16):
        padded = np.pad(dist, 1, constant_values=7)
        nearest = np.minimum.reduce([padded[2:, 1:-1, 1:-1], padded[:-2, 1:-1, 1:-1],
                                     padded[1:-1, 2:, 1:-1], padded[1:-1, :-2, 1:-1],
                                     padded[1:-1, 1:-1, 2:], padded[1:-1, 1:-1, :-2]])
        new = np.where(inner, np.minimum(nearest + 1, 7), dist).astype(np.int8)
        if np.array_equal(new, dist):
            break
        dist = new
    ys, zs, xs = np.nonzero(leaf)
    where = (ys + low[0], zs + low[1], xs + low[2])
    codes = dist[ys, zs, xs].astype(np.int64)
    return _apply_codes(schematic, where, codes, 3, lambda _n, p, c: {**p, "distance": str(c)})


def _update_more(schematic, full_cube) -> int:
    changed = 0
    for rule in (_rule_snowy, _rule_note_block, _rule_tripwire, _rule_chorus, _rule_mushroom, _rule_vine,
                 _rule_hanging_moss, _rule_growing):
        changed += rule(schematic, full_cube)
    changed += _update_tripwire_attached(schematic)
    changed += _update_dripstone(schematic)
    changed += _update_scaffolding(schematic, full_cube)
    changed += _update_leaves(schematic)
    return changed


# ---- The other half of doors, beds and tall plants ----

PAIRED_PLANTS = _DOUBLE_PLANTS | {"minecraft:tall_seagrass", "minecraft:small_dripleaf", "minecraft:pitcher_plant"}
_BED_STEP = {"north": (0, -1), "south": (0, 1), "east": (1, 0), "west": (-1, 0)}


def is_paired(name: str) -> bool:
    return name.endswith(("_door", "_bed")) or name in PAIRED_PLANTS


def complete_pairs(schematic) -> int:
    """Give a lone lower half (door, tall plant) its upper half and a lone
    bed foot its head, as placing one in the game does: in the empty block
    above or ahead, or by turning a second lower half / foot there into the
    other half (a box filled with doors becomes rows of doors)."""
    found = _setup(schematic, is_paired)
    if found is None:
        return 0
    ys, zs, xs = found[0]
    palette, blocks = schematic.palette, schematic.blocks
    height, length, width = blocks.shape
    current = {}

    def state_at(x, y, z):
        if (x, y, z) in current:
            return current[(x, y, z)]
        if 0 <= x < width and 0 <= y < height and 0 <= z < length:
            return palette[int(blocks[y, z, x])]
        return None

    cells = sorted(zip(xs.tolist(), ys.tolist(), zs.tolist()), key=lambda c: c[1])
    for x, y, z in cells:
        state = state_at(x, y, z)
        p = dict(state.properties)
        if state.name.endswith("_bed") or p.get("half", "lower") != "lower":
            continue
        above = state_at(x, y + 1, z)
        if above is None:
            continue
        top = {**p, "half": "upper"}
        if state.name.endswith("_door"):
            top = {"facing": p.get("facing", "north"), "hinge": p.get("hinge", "left"),
                   "open": p.get("open", "false"), "powered": p.get("powered", "false"), "half": "upper"}
        if above.name == state.name:
            if dict(above.properties).get("half", "lower") == "lower":
                current[(x, y + 1, z)] = BlockState(state.name, tuple(sorted(top.items())))
            continue
        room = _EMPTY + (("minecraft:water",) if state.name in ("minecraft:tall_seagrass",
                                                                  "minecraft:small_dripleaf") else ())
        if above.name in room:
            if state.name == "minecraft:small_dripleaf":
                top["waterlogged"] = "true" if above.name == "minecraft:water" else "false"
            current[(x, y + 1, z)] = BlockState(state.name, tuple(sorted(top.items())))

    beds = [c for c in cells if palette[int(blocks[c[1], c[2], c[0]])].name.endswith("_bed")]

    def ahead(cell):
        facing = dict(state_at(*cell).properties).get("facing", "north")
        dx, dz = _BED_STEP.get(facing, (0, -1))
        return facing, (cell[0] + dx, cell[1], cell[2] + dz), cell[0] * dx + cell[2] * dz
    for cell in sorted(beds, key=lambda c: ahead(c)[2]):
        state = state_at(*cell)
        p = dict(state.properties)
        if p.get("part", "foot") != "foot":
            continue
        facing, front, _order = ahead(cell)
        there = state_at(*front)
        if there is None:
            continue
        head = BlockState(state.name, tuple(sorted({"facing": facing, "occupied": "false",
                                                    "part": "head"}.items())))
        if there.name == state.name:
            q = dict(there.properties)
            if q.get("part", "foot") == "foot" and q.get("facing", "north") == facing:
                current[front] = head
        elif there.name in _EMPTY:
            current[front] = head
    return _write_changes(schematic, current)
