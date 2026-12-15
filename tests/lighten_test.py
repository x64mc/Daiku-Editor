"""What keeps the editor light: only the display and the fonts are started;
the players' figures are built once, not for every frame; the extra mesh
workers run only while there is much to read; surface tiles are built a block
of chunks at a time. Args: world, out."""
import ctypes
import dataclasses
import math
import sys
import time
from pathlib import Path


def alive(pid):
    kernel = ctypes.windll.kernel32
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    code = ctypes.c_ulong()
    kernel.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code))
    kernel.CloseHandle(ctypes.c_void_p(handle))
    return code.value == 259  # STILL_ACTIVE


def main():
    import numpy as np
    import pygame
    from daiku.pygame_app import PygameEditor  # first: PyOpenGL options
    from OpenGL.GL import glFinish
    from daiku.render import mesh_worker
    from daiku.render.chunk_mesh import DETAIL_SURFACE
    from daiku.world.chunk import BlockState
    world = Path(sys.argv[1])
    fails = []

    def check(name, ok, info=""):
        print(("PASS " if ok else "FAIL ") + name, info, flush=True)
        if not ok:
            fails.append(name)

    mesh_worker.default_worker_count = lambda: 4  # the same on every PC
    mesh_worker.EXTRA_IDLE = 2.0                  # not 30 s: the test waits for it
    app = PygameEditor(); pygame.display.flip = glFinish
    app._ask_save_changes = lambda: False

    # ---- start-up: the display and the fonts only
    check("sound is not started", pygame.mixer.get_init() is None, pygame.mixer.get_init())
    check("game controllers are not started", not pygame.joystick.get_init())
    before = pygame.time.get_ticks()
    time.sleep(0.06)
    check("the clock runs", pygame.time.get_ticks() - before >= 50, (before, pygame.time.get_ticks()))

    app._load_world(world); app.screen = "editor"
    pool = app.mesh_pool
    most = [0]

    in_blocks = [False]

    def frame():
        pygame.event.pump()
        app._draw()
        most[0] = max(most[0], pool.workers)
        in_blocks[0] = in_blocks[0] or any(hasattr(future, "job") for future in app.mesh_jobs.values())

    def wait_loaded(seconds=120):
        """Frames until nothing has been waiting to be read for a second."""
        begin = time.perf_counter()
        quiet = None
        while time.perf_counter() - begin < seconds:
            frame()
            if app.mesh_jobs or app.mesh_priority_queue or app.far_terrain.jobs:
                quiet = None
            elif quiet is None:
                quiet = time.perf_counter()
            elif time.perf_counter() - quiet > 1.0:
                return True
        return False

    def wait_for(done, seconds):
        begin = time.perf_counter()
        while time.perf_counter() - begin < seconds:
            frame()
            if done():
                return True
            time.sleep(0.02)
        return False

    # ---- mesh workers: two that stay, the others only while there is much to read
    check("two workers to begin with", pool.base_workers == 2 and pool.max_workers == 4 and pool.workers == 2,
          (pool.base_workers, pool.max_workers, pool.workers))
    check("the world is read", wait_loaded() and len(app.mesh_cache) > 100, len(app.mesh_cache))
    loaded = set(app.mesh_cache)
    check("much to read: all four workers were used", most[0] == 4, most[0])
    extra_ids = [pid for pid in pool.process_ids() if pid not in set(getattr(pool._executor, "_processes", ()))]
    check("four processes run", len(pool.process_ids()) == 4 and len(extra_ids) == 2, pool.process_ids())

    stopped = wait_for(lambda: pool._extra is None, 20)
    check("nothing to read for a while: back to two workers", stopped and pool.workers == 2, pool.workers)
    gone = wait_for(lambda: not any(alive(pid) for pid in extra_ids), 15)
    check("the other two processes have ended", gone and len(pool.process_ids()) == 2,
          ([alive(pid) for pid in extra_ids], pool.process_ids()))
    check("what was read is still drawn", set(app.mesh_cache) == loaded)

    # A little to read (one edit, a save): the two are enough.
    most[0] = 0
    place = app.world.players.place(app.player_list[0][0]) if app.player_list else None
    x, y, z = (int(v // 1) for v in (place.pos if place else app.camera_pos))
    app.selection_world = ((x + 3, y, z), (x + 3, y, z))
    app._box_edit(lambda _b: BlockState("minecraft:stone"), "Fill", inside=None)
    app._save_world()
    check("an edit and a save: read again with two workers", wait_loaded() and most[0] == 2
          and set(app.mesh_cache) >= loaded, (most[0], len(app.mesh_cache), len(loaded)))

    # Much to read again: everything is thrown away and read anew.
    for key in tuple(app.mesh_cache):
        app._evict_mesh(key)
    app.empty_meshes.clear()
    app.mesh_candidate_cache_key = None
    most[0] = 0
    check("read again from nothing", wait_loaded() and set(app.mesh_cache) == loaded,
          (len(app.mesh_cache), len(loaded)))
    check("the other workers came back for it", most[0] == 4, most[0])
    check("and stop again", wait_for(lambda: pool._extra is None, 20) and pool.workers == 2)

    # ---- surface tiles: the chunks of a block are one job of one worker
    # (each tile needs the edges of the chunks around it: read once for the block)
    if DETAIL_SURFACE in app.mesh_detail_cache.values():
        check("the editor asked for its tiles a block at a time", in_blocks[0])
    centre = (math.floor(app.camera_pos[0] / 16), math.floor(app.camera_pos[2] / 16))

    def block_at(chunk_x, chunk_z):
        return [(chunk_x + dx, chunk_z + dz) for dz in range(2) for dx in range(2)]

    shares = pool.submit_tiles(app.dimension, block_at(*centre), DETAIL_SURFACE)
    alone = [pool.submit(app.dimension, chunk_x, chunk_z, DETAIL_SURFACE) for chunk_x, chunk_z in block_at(*centre)]
    together = [share.result(timeout=120) for share in shares]
    single = [future.result(timeout=120) for future in alone]
    check("a block of four: a result for each chunk, all from one job",
          len(shares) == 4 and all(share.job is shares[0].job for share in shares)
          and sum(built is not None for built in together) == 4, [built is not None for built in together])
    check("the same tiles as built one by one",
          all(a is not None and b is not None and np.array_equal(a[0], b[0]) and list(a[1]) == list(b[1])
              for a, b in zip(together, single)))
    check("a share that has its result cannot be cancelled", not shares[0].cancel() and shares[0].done())
    # More jobs than the two workers take at once: the last ones wait, and can be cancelled.
    many = [pool.submit_tiles(app.dimension, block_at(centre[0] + 2 * n, centre[1] + 2), DETAIL_SURFACE)
            for n in range(-8, 8)]
    last, half = many[-1], many[-2]
    check("a job no worker has taken: every share can be cancelled, and the job goes with the last",
          all(share.cancel() for share in last) and last[0].job.cancelled(),
          ([share.cancelled() for share in last], last[0].job.cancelled()))
    dropped = half[0].cancel()
    for block in many[:-1]:
        for share in block:
            if not share.cancelled():
                share.result(timeout=120)
    check("one share cancelled: its mates get their results all the same",
          dropped and half[0].cancelled() and not half[0].job.cancelled()
          and all(share.done() and not share.cancelled() for share in half[1:]),
          (dropped, [share.done() for share in half]))
    check("the other jobs were built", all(share.done() and not share.cancelled()
                                           for block in many[:-2] for share in block))
    wait_for(lambda: pool._extra is None, 20)

    # ---- players' figures: built when a player moves or turns, kept otherwise
    if not app.player_list:
        check("the test world has a player", False)
    else:
        name, place = next(((n, p) for n, p in app.player_list if p.dimension == app.dimension), app.player_list[0])
        frame()
        first = app.__dict__.get("_player_quads")
        frame()
        check("the figure is built once and kept", first is not None and app._player_quads is first)
        middle = first[1][0][1][:, 0].mean()
        app._change_place(name, dataclasses.replace(place, pos=(place.pos[0] + 2.0, place.pos[1], place.pos[2])))
        frame()
        second = app._player_quads
        shift = second[1][0][1][:, 0].mean() - middle
        check("a moved player: built again, two blocks further", second is not first and abs(shift - 2.0) < 0.01, shift)
        moved = dict(app.player_list)[name]
        app._change_place(name, dataclasses.replace(moved, yaw=moved.yaw + 90.0))
        frame()
        check("a turned player: built again", app._player_quads is not second)
        third = app._player_quads
        frame()
        check("then kept again", app._player_quads is third)

    process_ids = pool.process_ids()
    app._shutdown(); pygame.quit()
    begin = time.perf_counter()
    while any(alive(pid) for pid in process_ids) and time.perf_counter() - begin < 15:
        time.sleep(0.2)
    check("closing the editor ends every worker", not any(alive(pid) for pid in process_ids))
    print("FAILS", fails, flush=True)


if __name__ == "__main__":
    main()
