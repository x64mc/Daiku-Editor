"""What full detail is made of: how large a chunk's full mesh and surface tile
are, and how many of the cube faces a full mesh draws can be seen from outside
at all (the rest are in caves and other closed hollows). Args: world (a copy), out."""
import json
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

SIDE = 12   # chunks along each side of the area that is read
MARGIN = 1  # chunks at its edge that are read but not counted (their neighbours are unknown)


def main():
    world_path, out = Path(sys.argv[1]), Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    import numpy as np
    import pygame
    from daiku.pygame_app import PygameEditor  # first: PyOpenGL options
    from OpenGL.GL import glFinish
    from daiku.render.chunk_mesh import _is_full_cube, _occludes_neighbor, _section_indices
    from daiku.render.region_lod import _read_chunk
    app = PygameEditor(); pygame.display.flip = glFinish
    app._ask_save_changes = lambda: False
    app._load_world(world_path); app.screen = "editor"
    world, dimension = app.world, app.dimension
    shapes = app.minecraft_textures.block_shapes
    solid_of = {}

    def is_solid(name):
        found = solid_of.get(name)
        if found is None:
            found = solid_of[name] = bool(_is_full_cube(name, shapes) and _occludes_neighbor(name)
                                          and not name.endswith("air"))
        return found

    def area(center_x, center_z):
        """solid[y, z, x] of SIDE x SIDE chunks, the lowest y, and the chunks found."""
        first_x, first_z = center_x - SIDE // 2, center_z - SIDE // 2
        columns = {}
        low, high = 10**6, -10**6
        for dz in range(SIDE):
            for dx in range(SIDE):
                cx, cz = first_x + dx, first_z + dz
                region = world.open_region(cx >> 5, cz >> 5, dimension)
                chunk = _read_chunk(world, region, dimension, cx, cz)
                if chunk is None or not chunk._sections_by_y:
                    continue
                columns[(dx, dz)] = chunk
                low, high = min(low, min(chunk._sections_by_y)), max(high, max(chunk._sections_by_y))
        if not columns:
            return None
        solid = np.zeros(((high - low + 1) * 16, SIDE * 16, SIDE * 16), dtype=bool)
        for (dx, dz), chunk in columns.items():
            for section_y, section in chunk._sections_by_y.items():
                container = section.get("block_states", section.get("BlockStates"))
                if container is None:
                    continue
                palette, indices = _section_indices(chunk, section_y, container)
                lut = np.fromiter((is_solid(str(entry.get("Name", "minecraft:air"))) for entry in palette),
                                  dtype=bool, count=len(palette))
                if lut.any():
                    y0 = (section_y - low) * 16
                    solid[y0:y0 + 16, dz * 16:dz * 16 + 16, dx * 16:dx * 16 + 16] = lut[indices]
        return solid, columns, (first_x, first_z)

    def seen_from_outside(solid, depths=()):
        """Open cells joined to the sky through open cells (not through the area's sides);
        also, for each depth, the cells within that many steps of a cell open straight to the sky."""
        open_cells = ~solid
        reached = np.logical_and.accumulate(open_cells[::-1], axis=0)[::-1].copy()  # straight down from the sky
        frontier = reached
        steps = 0
        at_depth = {0: reached.copy()} if 0 in depths else {}
        while frontier.any():
            grown = np.zeros_like(reached)
            grown[1:] |= frontier[:-1]; grown[:-1] |= frontier[1:]
            grown[:, 1:] |= frontier[:, :-1]; grown[:, :-1] |= frontier[:, 1:]
            grown[:, :, 1:] |= frontier[:, :, :-1]; grown[:, :, :-1] |= frontier[:, :, 1:]
            frontier = grown & open_cells & ~reached
            reached |= frontier
            steps += 1
            if steps in depths:
                at_depth[steps] = reached.copy()
        return reached, steps, at_depth

    def faces(solid, shown):
        """Cube faces next to a cell in `shown`, counted in the inner chunks: (top, sides, bottom)."""
        m = MARGIN * 16
        inner = (slice(None), slice(m, -m), slice(m, -m))
        above = np.ones_like(shown); above[:-1] = shown[1:]   # above the area is the sky
        below = np.zeros_like(shown); below[1:] = shown[:-1]  # below it nothing is drawn
        top = int((solid & above)[inner].sum())
        bottom = int((solid & below)[inner].sum())
        sides = 0
        for axis, step in ((1, 1), (1, -1), (2, 1), (2, -1)):
            sides += int((solid & np.roll(shown, -step, axis=axis))[inner].sum())  # (the wrap is in the margin)
        return top, sides, bottom

    result = {"areas": []}
    place = app.camera_pos
    centers = [("around the player", int(place[0] // 16), int(place[2] // 16))]
    biggest = max(world.region_directory(dimension).glob("r.*.*.mca"), key=lambda f: f.stat().st_size)
    rx, rz = (int(part) for part in biggest.name.split(".")[1:3])
    centers.append(("the middle of the fullest region", rx * 32 + 16, rz * 32 + 16))
    for label, center_x, center_z in centers:
        begin = time.perf_counter()
        made = area(center_x, center_z)
        if made is None:
            continue
        solid, columns, (first_x, first_z) = made
        reached, steps, at_depth = seen_from_outside(solid, (0, 2, 4, 8, 16, 32))
        all_faces = faces(solid, ~solid)
        seen_faces = faces(solid, reached)
        near_sky = {depth: round(sum(faces(solid, cells)) / max(1, sum(all_faces)), 3)
                    for depth, cells in sorted(at_depth.items())}
        # The real meshes of the inner chunks: full detail and surface tile.
        full = surface = cube_full = counted = 0
        for (dx, dz) in columns:
            if not (MARGIN <= dx < SIDE - MARGIN and MARGIN <= dz < SIDE - MARGIN):
                continue
            counted += 1
            for surface_only in (False, True):
                built = app._load_chunk_vertices(world, dimension, first_x + dx, first_z + dz,
                                                 *app._texture_args(), surface_only)
                if built is None:
                    continue
                vertices, ends = built
                if surface_only:
                    surface += len(vertices)
                else:
                    full += len(vertices)
                    cube_full += int(ends[0])
        entry = {
            "area": label, "chunks_counted": counted, "seconds": round(time.perf_counter() - begin, 1),
            "fill_steps": steps,
            "cube_faces_all": sum(all_faces), "cube_faces_seen": sum(seen_faces),
            "seen_share": round(sum(seen_faces) / max(1, sum(all_faces)), 3),
            "share_within_steps_of_open_sky": near_sky,
            "seen_top_sides_bottom": seen_faces, "all_top_sides_bottom": all_faces,
            "full_vertices_per_chunk": round(full / max(1, counted)),
            "full_cube_share": round(cube_full / max(1, full), 3),
            "surface_vertices_per_chunk": round(surface / max(1, counted)),
            "full_KB_per_chunk": round(full * 32 / 1024 / max(1, counted), 1),
            "surface_KB_per_chunk": round(surface * 32 / 1024 / max(1, counted), 1),
        }
        result["areas"].append(entry)
        print(json.dumps(entry), flush=True)
    (out / "detail_result.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    app._shutdown(); pygame.quit()


if __name__ == "__main__":
    main()
