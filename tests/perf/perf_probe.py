"""Measures start-up time, memory and frame cost of Daiku Editor (run it with
run_perf.ps1). Args: world, out [--trace] [--move] [--turn] [--no-idle].
--trace: where the Python objects after start-up are (slower); --move: also
600 frames of flying; --turn: look all the way round before measuring, so
everything within the distances is loaded; --no-idle: do not wait for the
extra workers to stop."""
import cProfile
import ctypes
import io
import json
import os
import pstats
import sys
import time
from ctypes import wintypes
from pathlib import Path

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")  # as the packaged exe's launcher does


class Counters(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
                ("PrivateUsage", ctypes.c_size_t)]


def memory(pid=None):
    """(working set MB, private MB) of a process."""
    kernel, psapi = ctypes.windll.kernel32, ctypes.windll.psapi
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    handle = kernel.GetCurrentProcess() if pid is None else kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return (0.0, 0.0)
    counters = Counters()
    counters.cb = ctypes.sizeof(Counters)
    psapi.GetProcessMemoryInfo(wintypes.HANDLE(handle), ctypes.byref(counters), counters.cb)
    if pid is not None:
        kernel.CloseHandle(wintypes.HANDLE(handle))
    return (round(counters.WorkingSetSize / 2**20, 1), round(counters.PrivateUsage / 2**20, 1))


def workers_memory(pool):
    each = [memory(pid) for pid in (pool.process_ids() if pool is not None else [])]
    return {"count": len(each), "ws_total": round(sum(m[0] for m in each), 1),
            "private_total": round(sum(m[1] for m in each), 1), "first": each[:2]}


def top(profile, count=28):
    out = io.StringIO()
    pstats.Stats(profile, stream=out).strip_dirs().sort_stats("cumulative").print_stats(count)
    return out.getvalue()


