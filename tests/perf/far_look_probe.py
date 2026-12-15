"""How finer far terrain would look and what it would cost: the same views with
the cell sizes in use (4, 8 and 16 blocks) and with finer ones, as pictures,
with the size of the far terrain, the time to make it and the frame time.
Args: world (a copy), out."""
import json
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.pop("DAIKU_OUTSIDE_FACES", None)

# name: (((cell, up to this many chunks away), ..., (the cell past that, None)), region_lod.COLOR_BAND)
# With a colour band the regions are made by the editor itself, one at a time (the
# workers do not know of the trial), so the time to make them says nothing.
SCHEMES = {
    "now_4_8_16": (((4, 40), (8, 96), (16, None)), None),
    "now_4_8_16_band": (((4, 40), (8, 96), (16, None)), 2),
    "finer_2_4_8": (((2, 40), (4, 96), (8, None)), None),
    "finer_2_4_8_band": (((2, 40), (4, 96), (8, None)), 2),
    "finest_1_2_4": (((1, 40), (2, 96), (4, None)), None),
}


def main():
    world_path, out = Path(sys.argv[1]), Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    import numpy as np
    import pygame
    from daiku.pygame_app import PygameEditor  # first: PyOpenGL options
    from OpenGL.GL import GL_RGB, GL_UNSIGNED_BYTE, glFinish, glReadPixels
    from daiku.render import far_terrain, region_lod
    app = PygameEditor(); pygame.display.flip = glFinish
    app._ask_save_changes = lambda: False
    app._load_world(world_path); app.screen = "editor"
    app._set_ui_hidden(True)
    app.far_terrain.memory_limit = 4096 * 1024 * 1024  # measure, do not stop short
    app.camera_pos[1] += 50.0
    app.pitch = -14.0
    first_yaw = app.yaw

    def frame():
        pygame.event.pump()
        app._draw()

    def settle(limit=600):
        begin = time.perf_counter()
        quiet = None
        while time.perf_counter() - begin < limit:
            frame()
            if app.mesh_jobs or app.mesh_priority_queue or app.far_terrain.jobs:
                quiet = None
            elif quiet is None:
                quiet = time.perf_counter()
            elif time.perf_counter() - quiet > 1.5:
                break
        return time.perf_counter() - begin - 1.5

    def shot(name):
        frame(); glFinish()
        w, h = app.size
        pixels = np.frombuffer(glReadPixels(0, 0, w, h, GL_RGB, GL_UNSIGNED_BYTE), np.uint8).reshape(h, w, 3)[::-1]
        pygame.image.save(pygame.surfarray.make_surface(pixels.swapaxes(0, 1).copy()), str(out / name))

    # Everything the camera will look at as chunk meshes first, so only the far terrain differs.
    for turn in range(4):
        app.yaw = (first_yaw + 90.0 * turn) % 360.0
        settle()
    result = {"view_distance": app.view_distance, "detail_distance": app.detail_distance,
              "chunk_meshes": len(app.mesh_cache), "schemes": {}}
    real_update = app.far_terrain.update
    for name, (steps, band) in SCHEMES.items():
        def cell_for(distance, steps=steps):
            for cell, limit in steps:
                if limit is None or distance <= limit:
                    return cell
        far_terrain.cell_size_for = cell_for
        region_lod.COLOR_BAND = band
        if band is None:
            app.far_terrain.update = real_update
        else:
            def update(*args):
                return real_update(*args[:6], None, *args[7:])  # no worker pool: made in this process
            app.far_terrain.update = update
        app.far_terrain.clear()
        app.yaw = first_yaw
        seconds = settle()
        entry = {"seconds_to_make": round(seconds, 1),
                 "regions": sum(1 for region in app.far_terrain.regions.values() if region["buffer"]),
                 "cells": sorted({region["cell"] for region in app.far_terrain.regions.values() if region["buffer"]}),
                 "MB": round(app.far_terrain.bytes / 2**20, 1)}
        times = []
        for turn in range(4):
            app.yaw = (first_yaw + 90.0 * turn) % 360.0
            settle(20)
            begin = time.perf_counter()
            for _ in range(100):
                frame()
            times.append(round((time.perf_counter() - begin) * 10, 2))
            shot(f"far_{turn}_{name}.png")
        entry["frame_ms"] = times
        result["schemes"][name] = entry
        print(json.dumps({name: entry}), flush=True)
    (out / "far_look_result.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    app._shutdown(); pygame.quit()


if __name__ == "__main__":
    main()
