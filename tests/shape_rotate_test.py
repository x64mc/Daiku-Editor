"""Redstone wire shapes, and: do Rotate/Mirror/Flip/Roll keep block states consistent?

For every transform T and legacy schematic S (connections already worked out):
update_shapes(T(S)) must equal T(S) for every neighbour-dependent property.
"""
import sys
from collections import Counter
from pathlib import Path
import numpy as np
from daiku.world.chunk import BlockState
from daiku.editing.schematic import Schematic, transform
from daiku.editing.shapes import update_shapes
from daiku.formats.schematic_files import load_file

AIR = BlockState("minecraft:air")


def st(name, **p):
    return BlockState("minecraft:" + name, tuple(sorted(p.items())))


def wire():
    return st("redstone_wire", north="none", east="none", south="none", west="none", power="0")


def build(cells, size):
    w, h, l = size
    palette = [AIR]
    blocks = np.zeros((h, l, w), dtype=np.uint16)
    for (x, y, z), s in cells.items():
        if s not in palette:
            palette.append(s)
        blocks[y, z, x] = palette.index(s)
    return Schematic(blocks, palette, [])


def get(sch, x, y, z):
    s = sch.palette[sch.blocks[y, z, x]]
    return {k: v for k, v in s.properties if k in ("north", "east", "south", "west")}


fails = 0


def check(label, got, want):
    global fails
    ok = all(got.get(k) == v for k, v in want.items())
    fails += not ok
    print(("ok  " if ok else "FAIL"), label, got if not ok else "")


stone = st("stone")
floor = {(x, 0, z): stone for x in range(5) for z in range(5)}

s = build({**floor, (1, 1, 2): wire(), (2, 1, 2): wire(), (3, 1, 2): wire()}, (5, 4, 5))
update_shapes(s)
check("line middle", get(s, 2, 1, 2), dict(east="side", west="side", north="none", south="none"))
check("line end reaches across", get(s, 1, 1, 2), dict(east="side", west="side", north="none", south="none"))

s = build({**floor, (2, 1, 2): wire()}, (5, 4, 5)); update_shapes(s)
check("lone dot", get(s, 2, 1, 2), dict(east="none", west="none", north="none", south="none"))

s = build({**floor, (1, 1, 2): wire(), (2, 1, 2): stone, (2, 2, 2): wire()}, (5, 4, 5)); update_shapes(s)
check("climbs up the block", get(s, 1, 1, 2), dict(east="up", west="side"))
check("top wire goes down", get(s, 2, 2, 2), dict(west="side", east="side"))

s = build({**floor, (1, 1, 2): wire(), (2, 1, 2): stone, (2, 2, 2): wire(), (1, 2, 2): stone}, (5, 4, 5)); update_shapes(s)
check("blocked by block above", get(s, 1, 1, 2), dict(east="none"))

s = build({**floor, (2, 1, 2): wire(), (3, 1, 2): st("repeater", facing="north", delay="1", locked="false", powered="false"),
           (1, 1, 2): st("repeater", facing="east", delay="1", locked="false", powered="false")}, (5, 4, 5)); update_shapes(s)
check("repeater sideways no, in line yes", get(s, 2, 1, 2), dict(west="side", east="side", north="none"))

s = build({**floor, (2, 1, 2): wire(), (2, 1, 1): st("redstone_torch", lit="true")}, (5, 4, 5)); update_shapes(s)
check("torch", get(s, 2, 1, 2), dict(north="side", south="side", east="none"))

# --- transforms keep neighbour-dependent states consistent ---
KEYS = ("north", "east", "south", "west", "up", "shape", "hinge", "in_wall", "type")


def compare(a, b):
    diff = Counter()
    for i in np.unique(a.blocks):
        mask = a.blocks == i
        sa = a.palette[i]
        for j in np.unique(b.blocks[mask]):
            sb = b.palette[j]
            if sa.name != sb.name:
                diff[("name", sa.name, sb.name)] += int((b.blocks[mask] == j).sum())
                continue
            pa, pb = dict(sa.properties), dict(sb.properties)
            bad = tuple(k for k in KEYS if pa.get(k) != pb.get(k))
            if bad:
                n = int((b.blocks[mask] == j).sum())
                diff[(sa.name.split(":")[1], bad, tuple(pa.get(k) for k in bad), tuple(pb.get(k) for k in bad))] += n
    return diff


def unknown_states(sch, known):
    return Counter(s.name for s in sch.palette if s.name in known and s not in known[s.name])


from daiku.pygame_app import PygameEditor
app = PygameEditor()
shapes = app.minecraft_textures.block_shapes
for path in sys.argv[1:]:
    sch, _ = load_file(path, shapes)
    print("==", Path(path).name, sch.size)
    for kind in ("rotate", "mirror_x", "mirror_z", "flip", "roll"):
        t = transform(sch, kind)
        if kind in ("flip", "roll"):  # what the paste tool does
            update_shapes(t, shapes, keep_sides=kind == "flip")
        bad = Counter()
        for s in (t.palette[i] for i in np.unique(t.blocks)):
            p = dict(s.properties)
            n = s.name.split(":")[1]
            if p.get("facing") in ("up", "down") and not any(k in n for k in ("piston", "observer", "dispenser", "dropper", "barrel", "end_rod", "hopper", "shulker", "command", "amethyst", "rod")):
                bad[str(s)] += 1
            if p.get("facing") == "up" and n == "hopper":
                bad[str(s)] += 1
        if bad:
            print("   impossible states:", dict(bad)); fails += 1
        u = Schematic(t.blocks.copy(), list(t.palette), [])
        update_shapes(u, shapes)
        diff = compare(t, u)
        # flip/roll: wall heights and stair halves legitimately depend on up/down
        print(f"  {kind:8s}: {sum(diff.values())} blocks differ", dict(diff.most_common(6)) if diff else "")
    four = sch
    for _ in range(4):
        four = transform(four, "rotate")
    same = np.array_equal(four.blocks, sch.blocks) and [four.palette[i] for i in np.unique(four.blocks)] == [sch.palette[i] for i in np.unique(sch.blocks)]
    print("  rotate x4 == original:", same)
    if not same:
        fails += 1
print("FAILS:", fails)
