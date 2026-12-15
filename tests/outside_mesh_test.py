"""The trial of outside-only meshes (DAIKU_OUTSIDE_FACES): which cells count as
seen from outside the ground, that an outside mesh is a part of the full mesh
with the whole surface in it, that nothing changes unless the trial is asked
for, and how the editor swaps full and outside meshes as the camera moves.
Args: world, out."""
import math
import os
import sys
import time
from pathlib import Path


def main():
    os.environ.pop("DAIKU_OUTSIDE_FACES", None)
    import numpy as np
    import pygame
    from daiku.pygame_app import PygameEditor  # first: PyOpenGL options
    from OpenGL.GL import glFinish
    from daiku.render import chunk_mesh
    from daiku.render.chunk_mesh import (DETAIL_FULL, DETAIL_OUTSIDE, DETAIL_SURFACE, FACING_OPAQUE,
                                         seen_from_outside)
    from daiku.world.chunk import BlockState
    world_path = Path(sys.argv[1])
    fails = []

    def check(name, ok, info=""):
        print(("PASS " if ok else "FAIL ") + name, info, flush=True)
        if not ok:
            fails.append(name)

    # ---- which cells are seen: a made-up chunk, axes [y, z, x], ground up to layer 10
    def ground():
        padded = np.zeros((22, 18, 18), dtype=np.uint8)
        padded[1:11] = FACING_OPAQUE
        return padded

    padded = ground()
    padded[4:6, 5:8, 5:8] = 0   # a closed hollow
    padded[3:11, 12, 12] = 0    # a shaft down from the surface
    padded[3, 12, 10:12] = 0    # with a room at its foot
    before = padded.copy()
    seen = seen_from_outside(padded)
    check("the chunk's cells are left as they were", np.array_equal(padded, before))
    check("the air over the ground is seen", bool(seen[11:, 1:17, 1:17].all()))
    check("a closed hollow is not", not seen[4:6, 5:8, 5:8].any())
    check("a shaft from the surface and the room at its foot are",
          bool(seen[3:11, 12, 12].all() and seen[3, 12, 10:12].all()))
    check("no opaque cell is", not seen[padded == FACING_OPAQUE].any())
    check("nothing under the world is", not seen[0].any())
    check("the corner columns (no neighbour's) are not", not seen[:, 0, 0].any() and not seen[:, 17, 17].any())

    padded = ground()
    padded[3:11, 12, 12] = 0
    padded[3, 12, 2:12] = 0     # a long tunnel from the shaft's foot
    steps = chunk_mesh.OUTSIDE_STEPS
    chunk_mesh.OUTSIDE_STEPS = 3
    seen = seen_from_outside(padded)
    chunk_mesh.OUTSIDE_STEPS = steps
    check("a tunnel is followed for OUTSIDE_STEPS cells", bool(seen[3, 12, 9:12].all()) and not seen[3, 12, 2:9].any(),
          seen[3, 12, 2:12].astype(int).tolist())
    check("and to its end when that is near enough", bool(seen_from_outside(padded)[3, 12, 2:12].all()))

    padded = ground()
    padded[9, 0:4, 5] = 0       # comes in from the north neighbour just under the surface
    padded[2, 0:4, 8] = 0       # and another one deep down
    seen = seen_from_outside(padded)
    check("a hollow from a neighbour, near the surface: seen", bool(seen[9, 0:4, 5].all()))
    check("a hollow from a neighbour, deep down: not seen", not seen[2, 0:4, 8].any())

    padded = ground()
    padded[:, 1:17, 17] = 0     # no chunk to the east: the world ends here
    padded[5, 8, 14:17] = 0     # a hollow that opens on that side
    seen = seen_from_outside(padded)
    check("at the world's edge the side is open: a hollow there is seen",
          bool(seen[1:, 1:17, 17].all() and seen[5, 8, 14:17].all()))

    # ---- the editor, as it is without the trial
    app = PygameEditor(); pygame.display.flip = glFinish
    app._ask_save_changes = lambda: False
    check("the trial is off unless it is asked for", app.outside_from is None, app.outside_from)
    check("and the window title says nothing of it", "OUTSIDE" not in pygame.display.get_caption()[0],
          pygame.display.get_caption()[0])
    app._load_world(world_path); app.screen = "editor"

    def wait_loaded(seconds=120):
        begin = time.perf_counter()
        quiet = None
        while time.perf_counter() - begin < seconds:
            pygame.event.pump()
            app._draw()
            if app.mesh_jobs or app.mesh_priority_queue or app.far_terrain.jobs:
                quiet = None
            elif quiet is None:
                quiet = time.perf_counter()
            elif time.perf_counter() - quiet > 1.0:
                return True
        return False

    def kinds_by_ring():
        """{ring: {kind: count}} of the meshes held, from where the last scan began."""
        cx, cz = (math.floor(app.mesh_scan_position[axis] / 16) for axis in (0, 2))
        found = {}
        for (x, z), kind in app.mesh_detail_cache.items():
            ring = max(abs(x - cx), abs(z - cz))
            found.setdefault(ring, {}).setdefault(int(kind), 0)
            found[ring][int(kind)] += 1
        return found

    def only(rings, low, high, kind):
        """Every mesh from ring `low` to `high` is of this kind, and there are some."""
        held = [found for ring, found in rings.items() if low <= ring <= high]
        return bool(held) and all(set(found) == {kind} for found in held)

    check("the world is read", wait_loaded() and len(app.mesh_cache) > 100, len(app.mesh_cache))
    kinds = {int(kind) for kind in app.mesh_detail_cache.values()}
    check("without the trial: full meshes and surface tiles, as before", kinds == {DETAIL_FULL, DETAIL_SURFACE}, kinds)
    rings = kinds_by_ring()
    check("full up to the detail distance, surface tiles past it",
          only(rings, 0, app.detail_distance, DETAIL_FULL) and only(rings, app.detail_distance + 1, 99, DETAIL_SURFACE),
          app.detail_distance)

    # ---- an outside mesh against the full mesh and the surface tile of the same chunk
    def quads(cx, cz, detail):
        built = app._load_chunk_vertices(app.world, app.dimension, cx, cz, *app._texture_args(), detail)
        if built is None:
            return np.zeros((0, 4, 8), dtype=np.float32), (0, 0, 0, 0)
        return built[0].reshape(-1, 4, 8), built[1]

    cx, cz = (math.floor(app.camera_pos[axis] / 16) for axis in (0, 2))
    full_total = outside_total = chunks = 0
    not_in_full = surface_missing = surface_tops = models_full = models_outside = 0
    for dz in range(-3, 3):
        for dx in range(-3, 3):
            full, full_ends = quads(cx + dx, cz + dz, DETAIL_FULL)
            outside, outside_ends = quads(cx + dx, cz + dz, DETAIL_OUTSIDE)
            surface, _ends = quads(cx + dx, cz + dz, DETAIL_SURFACE)
            if not len(full):
                continue
            chunks += 1
            full_total += len(full)
            outside_total += len(outside)
            models_full += (full_ends[1] - full_ends[0]) // 4
            models_outside += (outside_ends[1] - outside_ends[0]) // 4
            in_full = {quad.tobytes() for quad in full}
            not_in_full += sum(1 for quad in outside if quad.tobytes() not in in_full)
            places = {quad[:, :3].tobytes() for quad in outside}
            full_places = {quad[:, :3].tobytes() for quad in full}
            # The surface tile's level quads (no skirts) that the full mesh has too: a tile
            # draws a stair or a fence as a whole cube, which no other mesh does.
            tops = [quad[:, :3].tobytes() for quad in surface[(surface[:, :, 1] == surface[:, :1, 1]).all(axis=1)]]
            tops = [place for place in tops if place in full_places]
            surface_tops += len(tops)
            surface_missing += sum(1 for place in tops if place not in places)
    check("36 chunks were compared", chunks == 36, chunks)
    check("every face of an outside mesh is a face of the full mesh", not_in_full == 0, not_in_full)
    check("every top face of the surface is in the outside mesh", surface_missing == 0 and surface_tops > 8000,
          (surface_missing, surface_tops))
    check("an outside mesh is under half of the full mesh", 0 < outside_total < full_total * 0.5,
          (outside_total, full_total))
    check("models and plants above the ground are kept", 0 < models_outside <= models_full,
          (models_outside, models_full))

    # ---- the trial: full near the camera, outside meshes to the detail distance
    def read_again():
        for key in tuple(app.mesh_cache):
            app._evict_mesh(key)
        app.empty_meshes.clear()
        app.mesh_candidate_cache_key = None
        return wait_loaded()

    app.detail_distance = 6
    app.outside_from = 2
    app._set_world_caption()
    check("the window title says that the trial is on", pygame.display.get_caption()[0].endswith("[DAIKU_OUTSIDE_FACES=2]"),
          pygame.display.get_caption()[0])
    check("read again with the trial on", read_again() and len(app.mesh_cache) > 100, len(app.mesh_cache))
    rings = kinds_by_ring()
    check("full meshes up to 2 chunks", only(rings, 0, 2, DETAIL_FULL), {r: rings.get(r) for r in range(0, 3)})
    check("outside meshes from 3 to 6 chunks", only(rings, 3, 6, DETAIL_OUTSIDE), {r: rings.get(r) for r in range(3, 7)})
    check("surface tiles past 6 chunks", only(rings, 7, 99, DETAIL_SURFACE), {r: rings.get(r) for r in range(7, 10)})

    # The camera flies six chunks on: full meshes come with it, the ones left behind shrink.
    app.camera_pos[0] += 96.0
    check("read after flying six chunks", wait_loaded())
    rings = kinds_by_ring()
    check("full meshes around the new place", only(rings, 0, 2, DETAIL_FULL), {r: rings.get(r) for r in range(0, 3)})
    check("the full meshes left behind are outside meshes again", only(rings, 5, 6, DETAIL_OUTSIDE),
          {r: rings.get(r) for r in range(3, 7)})

    # An edit in an outside chunk (meshed by the editor itself, not by a worker): still an outside mesh.
    cx, cz = (math.floor(app.mesh_scan_position[axis] / 16) for axis in (0, 2))
    key = next((point for point, kind in app.mesh_detail_cache.items()
                if kind == DETAIL_OUTSIDE and max(abs(point[0] - cx), abs(point[1] - cz)) == 5), None)
    if key is None:
        check("an outside mesh five chunks away", False)
    else:
        corners = app.mesh_cache[key][1]
        x, z = key[0] * 16 + 8, key[1] * 16 + 8
        app.selection_world = ((x, 200, z), (x, 200, z))
        app._box_edit(lambda _b: BlockState("minecraft:stone"), "Fill", inside=None)
        check("read after an edit", wait_loaded())
        check("an edited outside chunk is an outside mesh again", app.mesh_detail_cache.get(key) == DETAIL_OUTSIDE,
              app.mesh_detail_cache.get(key))
        check("with the new block's six faces", app.mesh_cache[key][1] == corners + 24,
              (app.mesh_cache[key][1], corners))

    app._shutdown(); pygame.quit()
    print("FAILS", fails, flush=True)


if __name__ == "__main__":
    main()