def main():
    world, out = Path(sys.argv[1]), Path(sys.argv[2])
    trace = "--trace" in sys.argv
    out.mkdir(parents=True, exist_ok=True)
    result = {}
    start = time.perf_counter()
    import pygame
    from daiku.pygame_app import PygameEditor  # first: PyOpenGL options
    from OpenGL.GL import glFinish
    result["import_s"] = round(time.perf_counter() - start, 2)
    result["mem_after_import"] = memory()
    if os.environ.get("PROBE_WORKERS"):
        import daiku.render.mesh_worker as mesh_worker
        mesh_worker.default_worker_count = lambda: int(os.environ["PROBE_WORKERS"])

    if trace:
        import tracemalloc
        tracemalloc.start()
    profile = cProfile.Profile()
    start = time.perf_counter()
    if not trace:
        profile.enable()
    app = PygameEditor()
    profile.disable()
    result["init_s"] = round(time.perf_counter() - start, 2)
    if trace:
        import tracemalloc
        snapshot = tracemalloc.take_snapshot()
        lines = [f"{stat.size / 2**20:8.1f} MB  {stat.count:8d}  {stat.traceback[0].filename[-60:]}"
                 for stat in snapshot.statistics("filename")[:22]]
        total = sum(stat.size for stat in snapshot.statistics("filename")) / 2**20
        (out / "trace_init.txt").write_text(f"python objects after init: {total:.1f} MB\n" + "\n".join(lines),
                                            encoding="utf-8")
        tracemalloc.stop()
    else:
        (out / "profile_init.txt").write_text(top(profile), encoding="utf-8")
    pygame.display.flip = glFinish
    app._ask_save_changes = lambda: False

    def frames(count):
        begin = time.perf_counter()
        for _ in range(count):
            pygame.event.pump()
            app._draw()
        return round((time.perf_counter() - begin) / count * 1000, 2)

    frames(20)
    result["menu_frame_ms"] = frames(100)
    result["mem_menu"] = memory()
    if hasattr(app, "_start_mesh_pool") and "--cold" not in sys.argv:
        # As PygameEditor.run does when the editor starts: the mesh workers
        # are there before a world is opened (here: three seconds later).
        app._start_mesh_pool()
        app._open_entity_jar()
        begin = time.perf_counter()
        while time.perf_counter() - begin < 3.0:
            pygame.event.pump()
            app._draw()
            time.sleep(0.01)
        result["workers_menu"] = workers_memory(app.mesh_pool)

    start = time.perf_counter()
    app._load_world(world)
    app.screen = "editor"
    result["load_world_s"] = round(time.perf_counter() - start, 2)
    result["view_distance"], result["detail_distance"] = app.view_distance, app.detail_distance

    start = time.perf_counter()
    first40 = quiet = None
    while time.perf_counter() - start < 240:
        pygame.event.pump()
        app._draw()
        if "workers_at_ready" not in result and app.mesh_pool is not None and app.mesh_pool.ready.is_set():
            result["pool_ready_s"] = round(time.perf_counter() - start, 2)
            result["workers_at_ready"] = workers_memory(app.mesh_pool)
        if "extra_ready_s" not in result and app.mesh_pool is not None and app.mesh_pool.extra_workers:
            result["extra_ready_s"] = round(time.perf_counter() - start, 2)
        if first40 is None and len(app.mesh_cache) >= 40:
            first40 = round(time.perf_counter() - start, 2)
        if app.mesh_jobs or app.mesh_priority_queue or app.far_terrain.jobs:
            quiet = None
        elif quiet is None:
            quiet = time.perf_counter()
        elif time.perf_counter() - quiet > 2.0:
            break
    result["first_40_meshes_s"] = first40
    result["all_meshes_s"] = round(time.perf_counter() - start - 2.0, 2)
    if "--turn" in sys.argv:
        # Look all the way round, nearly level, so that everything within the
        # distances is loaded (only what the camera sees is read; a world opens
        # looking down at the player), then back to the first view.
        result["meshes_first_view"] = len(app.mesh_cache)
        first_yaw, first_pitch = app.yaw, app.pitch
        app.pitch = -10.0
        begin = time.perf_counter()
        for step in range(1, 9):
            app.yaw = (first_yaw + 45.0 * step) % 360.0
            quiet = None
            while time.perf_counter() - begin < 600:
                pygame.event.pump()
                app._draw()
                if app.mesh_jobs or app.mesh_priority_queue or app.far_terrain.jobs:
                    quiet = None
                elif quiet is None:
                    quiet = time.perf_counter()
                elif time.perf_counter() - quiet > 1.2:  # (a new look takes effect after 0.5 s)
                    break
        result["turn_s"] = round(time.perf_counter() - begin - 8 * 1.2, 1)
        frames(20)
        result["level_frame_ms"] = frames(150)  # looking out over all of it
        app.pitch = first_pitch
    result["meshes"] = len(app.mesh_cache)
    kinds = {0: "full", 1: "surface", 2: "outside"}
    result["meshes_by_kind"] = {name: sum(1 for value in app.mesh_detail_cache.values() if int(value) == kind)
                                for kind, name in kinds.items()}
    result["outside_from"] = getattr(app, "outside_from", None)
    result["detail_meshes"] = sum(1 for value in app.mesh_detail_cache.values() if value)
    result["mesh_vertices_M"] = round(sum(entry[1] for entry in app.mesh_cache.values()) / 1e6, 2)
    result["mesh_bytes_MB"] = round(app.mesh_bytes / 2**20, 1)
    result["chunk_cache"] = len(getattr(app.world, "_chunk_cache", ()))
    result["far_regions"] = sum(1 for entry in app.far_terrain.regions.values() if entry["buffer"])
    result["far_MB"] = round(app.far_terrain.bytes / 2**20, 1)
    result["mem_world"] = memory()
    result["workers_after_load"] = workers_memory(app.mesh_pool)

    frames(20)
    result["editor_frame_ms"] = frames(150)
    if not trace:
        profile = cProfile.Profile()
        profile.enable()
        frames(150)
        profile.disable()
        (out / "profile_frames.txt").write_text(top(profile, 40), encoding="utf-8")

    if "--move" in sys.argv:
        # Flying around: does the cache of text images grow, and with what?
        known = set(app.textures)
        begin = time.perf_counter()
        for _ in range(600):
            pygame.event.pump()
            app.camera_pos[0] += 0.37
            app.camera_pos[2] += 0.21
            app._draw()
        result["moving_frame_ms"] = round((time.perf_counter() - begin) / 600 * 1000, 2)
        new = [key for key in app.textures if key not in known]
        result["text_images_before_new"] = [len(known), len(new)]
        result["text_images_new_sample"] = [key[0][:40] for key in new[:6] + new[-3:]]
        result["mem_after_moving"] = memory()

    # Left alone: the extra workers stop after a while. What is left then?
    result["workers_most"] = [app.mesh_pool.base_workers, app.mesh_pool.max_workers]
    if "--no-idle" not in sys.argv:
        begin = time.perf_counter()
        while app.mesh_pool._extra is not None and time.perf_counter() - begin < 90:
            pygame.event.pump()
            app._draw()
            time.sleep(0.05)
        time.sleep(1.5)  # the stopped processes end
        result["idle_wait_s"] = round(time.perf_counter() - begin, 1)
        result["workers_idle"] = workers_memory(app.mesh_pool)
        result["mem_idle"] = memory()

    (out / "result.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    print(json.dumps(result), flush=True)
    app._shutdown()
    pygame.quit()


if __name__ == "__main__":
    main()
