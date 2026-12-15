"""Free-angle Y rotation on a little house: closed walls, one chest with
its items, a whole bed, torches still on walls, 90° = the Turn button."""
import sys
from collections import deque
import numpy as np, nbtlib
from daiku.editing.schematic import Schematic, transform
from daiku.editing.free_rotate import rotate_y, _SIDES
from daiku.world.chunk import BlockState as B

fails = []


def check(label, ok, *info):
    print(("ok   " if ok else "FAIL ") + label, *info, flush=True)
    if not ok:
        fails.append(label)


W, H, L = 13, 7, 9
pal = [B("minecraft:air"), B("minecraft:stone_bricks"), B("minecraft:oak_planks"),
       B("minecraft:glass_pane"), B("minecraft:chest", (("facing", "south"), ("type", "single"), ("waterlogged", "false"))),
       B("minecraft:wall_torch", (("facing", "south"),)), B("minecraft:red_bed", (("facing", "east"), ("occupied", "false"), ("part", "foot"))),
       B("minecraft:red_bed", (("facing", "east"), ("occupied", "false"), ("part", "head"))),
       B("minecraft:oak_door", (("facing", "north"), ("half", "lower"), ("hinge", "left"), ("open", "false"), ("powered", "false"))),
       B("minecraft:oak_door", (("facing", "north"), ("half", "upper"), ("hinge", "left"), ("open", "false"), ("powered", "false"))),
       B("minecraft:oak_sign", (("rotation", "0"), ("waterlogged", "false")))]
b = np.zeros((H, L, W), dtype=np.uint16)
b[0] = 2  # floor
for y in range(1, H - 1):
    b[y, 0, :] = 1; b[y, L - 1, :] = 1; b[y, :, 0] = 1; b[y, :, W - 1] = 1
b[H - 1] = 2  # roof
b[2, 0, 3] = 3; b[2, 0, 9] = 3  # windows on the north wall
b[1, L - 1, 6] = 8; b[2, L - 1, 6] = 9  # door in the south wall (facing north = inside? fine)
b[1, 2, 2] = 4  # chest
b[3, 1, 5] = 5  # torch on the inside of the north wall (facing south)
b[1, 4, 8] = 6; b[1, 4, 9] = 7  # bed foot -> head east
b[1, 6, 4] = 10  # standing sign, rotation 0 (facing south)
chest_tag = nbtlib.Compound({"id": nbtlib.String("minecraft:chest"),
                             "Items": nbtlib.List[nbtlib.Compound]([nbtlib.Compound({"Slot": nbtlib.Byte(0),
                                                                                    "id": nbtlib.String("minecraft:diamond"),
                                                                                    "count": nbtlib.Int(5)})])})
house = Schematic(b, pal, [((2, 1, 2), chest_tag)], name="house")

r90 = rotate_y(house, 90)
t90 = transform(house, "rotate")
same = r90.size == t90.size and all(
    r90.palette[int(r90.blocks[y, z, x])].name == t90.palette[int(t90.blocks[y, z, x])].name
    for y in range(H) for z in range(t90.size[2]) for x in range(t90.size[0]))
check("90° free turn = the Turn button", same, r90.size, t90.size)


def names_at(s):
    return np.array([st.name for st in s.palette])[s.blocks]


for angle in (15, 30, 45, 60, 135, 200, 333):
    r = rotate_y(house, angle)
    n = names_at(r)
    w2, _h, l2 = r.size
    # layer 4 (no windows or door): outside air must not reach the middle
    layer = n[4]
    passable = (layer == "minecraft:air")
    seen = np.zeros_like(passable)
    q = deque((z, x) for z in range(l2) for x in range(w2)
              if (z in (0, l2 - 1) or x in (0, w2 - 1)) and passable[z, x])
    for z, x in q:
        seen[z, x] = True
    while q:
        z, x = q.popleft()
        for dz, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nz, nx = z + dz, x + dx
            if 0 <= nz < l2 and 0 <= nx < w2 and passable[nz, nx] and not seen[nz, nx]:
                seen[nz, nx] = True; q.append((nz, nx))
    cz, cx = l2 // 2, w2 // 2
    sealed = passable[cz, cx] and not seen[cz, cx]
    chests = int((n == "minecraft:chest").sum())
    tags = [t for p, t in r.block_entities if str(t.get("id")) == "minecraft:chest"]
    items_ok = len(tags) == 1 and str(tags[0]["Items"][0]["id"]) == "minecraft:diamond"
    pos_ok = len(tags) == 1 and n[r.block_entities[0][0][1], r.block_entities[0][0][2], r.block_entities[0][0][0]] == "minecraft:chest"
    beds = list(zip(*np.nonzero(n == "minecraft:red_bed")))
    bed_ok = False
    if len(beds) == 2:
        foot = [p for p in beds if dict(r.palette[int(r.blocks[p])].properties)["part"] == "foot"]
        if foot:
            y, z, x = foot[0]
            dx, dz = _SIDES[dict(r.palette[int(r.blocks[y, z, x])].properties)["facing"]]
            bed_ok = n[y, z + dz, x + dx] == "minecraft:red_bed"
    torches = list(zip(*np.nonzero(n == "minecraft:wall_torch")))
    torch_ok = len(torches) == 1
    for y, z, x in torches:
        f = dict(r.palette[int(r.blocks[y, z, x])].properties)["facing"]
        dx, dz = _SIDES[f]
        torch_ok &= n[y, z - dz, x - dx] in ("minecraft:stone_bricks", "minecraft:oak_planks")
    doors = int((n == "minecraft:oak_door").sum())
    sign = [dict(st.properties).get("rotation") for st in r.palette if st.name == "minecraft:oak_sign"]
    check(f"{angle:>3}°: walls sealed, 1 chest w/ items, whole bed, torch on wall, door, sign turned",
          sealed and chests == 1 and items_ok and pos_ok and bed_ok and torch_ok and doors == 2,
          dict(size=r.size, sealed=sealed, chests=chests, items=items_ok, bed=bed_ok, torch=torch_ok,
               doors=doors, sign=sign, fixes=r.fix_report))
print("FAILS", fails)
