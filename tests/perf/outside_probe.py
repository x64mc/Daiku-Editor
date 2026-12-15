"""The trial of outside-only meshes (chunk_mesh.DETAIL_OUTSIDE), chunk by chunk:
how large a full mesh, an outside mesh and a surface tile of the same chunks are
and how long each takes to build. With --images it also draws the same views
with full meshes and with outside meshes and counts the pixels that differ.
Args: world (a copy), out [--images]."""
import json
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.pop("DAIKU_OUTSIDE_FACES", None)

SIDE = 16  # chunks along each side of the area that is measured


def main():
    world_path, out = Path(sys.argv[1]), Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    import numpy as np
    import pygame
    from daiku.pygame_app import PygameEditor  # first: PyOpenGL options
    from OpenGL.GL import GL_RGB, GL_UNSIGNED_BYTE, glFinish, glReadPixels
    from daiku.render.chunk_mesh import DETAIL_FULL, DETAIL_OUTSIDE, DETAIL_SURFACE
    import daiku.render.mesh_worker as mesh_worker
    app = PygameEditor(); pygame.display.flip = glFinish
    app._ask_save_changes = lambda: False
    app._load_world(world_path); app.screen = "editor"
    world, dimension = app.world, app.dimension
    names = {DETAIL_FULL: "full", DETAIL_OUTSIDE: "outside", DETAIL_SURFACE: "surface"}

    place = app.camera_pos
    centers = [("around the player", int(place[0] // 16), int(place[2] // 16))]
    biggest = max(world.region_directory(dimension).glob("r.*.*.mca"), key=lambda f: f.stat().st_size)
    rx, rz = (int(part) for part in biggest.name.split(".")[1:3])
    centers.append(("the middle of the fullest region", rx * 32 + 16, rz * 32 + 16))
    result = {"areas": []}
    for label, center_x, center_z in centers:
        totals = {name: {"vertices": 0, "cube": 0, "seconds": 0.0} for name in names.values()}
        counted = 0
        for dz in range(SIDE):
            for dx in range(SIDE):
                cx, cz = center_x - SIDE // 2 + dx, center_z - SIDE // 2 + dz
                if world.open_chunk(cx, cz, dimension) is None:
                    continue
                counted += 1
                # (the first build of a chunk also reads it and its neighbours: not timed)
                app._load_chunk_vertices(world, dimension, cx, cz, *app._texture_args(), DETAIL_FULL)
                for detail, name in names.items():
                    begin = time.perf_counter()
                    built = app._load_chunk_vertices(world, dimension, cx, cz, *app._texture_args(), detail)
                    totals[name]["seconds"] += time.perf_counter() - begin
                    if built is not None:
                        totals[name]["vertices"] += len(built[0])
                        totals[name]["cube"] += int(built[1][0])
        entry = {"area": label, "chunks": counted}
        for name, total in totals.items():
            entry[name] = {"KB_per_chunk": round(total["vertices"] * 32 / 1024 / max(1, counted), 1),
                           "cube_KB_per_chunk": round(total["cube"] * 32 / 1024 / max(1, counted), 1),
                           "ms_per_chunk": round(total["seconds"] * 1000 / max(1, counted), 2)}
        entry["outside_share_of_full"] = round(totals["outside"]["vertices"] / max(1, totals["full"]["vertices"]), 3)
        result["areas"].append(entry)
        print(json.dumps(entry), flush=True)

    if "--images" in sys.argv:
        # The same views with every chunk in full and with every chunk as an outside
        # mesh (outside_from 0, the hardest case: also the chunks next to the camera).
        mesh_worker.default_worker_count = lambda: 6
        app.detail_distance = 16
        app.view_distance = 16

        def settle():
            quiet = None
            begin = time.perf_counter()
            while time.perf_counter() - begin < 180:
                pygame.event.pump(); app._draw()
                if app.mesh_jobs or app.mesh_priority_queue or app.far_terrain.jobs:
                    quiet = None
                elif quiet is None:
                    quiet = time.perf_counter()
                elif time.perf_counter() - quiet > 1.5:
                    break

        def shot(name):
            app._draw(); glFinish()
            w, h = app.size
            pixels = np.frombuffer(glReadPixels(0, 0, w, h, GL_RGB, GL_UNSIGNED_BYTE), np.uint8).reshape(h, w, 3)[::-1]
            pygame.image.save(pygame.surfarray.make_surface(pixels.swapaxes(0, 1).copy()), str(out / name))
            return pixels.astype(np.int16)

        def drop_meshes():
            for future in app.mesh_jobs.values():
                future.cancel()
            for key in tuple(app.mesh_cache):
                app._evict_mesh(key)
            app.mesh_jobs.clear(); app.mesh_job_revisions.clear(); app.mesh_job_detail.clear()
            app.empty_meshes.clear(); app.mesh_candidate_cache_key = None

        start = tuple(app.camera_pos)
        ground = start[1]
        views = [("level", (start[0], ground + 2.0, start[2]), None, -5.0),
                 ("above", (start[0], ground + 40.0, start[2]), None, -30.0),
                 ("high", (start[0], ground + 120.0, start[2]), None, -55.0)]
        result["views"] = []
        for view_name, position, yaw, pitch in views:
            images = {}
            for mode, outside_from in (("full", None), ("outside", 0)):
                app.outside_from = outside_from
                drop_meshes()
                app.camera_pos[:] = position
                if yaw is not None:
                    app.yaw = yaw
                app.pitch = pitch
                settle()
                images[mode] = shot(f"view_{view_name}_{mode}.png")
                vertices = sum(entry[1] for entry in app.mesh_cache.values())
                result.setdefault("view_vertices_M", {})[f"{view_name}_{mode}"] = round(vertices / 1e6, 2)
            differ = np.abs(images["full"] - images["outside"]).max(axis=2) > 8
            pygame.image.save(pygame.surfarray.make_surface(
                (np.repeat(differ[:, :, None], 3, axis=2) * 255).astype(np.uint8).swapaxes(0, 1).copy()),
                str(out / f"view_{view_name}_differ.png"))
            entry = {"view": view_name, "pixels_that_differ": int(differ.sum()),
                     "share": round(float(differ.mean()), 5)}
            result["views"].append(entry)
            print(json.dumps(entry), flush=True)
        print(json.dumps({"view_vertices_M": result["view_vertices_M"]}), flush=True)
        app.outside_from = None

    (out / "outside_result.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    app._shutdown(); pygame.quit()


if __name__ == "__main__":
    main()
