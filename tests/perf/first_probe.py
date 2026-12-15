"""How soon the chunks around the camera are drawn after a world is opened,
with the frames paced as in the editor itself (frame limit, vertical sync).
Args: world (a copy), out [--menu SECONDS] [--cold].

Prints one JSON line: seconds from the click that opens the world to the
first, 10th, 25th... chunk mesh, to the mesh workers being ready, and how long
opening itself took; and what the workers that wait in the menu hold.

The mesh workers are started as PygameEditor.run starts them, before the menu
is shown for --menu seconds (3 by default; after 30 the workers but two have
stopped again). --cold: they are started only when the world is opened, as
before the editor started them in the menu (and as in the tests, which never
call run)."""
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
MARKS = (1, 10, 25, 40, 81, 150, 289)


def main():
    from perf_probe import workers_memory
    world, out = Path(sys.argv[1]), Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    menu = float(sys.argv[sys.argv.index("--menu") + 1]) if "--menu" in sys.argv else 3.0
    import pygame
    from daiku.pygame_app import PygameEditor  # first: PyOpenGL options
    result = {}
    begin = time.perf_counter()
    app = PygameEditor()
    app._ask_save_changes = lambda: False
    result["init_s"] = round(time.perf_counter() - begin, 2)

    def frame():
        """One turn of PygameEditor.run (events are dropped)."""
        dt = min(app.clock.tick(app._frame_rate_cap()) / 1000.0, 0.05)
        pygame.event.get()
        app._move_camera(dt)
        app._draw()

    if "--cold" not in sys.argv and hasattr(app, "_start_mesh_pool"):
        app._start_mesh_pool()  # as run() does
        app._open_entity_jar()
    begin = time.perf_counter()
    slowest = 0.0
    while time.perf_counter() - begin < menu:
        before = time.perf_counter()
        frame()
        slowest = max(slowest, time.perf_counter() - before)
        pool = app.mesh_pool
        if "menu_ready_s" not in result and pool is not None and pool.ready.is_set():
            result["menu_ready_s"] = round(time.perf_counter() - begin, 2)
    pool = app.mesh_pool
    result["menu_slowest_frame_ms"] = round(slowest * 1000, 1)
    result["workers_before"] = pool.workers if pool is not None and pool.ready.is_set() else 0
    result["workers_memory_menu"] = workers_memory(pool)

    # The click that opens the world, as run() sees it: the editor is no longer
    # idle (idle, it draws a few frames a second), the world is opened and
    # the first frame drawn in the same turn.
    start = app.last_activity = time.perf_counter()
    app._load_world(world)
    app.screen = "editor"
    result["open_s"] = round(time.perf_counter() - start, 3)
    app._move_camera(0.0)
    app._draw()
    result["first_frame_s"] = round(time.perf_counter() - start, 3)
    result["view_distance"], result["detail_distance"] = app.view_distance, app.detail_distance
    marks = {}
    frames = 0
    while time.perf_counter() - start < 30:
        frame()
        frames += 1
        now = round(time.perf_counter() - start, 2)
        pool = app.mesh_pool
        if "pool_ready_s" not in result and pool is not None and pool.ready.is_set():
            result["pool_ready_s"] = now
        if "all_workers_s" not in result and pool is not None and pool.workers == pool.max_workers:
            result["all_workers_s"] = now
        for mark in MARKS:
            if mark not in marks and len(app.mesh_cache) >= mark:
                marks[mark] = now
        if len(marks) == len(MARKS):
            break
    result["meshes_s"] = marks
    result["frames"] = frames
    result["frame_ms"] = round((time.perf_counter() - start) / max(1, frames) * 1000, 1)
    print(json.dumps(result), flush=True)
    app._shutdown(); pygame.quit()


if __name__ == "__main__":
    main()
