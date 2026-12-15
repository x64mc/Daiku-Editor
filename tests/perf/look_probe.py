"""Pictures of given views of a world, with what was drawn for each (to compare
the drawing before and after a change). Args: world (a copy), out.

The views come from the environment: PROBE_VIEWS is "name:x,y,z>x,y,z;..." (the
camera's place, then the place it looks at) and PROBE_PREFIX starts the file
names (run_perf.ps1 -Look "..." -Prefix before)."""
import json
import math
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")


def main():
    world_path, out = Path(sys.argv[1]), Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    prefix = os.environ.get("PROBE_PREFIX", "view")
    views = []
    for part in os.environ.get("PROBE_VIEWS", "").split(";"):
        if part.strip():
            name, _, places = part.partition(":")
            eye, _, target = places.partition(">")
            views.append((name.strip(), [float(v) for v in eye.split(",")], [float(v) for v in target.split(",")]))
    import numpy as np
    import pygame
    from daiku.pygame_app import PygameEditor  # first: PyOpenGL options
    from OpenGL.GL import GL_RGB, GL_UNSIGNED_BYTE, glFinish, glReadPixels
    app = PygameEditor(); pygame.display.flip = glFinish
    app._ask_save_changes = lambda: False
    app._load_world(world_path); app.screen = "editor"
    app._set_ui_hidden(True)

    def frame():
        pygame.event.pump()
        app._draw()

    def settle(limit=300):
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
        return round(time.perf_counter() - begin - 1.5, 1)

    result = {"view_distance": app.view_distance, "detail_distance": app.detail_distance, "views": {}}
    if not views:
        views = [("start", list(app.camera_pos), None)]
    for name, eye, target in views:
        app.camera_pos[:] = eye
        if target is not None:
            dx, dy, dz = (target[i] - eye[i] for i in range(3))
            app.yaw = math.degrees(math.atan2(dx, -dz)) % 360.0
            app.pitch = math.degrees(math.asin(dy / math.sqrt(dx * dx + dy * dy + dz * dz)))
        seconds = settle()
        begin = time.perf_counter()
        for _ in range(100):
            frame()
        frame_ms = round((time.perf_counter() - begin) * 10, 2)
        frame(); glFinish()
        w, h = app.size
        pixels = np.frombuffer(glReadPixels(0, 0, w, h, GL_RGB, GL_UNSIGNED_BYTE), np.uint8).reshape(h, w, 3)[::-1]
        pygame.image.save(pygame.surfarray.make_surface(pixels.swapaxes(0, 1).copy()), str(out / f"{prefix}_{name}.png"))
        kinds = {0: "full", 1: "surface", 2: "outside"}
        entry = {"seconds": seconds, "frame_ms": frame_ms,
                 "meshes": {label: sum(1 for value in app.mesh_detail_cache.values() if int(value) == kind)
                            for kind, label in kinds.items()},
                 "mesh_MB": round(app.mesh_bytes / 2**20, 1),
                 "far_regions": sum(1 for region in app.far_terrain.regions.values() if region["buffer"]),
                 "far_MB": round(app.far_terrain.bytes / 2**20, 2)}
        result["views"][name] = entry
        print(json.dumps({name: entry}), flush=True)
    (out / f"{prefix}_result.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    app._shutdown(); pygame.quit()


if __name__ == "__main__":
    main()
