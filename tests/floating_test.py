"""What floats is drawn apart from the ground: a surface tile (the chunk mesh
past the detail distance) and the far terrain (one mesh per region, past the
tiles) give a slab in the air its own underside and the ground under it, where
both used to draw one block down to the ground. A tree stays one body, water
shows nothing under it, and a cell of far terrain has the colour of its
highest blocks. Args: world, out."""
import math
import os
import sys
import time
from pathlib import Path


def main():
    os.environ.pop("DAIKU_OUTSIDE_FACES", None)
    world_path, out = Path(sys.argv[1]), Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    import numpy as np
    import pygame
    from daiku.pygame_app import PygameEditor  # first: PyOpenGL options
    from OpenGL.GL import GL_RGB, GL_UNSIGNED_BYTE, glFinish, glReadPixels
    from daiku.render import region_lod
    from daiku.render.chunk_mesh import DETAIL_FULL, DETAIL_SURFACE, LEAF_REACH, chunk_facing_edges
    from daiku.world.chunk import BlockState
    fails = []

    def check(name, ok, info=""):
        print(("PASS " if ok else "FAIL ") + name, info, flush=True)
        if not ok:
            fails.append(name)

    def facing(quads):
        """The side each quad [n, 4, 3] faces: faces are wound clockwise as seen from outside."""
        normal = np.cross(quads[:, 1] - quads[:, 0], quads[:, 2] - quads[:, 0])
        return -np.sign(np.round(normal, 3))

    def parts(quads):
        """(centre [n, 3], lowest y, highest y, faces up, faces down) of quads [n, 4, 3]."""
        side = facing(quads)
        return quads.mean(axis=1), quads[:, :, 1].min(axis=1), quads[:, :, 1].max(axis=1), side[:, 1] > 0, side[:, 1] < 0

    def over(centre, x0, x1, z0, z1, margin=0.0):
        """The quads whose centre is over the columns x0..x1, z0..z1 (block coordinates, inclusive)."""
        return ((centre[:, 0] > x0 - margin) & (centre[:, 0] < x1 + 1 + margin)
                & (centre[:, 2] > z0 - margin) & (centre[:, 2] < z1 + 1 + margin))

    def far_quads(built):
        """(quads [n, 4, 3], colours [n, 3]) of a region mesh."""
        vertices = built[0]
        return vertices[:, :12].copy().view(np.float32).reshape(-1, 4, 3), vertices[::4, 12:15].astype(int)

    # ---- far terrain from made-up columns: flat green ground at y 10
    NO, N = region_lod.NO_HEIGHT, region_lod.COLUMNS
    GREEN, GREY, RED = (60.0, 160.0, 60.0), (128.0, 128.0, 128.0), (200.0, 0.0, 0.0)
    found = {"heights": np.full((N, N), 10, dtype=np.int32), "rgb": np.empty((N, N, 3), dtype=np.float32),
             "floor": np.full((N, N), NO, dtype=np.int32), "under": np.full((N, N), NO, dtype=np.int32),
             "floor_rgb": np.empty((N, N, 3), dtype=np.float32)}
    found["rgb"][:] = GREEN
    found["floor_rgb"][:] = GREEN

    def float_over(rows, columns, under, top):
        found["heights"][rows, columns] = top
        found["rgb"][rows, columns] = GREY
        found["under"][rows, columns] = under
        found["floor"][rows, columns] = 10

    ship = (slice(21, 39), slice(101, 159))        # its keel 30 over the ground; not on the cells' lines
    float_over(*ship, under=40, top=50)
    platform = (slice(100, 220), slice(200, 320))  # 120 wide, 50 over the ground
    float_over(*platform, under=60, top=61)
    found["floor"][300:310, 300:310] = 2           # a room under the ground, no way in
    found["under"][300:310, 300:310] = 7
    found["heights"][400, 400] = 2                 # a pit, and a low tunnel from its foot
    found["floor"][400, 401:460] = 2
    found["under"][400, 401:460] = 6
    found["heights"][450, 450] = 30                # a tower one block wide
    found["rgb"][450, 450] = RED

    floats = region_lod.open_gaps(found["heights"], found["floor"], found["under"])
    check("a ship over the ground floats", bool(floats[ship].all()))
    check("a closed room under the ground does not", not floats[300:310, 300:310].any())
    reach = 3 * region_lod.FLOAT_SLOPE  # the tunnel is 3 high
    check("a tunnel from a pit is open only as far in as it is high",
          bool(floats[400, 401:402 + reach].all()) and not floats[400, 402 + reach:460].any(),
          int(floats[400, 401:460].sum()))
    steps = region_lod.FLOAT_STEPS
    check("what is wider than twice FLOAT_STEPS floats at its rim only",
          bool(floats[100 + steps, 260]) and not floats[101 + steps, 260] and not floats[160, 260]
          and bool(floats[100:220, 200].all()), steps)
    check("nothing else floats", int(floats.sum()) == int(floats[ship].sum() + floats[platform].sum() + reach + 1),
          int(floats.sum()))

    quads, colours = far_quads(region_lod.region_mesh(found, 0, 0, 4))
    centre, low, high, up, down = parts(quads)
    level = low == high
    at_ship = over(centre, 100, 159, 20, 39)  # (the cells the ship is in)
    check("the ship is a box: 75 cells with a top", int((at_ship & level & up & (low == 51)).sum()) == 75,
          int((at_ship & level & up & (low == 51)).sum()))
    check("and an underside at its keel", int((at_ship & level & down & (low == 40)).sum()) == 75,
          int((at_ship & level & down & (low == 40)).sum()))
    check("with the ground under it", int((at_ship & level & up & (low == 11)).sum()) == 75,
          int((at_ship & level & up & (low == 11)).sum()))
    near_ship = over(centre, 100, 159, 20, 39, margin=0.5)
    check("no side of it goes down to the ground", not (near_ship & (low < 40) & (high > 11)).any(),
          int((near_ship & (low < 40) & (high > 11)).sum()))
    check("its sides are between its keel and its top", int((near_ship & ~level & (low == 40) & (high == 51)).sum()) == 40,
          int((near_ship & ~level & (low == 40) & (high == 51)).sum()))
    tops = colours[at_ship & level & up & (low == 51)]
    check("the box has the ship's colour, also where a cell is partly ground", bool((tops == 128).all()),
          np.unique(tops, axis=0).tolist())
    check("its underside is darker", bool((colours[at_ship & level & down] == 64).all()))
    check("the ground under it is green", bool((colours[at_ship & level & up & (low == 11)] == (60, 160, 60)).all()))
    tower = level & up & (low == 31)
    check("a cell has the colour of its highest block (a red tower on green ground)",
          int(tower.sum()) == 1 and colours[tower][0].tolist() == [200, 0, 0], colours[tower].tolist())
    band = region_lod.COLOR_BAND
    region_lod.COLOR_BAND = None
    _quads, mixed = far_quads(region_lod.region_mesh(found, 0, 0, 4))
    region_lod.COLOR_BAND = band
    check("which is what COLOR_BAND is for", mixed[tower][0].tolist() == [68, 150, 56], mixed[tower].tolist())

    # ---- the editor: things put in the air of a region with all its chunks
    app = PygameEditor(); pygame.display.flip = glFinish
    app._ask_save_changes = lambda: False
    app._load_world(world_path); app.screen = "editor"
    app._set_ui_hidden(True)
    world, dimension = app.world, app.dimension
    files = sorted(world.region_directory(dimension).glob("r.*.*.mca"), key=lambda file: file.stat().st_size)
    rx, rz = (int(part) for part in files[-1].name.split(".")[1:3])
    region = world.open_region(rx, rz, dimension)
    check("the largest region has all its chunks", len(region.records) == 1024, len(region.records))
    colors = region_lod.LodColors(*app._lod_args())
    shapes = colors.block_shapes

    def fill(low, high, name="minecraft:stone"):
        app.selection_world = (tuple(low), tuple(high))
        return app._box_edit(lambda _b: BlockState(name), "Fill", inside=None)

    def tile(cx, cz, detail=DETAIL_SURFACE):
        built = app._load_chunk_vertices(world, dimension, cx, cz, *app._texture_args(), detail)
        return built[0].reshape(-1, 4, 8), built[1]

    # A slab 10 x 10 x 3 in the air, with leaves near over it, leaves far over it and water on it.
    a_x, a_z = rx * 32 + 20, rz * 32 + 20
    ax, az = a_x * 16, a_z * 16
    check("a slab is put in the air", fill((ax + 3, 220, az + 3), (ax + 12, 222, az + 12)))
    fill((ax + 4, 228, az + 4), (ax + 5, 228, az + 5), "minecraft:oak_leaves")    # 5 over the slab
    fill((ax + 9, 240, az + 9), (ax + 10, 240, az + 10), "minecraft:oak_leaves")  # 17 over it
    fill((ax + 9, 223, az + 4), (ax + 10, 224, az + 5), "minecraft:water")
    full, _ends = tile(a_x, a_z, DETAIL_FULL)
    surface, ends = tile(a_x, a_z)
    centre, low, high, up, down = parts(surface[:, :, :3])
    level = low == high
    slab = over(centre, ax + 3, ax + 12, az + 3, az + 12)
    check("tile: the slab has its underside", int((slab & down & (low == 220)).sum()) == 100,
          int((slab & down & (low == 220)).sum()))
    check("tile: and its top, but for what is under the near leaves and the water",
          int((slab & up & (low == 223)).sum()) == 92, int((slab & up & (low == 223)).sum()))
    under_slab = over(centre, ax + 3, ax + 12, az + 3, az + 12, margin=0.6) & (centre[:, 1] > 200) & (centre[:, 1] < 219.9)
    check("tile: nothing hangs from the slab to the ground", not under_slab.any(), int(under_slab.sum()))
    check("tile: the ground under the slab is there", int((slab & up & (high < 200)).sum()) >= 100,
          int((slab & up & (high < 200)).sum()))
    near_leaves = over(centre, ax + 4, ax + 5, az + 4, az + 5, margin=0.1)
    check("tile: leaves near over the slab have no underside", not (near_leaves & down & (low > 223)).any())
    check("tile: they hang down to it as one body",
          int((near_leaves & ~level & (low >= 223) & (high <= 229)).sum()) == 8 * 6,
          int((near_leaves & ~level & (low >= 223) & (high <= 229)).sum()))
    far_leaves = over(centre, ax + 9, ax + 10, az + 9, az + 10)
    check(f"tile: leaves more than {LEAF_REACH} over it float", int((far_leaves & down & (low == 240)).sum()) == 4,
          int((far_leaves & down & (low == 240)).sum()))
    water = over(centre, ax + 9, ax + 10, az + 4, az + 5)
    check("tile: the water has its top", int((water & up & (low > 224) & (low <= 225)).sum()) == 4,
          int((water & up & (low > 224)).sum()))
    check("tile: and is not in the pass of its own", ends[3] == ends[2], ends)
    in_full = {quad.tobytes() for quad in full if quad[:, 1].min() >= 230}
    in_tile = {quad.tobytes() for quad in surface if quad[:, 1].min() >= 230}
    check("tile: the far leaves are the faces of the full mesh, shaded alike", in_tile == in_full and len(in_tile) == 16,
          (len(in_tile), len(in_full)))

    # A cover of 3 x 3 chunks: the chunk in the middle has no open ground of its own.
    m_x, m_z = rx * 32 + 10, rz * 32 + 10
    mx, mz = (m_x - 1) * 16, (m_z - 1) * 16
    check("a cover of 3 x 3 chunks is put in the air", fill((mx, 230, mz), (mx + 47, 231, mz + 47)))
    full, _ends = tile(m_x, m_z, DETAIL_FULL)
    surface, _ends = tile(m_x, m_z)
    centre, low, high, up, down = parts(surface[:, :, :3])
    check("tile: the chunk under the middle of the cover has the cover's underside",
          int((down & (low == 230)).sum()) == 256, int((down & (low == 230)).sum()))
    check("tile: and its ground, seen from past the neighbouring chunks", int((up & (high < 200)).sum()) >= 256,
          int((up & (high < 200)).sum()))
    in_full = {quad.tobytes() for quad in full if quad[:, 1].min() >= 200}
    in_tile = {quad.tobytes() for quad in surface if quad[:, 1].min() >= 200}
    check("tile: the cover is the faces of the full mesh", in_tile == in_full and len(in_tile) == 512,
          (len(in_tile), len(in_full)))

    # Single leaves over the ground: 12 over it (floats in a tile, not far away), 40 and 6.
    b_x, b_z = rx * 32 + 20, rz * 32 + 8
    bx, bz = b_x * 16, b_z * 16
    chunk = region_lod._read_chunk(world, region, dimension, b_x, b_z)
    heights, _ids = region_lod.ChunkColumns(chunk, shapes).tops()
    # What a neighbour's tile reads of this chunk: its four sides, without the air over them.
    edge_min, edges, _sky = chunk_facing_edges(chunk, shapes)
    side_top = max(int(side.max()) for side in (heights[0], heights[15], heights[:, 0], heights[:, 15]))
    check("edges: the four sides are kept up to their highest block",
          {len(edge) for edge in edges.values()} == {side_top - edge_min + 1}
          and side_top + 1 < (max(chunk._sections_by_y) + 1) * 16 and any(edge[-1].any() for edge in edges.values()),
          ({side: len(edge) for side, edge in edges.items()}, edge_min, side_top))
    air = ("minecraft:air", "minecraft:cave_air")
    picks = [(z, x) for z in (2, 5, 8, 11, 13) for x in (2, 5, 8, 11, 13)
             if all(chunk.get_block(x, int(heights[z, x]) + rise, z).name in air for rise in range(1, 46))
             and all(heights[z + dz, x + dx] <= heights[z, x] for dz, dx in ((0, 1), (0, -1), (1, 0), (-1, 0)))
             and all(chunk.get_block(x + dx, int(heights[z, x]) + rise, z + dz).name in air
                     for dz, dx in ((0, 1), (0, -1), (1, 0), (-1, 0)) for rise in range(1, 8))]
    picks = [pick for n, pick in enumerate(picks) if all(abs(pick[0] - other[0]) + abs(pick[1] - other[1]) > 2
                                                         for other in picks[:n])][:3]
    check("three open columns are found", len(picks) == 3, picks)
    if len(picks) == 3:
        (z1, x1), (z2, x2), (z3, x3) = picks
        h1, h2, h3 = (int(heights[z, x]) for z, x in picks)
        for (z, x), y in zip(picks, (h1 + 12, h2 + 40, h3 + 6)):
            fill((bx + x, y, bz + z), (bx + x, y, bz + z), "minecraft:oak_leaves")
        surface, _ends = tile(b_x, b_z)
        centre, low, high, up, down = parts(surface[:, :, :3])
        level = low == high
        first = over(centre, bx + x1, bx + x1, bz + z1, bz + z1)
        check("tile: a leaf 11 over the ground floats", int((first & down & (low == h1 + 12)).sum()) == 1)
        third = over(centre, bx + x3, bx + x3, bz + z3, bz + z3, margin=0.1)
        check("tile: a leaf 5 over the ground is one body with it", not (third & down & (low > h3)).any()
              and int((third & ~level & (low > h3) & (high <= h3 + 7)).sum()) == 4 * 6,
              int((third & ~level & (low > h3) & (high <= h3 + 7)).sum()))
        chunk = region_lod._read_chunk(world, region, dimension, b_x, b_z)
        columns = region_lod.ChunkColumns(chunk, shapes)
        tops, _ids = columns.tops()
        check("far: the leaves are their columns' tops",
              [int(tops[z, x]) for z, x in picks] == [h1 + 12, h2 + 40, h3 + 6], [int(tops[z, x]) for z, x in picks])
        check("far: no gap is looked for over a ground that nothing is over", columns.gaps(1000) is None)
        gaps = columns.gaps(h2 - 1)
        check(f"far: a leaf more than {region_lod.FAR_LEAF_REACH} over the ground has a gap under it",
              gaps is not None and int(gaps[1][z2, x2]) == h2 + 40 and int(gaps[0][z2, x2]) == h2,
              None if gaps is None else (int(gaps[1][z2, x2]), int(gaps[0][z2, x2]), h2))
        gaps = columns.gaps(h1 - 1)
        check("far: a leaf 11 over the ground has none: no tree floats far away",
              gaps is None or int(gaps[1][z1, x1]) == NO, None if gaps is None else int(gaps[1][z1, x1]))

    # The region with these edits, as the far terrain reads it.
    found = region_lod.region_columns(world, dimension, rx, rz, 4, colors, shapes)
    floats = region_lod.open_gaps(found["heights"], found["floor"], found["under"])
    slab = (slice(20 * 16 + 3, 20 * 16 + 13), slice(20 * 16 + 3, 20 * 16 + 13))
    cover = (slice(9 * 16, 12 * 16), slice(9 * 16, 12 * 16))
    check("far: the slab's underside and the ground under it are found",
          found["under"] is not None and bool((found["under"][slab] == 220).all())
          and bool(((found["floor"][slab] != NO) & (found["floor"][slab] < 200)).all()))
    check("far: the slab floats", floats is not None and bool(floats[slab].all()))
    check("far: so does the whole cover, 24 columns in from its rim", floats is not None and bool(floats[cover].all()),
          None if floats is None else int(floats[cover].sum()))
    built = region_lod.region_mesh(found, rx, rz, 4)
    quads, colours = far_quads(built)
    index = 20 * 32 + 20
    part = slice(int(built[1][index]) // 4, int(built[1][index] + built[2][index]) // 4)  # the slab's chunk
    centre, low, high, up, down = parts(quads[part])
    level = low == high
    check("far: the slab's chunk has a box in each of its 16 cells", int((level & down & (low == 220)).sum()) == 16
          and int((level & up & (low >= 223)).sum()) == 16,
          (int((level & down & (low == 220)).sum()), int((level & up & (low >= 223)).sum())))
    check("far: and its ground in each", int((level & up & (high < 200)).sum()) == 16, int((level & up & (high < 200)).sum()))
    check("far: nothing goes from the slab down to the ground", not ((low < 200) & (high > 210)).any(),
          int(((low < 200) & (high > 210)).sum()))
    plain = colours[part][level & up & (low == 223)]  # (the cells without leaves or water)
    check("far: the boxes are stone grey, also at the slab's edge",
          len(plain) == 13 and bool((np.abs(plain[:, 0] - plain[:, 1]) <= 12).all())
          and bool((np.abs(plain[:, 1] - plain[:, 2]) <= 12).all()), np.unique(plain, axis=0).tolist())

    # ---- the editor draws it: the edited region by itself, the others by the workers
    def wait_loaded(seconds=240):
        begin = time.perf_counter()
        quiet = None
        while time.perf_counter() - begin < seconds:
            pygame.event.pump()
            app._draw()
            if app.mesh_jobs or app.mesh_priority_queue or app.far_terrain.jobs:
                quiet = None
            elif quiet is None:
                quiet = time.perf_counter()
            elif time.perf_counter() - quiet > 1.5:
                return True
        return False

    app.view_distance = 32
    eye, target = (ax - 150.0, 262.0, az - 150.0), (ax + 8.0, 221.0, az + 8.0)  # the slab is 13 chunks away: a tile
    app.camera_pos[:] = eye
    dx, dy, dz = (target[i] - eye[i] for i in range(3))
    app.yaw = math.degrees(math.atan2(dx, -dz)) % 360.0
    app.pitch = math.degrees(math.asin(dy / math.sqrt(dx * dx + dy * dy + dz * dz)))
    check("the world is read out to 32 chunks", wait_loaded())
    check("the slab's chunk is drawn as a surface tile", int(app.mesh_detail_cache.get((a_x, a_z), -1)) == DETAIL_SURFACE,
          app.mesh_detail_cache.get((a_x, a_z)))
    entry = app.far_terrain.regions.get((dimension, rx, rz))
    check("the editor's far terrain of the edited region is this mesh",
          bool(entry) and bool(entry["buffer"]) and entry["cell"] == 4 and entry["vertices"] == len(built[0]),
          None if not entry else (entry["cell"], entry.get("vertices"), len(built[0])))
    others = sum(1 for key, other in app.far_terrain.regions.items() if other["buffer"] and key != (dimension, rx, rz))
    check("the regions around it come from the workers", others >= 3, others)
    glFinish()
    w, h = app.size
    pixels = np.frombuffer(glReadPixels(0, 0, w, h, GL_RGB, GL_UNSIGNED_BYTE), np.uint8).reshape(h, w, 3)[::-1]
    pygame.image.save(pygame.surfarray.make_surface(pixels.swapaxes(0, 1).copy()), str(out / "floating.png"))

    app._shutdown(); pygame.quit()
    print("FAILS", fails, flush=True)


if __name__ == "__main__":
    main()
