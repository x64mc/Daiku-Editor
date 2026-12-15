"""What makes the first chunks of a world appear soon after it is opened: the
mesh workers are started while the menu is shown, with what they need to know
of the textures read from a file; a world being opened finds them there (the
ones that stopped meanwhile are started at once); what was read from the
game's jar is kept between runs (the older worlds' block table, a version's
block list); the entities are read after the first chunks.
Args: world (1.21.11), older world (1.7.10), out."""
import ctypes
import json
import os
import sys
import threading
import time
import types
from concurrent.futures import Future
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


def loaded_in_worker(_path, names, _generation):
    """Run in a mesh worker: which of these modules it has loaded."""
    return [name for name in names if name in sys.modules]


def main():
    import pygame
    from daiku.pygame_app import PygameEditor  # first: PyOpenGL options
    from OpenGL.GL import glFinish
    from daiku import versions
    from daiku.formats import legacy_ids
    from daiku.recent import settings_directory
    from daiku.render import mesh_worker
    from daiku.render.far_terrain import FarTerrain
    world, old_world = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    fails = []

    def check(name, ok, info=""):
        print(("PASS " if ok else "FAIL ") + name, info, flush=True)
        if not ok:
            fails.append(name)

    mesh_worker.default_worker_count = lambda: 4  # the same on every PC
    app = PygameEditor(); pygame.display.flip = glFinish
    app._ask_save_changes = lambda: False

    def frame():
        pygame.event.pump()
        app._draw()

    def wait_for(done, seconds):
        begin = time.perf_counter()
        while time.perf_counter() - begin < seconds:
            frame()
            if done():
                return True
            time.sleep(0.01)
        return False

    # ---- in the menu: the workers are started, as run() starts them
    check("no workers before the menu is shown", app.mesh_pool is None)
    app._start_mesh_pool()
    pool = app.mesh_pool
    check("started for no world yet, and on their way", pool.world_path == "" and pool.starting
          and not pool.ready.is_set(), (pool.world_path, pool.starting))
    check("what they need of the textures is in a file", pool._written.wait(20) and os.path.getsize(pool._args_file) > 100_000,
          os.path.getsize(pool._args_file))
    check("all four are there while the menu is shown", wait_for(lambda: pool.workers == 4, 30)
          and len(pool.process_ids()) == 4 and not pool.starting, (pool.workers, pool.process_ids()))
    mesh_worker.EXTRA_IDLE = 2.0  # not 30 s: the test waits for it
    check("nothing opened for a while: back to two", wait_for(lambda: pool._extra is None, 20)
          and pool.workers == 2, pool.workers)

    jar = getattr(app.minecraft_textures, "jar_path", None)
    if jar is None:
        check("the game's jar is installed (the rest needs it)", False)
        print("FAILS", fails, flush=True)
        return
    app._open_entity_jar()
    check("the jar is opened ahead for the mobs' textures",
          wait_for(lambda: app.__dict__.get("_entity_jar") is not None, 20) and app._entity_jar_path == jar)

    # ---- the far terrain waits for workers that are about to be there
    class Recorder:
        def __init__(self):
            self.jobs = 0

        def submit(self, *_args, **_kwargs):
            self.jobs += 1
            return Future()

    class StartingPool:
        workers = 2
        ready = threading.Event()
        starting = True

    # ---- a world is opened: the workers are there
    began = time.perf_counter()
    app.last_activity = began
    app._load_world(world); app.screen = "editor"
    opened = time.perf_counter() - began
    check("the same workers, sent to the world", app.mesh_pool is pool and pool.world_path == str(world), pool.world_path)
    check("the ones that had stopped are started again at once", pool._extra is not None)
    index = app.entity_index
    check("the entities wait for the first chunks", index is not None and index._delay == app.ENTITIES_AFTER > 0
          and not index._read, (getattr(index, "_delay", None), len(getattr(index, "_read", ()))))
    # (the list of the world's chunks, for the floor under those not drawn yet:
    # every region file's table is read for it)
    listed_on, list_chunks = [], app.world.chunk_positions

    def listing(*args, **kwargs):
        listed_on.append(threading.current_thread().name)
        return list_chunks(*args, **kwargs)
    app.world.chunk_positions = listing
    frame()
    first_frame_s = time.perf_counter() - began
    check("the first frame does not wait for the list of the world's chunks",
          listed_on in ([], ["chunk-markers"]) and app.generated_marker_key is None and bool(app.mesh_jobs),
          (listed_on, f"{first_frame_s:.2f} s"))
    first = wait_for(lambda: len(app.mesh_cache) >= 1, 30)
    first_s = time.perf_counter() - began
    check("the first chunk is drawn within two seconds of the click", first and first_s < 2.0,
          f"{first_s:.2f} s (opening itself {opened:.2f} s)")
    check("no chunk was built on the editor's own threads meanwhile",
          not any(thread.name.startswith("chunk-mesh") for thread in threading.enumerate()),
          [thread.name for thread in threading.enumerate()])
    check("all four workers take part", wait_for(lambda: pool.workers == 4, 30), pool.workers)
    check("more chunks follow", wait_for(lambda: len(app.mesh_cache) >= 81, 60), len(app.mesh_cache))
    check("the floor under the world's chunks is there by then, its list read once and off the editor's thread",
          listed_on == ["chunk-markers"] and bool(app.generated_marker_list)
          and app.generated_chunk_count == len(list_chunks(app.dimension)) > 0,
          (listed_on, app.generated_chunk_count))
    # an edit that adds or removes chunks: listed again at once, as before
    app.generated_marker_version += 1
    frame()
    check("after an edit the list is read again in the same frame",
          listed_on == ["chunk-markers", "MainThread"] and app.generated_marker_key[2] == app.generated_marker_version
          and bool(app.generated_marker_list), listed_on)
    del app.world.chunk_positions
    # a region file opened for the first time since it was written takes milliseconds (a virus
    # scanner looks at it): the world's lock is not held meanwhile, the editor needs it to draw
    import daiku.world.level as level
    reading, go_on, slow_list = threading.Event(), threading.Event(), []

    def slow_open(*args, **kwargs):
        reading.set()
        go_on.wait(10)
        return open(*args, **kwargs)
    level.open = slow_open
    lister = threading.Thread(target=lambda: slow_list.append(app.world.chunk_positions(app.dimension)))
    lister.start()
    free = reading.wait(10) and app.world._regions_lock.acquire(timeout=2)
    if free:
        app.world._regions_lock.release()
    go_on.set()
    lister.join(30)
    del level.open
    check("the world's lock is free while the region files are read", bool(free) and len(slow_list) == 1
          and sorted(map(tuple, slow_list[0].tolist())) == sorted(map(tuple, list_chunks(app.dimension).tolist())),
          (free, len(slow_list)))
    # the far terrain's list of region files: the same as asking for each file's size
    directory = app.world.region_directory(app.dimension)
    by_size = sorted((int(file.name.split(".")[1]), int(file.name.split(".")[2]))
                     for file in directory.glob("r.*.*.mca") if file.stat().st_size > 8192)
    (directory / "r.x.y.mca").write_bytes(b"0" * 9000)       # not a region's name
    (directory / "r.90.90.mca.bak").write_bytes(b"0" * 9000)  # nor this
    (directory / "r.91.91.mca").write_bytes(b"0" * 100)       # holds no chunk
    listed = sorted(FarTerrain()._region_files(app.world, app.dimension))
    for name in ("r.x.y.mca", "r.90.90.mca.bak", "r.91.91.mca"):
        (directory / name).unlink()
    check("far terrain: the region files are listed as before", listed == by_size and len(listed) > 0,
          (len(listed), len(by_size)))
    check("far terrain: a dimension without a folder holds nothing",
          FarTerrain()._region_files(types.SimpleNamespace(region_directory=lambda _d: directory / "none"), "x") == [])
    check("then the entities are read", wait_for(lambda: index.done and len(index._read) > 0, 60), len(index._read))

    far, recorder = FarTerrain(), Recorder()
    colors = types.SimpleNamespace(block_shapes=None)
    far.update(app.world, app.dimension, app.camera_pos[0], app.camera_pos[2], 40, 8, StartingPool(), recorder, set(), colors)
    check("workers on their way: no region is built on the editor's threads", recorder.jobs == 0 and not far.jobs,
          (recorder.jobs, len(far.jobs)))
    StartingPool.starting = False
    far.update(app.world, app.dimension, app.camera_pos[0], app.camera_pos[2], 40, 8, StartingPool(), recorder, set(), colors)
    check("no workers to come: the regions are built here", recorder.jobs >= 1 and len(far.jobs) == recorder.jobs,
          (recorder.jobs, len(far.jobs)))
    far.jobs.clear()

    # ---- a version's block list: read from the jar once, then from the notes
    notes = settings_directory() / "block_ids.json"
    jar_text = str(jar)
    versions._block_ids.cache_clear()
    notes.unlink(missing_ok=True)
    from_jar = versions._block_ids(jar_text)
    check("block list: read from the jar and noted", bool(from_jar) and notes.is_file(), len(from_jar or ()))
    real_zip = versions.zipfile.ZipFile
    opened_jars = []

    def counting_zip(*args, **kwargs):
        opened_jars.append(args[0])
        return real_zip(*args, **kwargs)
    versions.zipfile.ZipFile = counting_zip
    try:
        versions._block_ids.cache_clear()
        check("block list: the next run takes it from the notes", versions._block_ids(jar_text) == from_jar
              and not opened_jars, opened_jars)
        data = json.loads(notes.read_text(encoding="utf-8"))
        data["jars"][jar_text]["stamp"] = [1, 2]
        notes.write_text(json.dumps(data), encoding="utf-8")
        versions._block_ids.cache_clear()
        check("block list: notes of another jar file are not used", versions._block_ids(jar_text) == from_jar
              and len(opened_jars) == 1, opened_jars)
        notes.write_text("not json", encoding="utf-8")
        versions._block_ids.cache_clear()
        check("block list: unreadable notes are not used", versions._block_ids(jar_text) == from_jar
              and len(opened_jars) == 2, opened_jars)
    finally:
        versions.zipfile.ZipFile = real_zip

    # ---- the older worlds' block table: the same
    notes = settings_directory() / "legacy_blocks.json"
    legacy_ids._flattening_data.cache_clear()
    notes.unlink(missing_ok=True)
    table, names = legacy_ids.flattening_table(), legacy_ids.legacy_block_names()
    check("old blocks: the table is read from the jar and noted", len(table) > 1000 and len(names) > 100
          and notes.is_file(), (len(table), len(names)))
    real_scan = legacy_ids._scan_jar
    scans = []

    def counting_scan(*args, **kwargs):
        scans.append(args[0])
        return real_scan(*args, **kwargs)
    legacy_ids._scan_jar = counting_scan
    try:
        legacy_ids._flattening_data.cache_clear()
        check("old blocks: the next run takes the table from the notes",
              legacy_ids.flattening_table() == table and legacy_ids.legacy_block_names() == names and not scans,
              len(scans))
        legacy_ids._flattening_data.cache_clear()
        legacy_ids.prepare()
        check("old blocks: a waiting worker reads the noted table ahead",
              legacy_ids._flattening_data.cache_info().currsize == 1 and not scans, len(scans))
        data = json.loads(notes.read_text(encoding="utf-8"))
        data["key"][3] = [1, 2]
        notes.write_text(json.dumps(data), encoding="utf-8")
        legacy_ids._flattening_data.cache_clear()
        legacy_ids.prepare()
        check("old blocks: nothing is read ahead from the jar itself",
              legacy_ids._flattening_data.cache_info().currsize == 0 and not scans, len(scans))
        check("old blocks: notes of another jar file are not used", legacy_ids.flattening_table() == table
              and len(scans) == 1, len(scans))
        notes.write_text("{\"key\": 1", encoding="utf-8")
        legacy_ids._flattening_data.cache_clear()
        check("old blocks: unreadable notes are not used", legacy_ids.flattening_table() == table
              and len(scans) == 2, len(scans))
        check("old blocks: and are written again", json.loads(notes.read_text(encoding="utf-8"))["key"][2] == str(jar))
    finally:
        legacy_ids._scan_jar = real_scan
    check("old blocks: the jar is the one the textures come from", legacy_ids._find_jar() == jar, legacy_ids._find_jar())

    # ---- an older world next: the same workers, its first chunks as soon
    began = time.perf_counter()
    app.last_activity = began
    app._load_world(old_world); app.screen = "editor"
    check("the older world is opened", app.world is not None and app.world.path == old_world and app.world.legacy)
    first = wait_for(lambda: len(app.mesh_cache) >= 1, 30)
    first_s = time.perf_counter() - began
    check("older world: the first chunk within two seconds of the click", app.mesh_pool is pool and first
          and first_s < 2.0, f"{first_s:.2f} s")
    check("older world: more chunks follow", wait_for(lambda: len(app.mesh_cache) >= 40, 60), len(app.mesh_cache))
    asked = [pool._submit(loaded_in_worker, ("pygame", "OpenGL", "daiku.formats.legacy_ids")) for _ in range(8)]
    loaded = [future.result(timeout=60) for future in asked]
    check("older world: the workers have the block table, and neither pygame nor OpenGL for it",
          all(found == ["daiku.formats.legacy_ids"] for found in loaded), loaded)

    # ---- closed while the workers are starting: they find their file gone, and end without complaint
    # (what a worker prints goes to this test's error output, where the runner looks for errors)
    quick = mesh_worker.MeshWorkerPool("", app._texture_args(), lod_args=app._lod_args())
    quick._written.wait(20)
    began = time.perf_counter()
    while len(quick.process_ids()) < 2 and time.perf_counter() - began < 10:
        time.sleep(0.005)
    quick_ids = quick.process_ids()
    quick.shutdown()
    began = time.perf_counter()
    while any(alive(pid) for pid in quick_ids) and time.perf_counter() - began < 20:
        time.sleep(0.1)
    check("closed while its workers start: they end", len(quick_ids) >= 2 and not any(alive(pid) for pid in quick_ids)
          and not quick.ready.is_set(), quick_ids)

    # ---- files left by an editor that was stopped: removed by the next one
    import subprocess
    import tempfile
    ended = subprocess.Popen([sys.executable, "-c", "pass"])
    ended.wait()
    folder = Path(tempfile.gettempdir())
    left = folder / f"{mesh_worker.FILE_PREFIX}{ended.pid}-test.bin"
    running = folder / f"{mesh_worker.FILE_PREFIX}{os.getppid()}-test.bin"
    for path in (left, running):
        path.write_bytes(b"left over")
    mesh_worker._forget_old_files()
    check("the file of an editor that no longer runs is removed", not left.exists())
    check("the file of one that runs is kept, and this editor's own", running.exists() and os.path.exists(pool._args_file))
    running.unlink(missing_ok=True)

    process_ids = pool.process_ids()
    args_file = pool._args_file
    app._shutdown(); pygame.quit()
    begin = time.perf_counter()
    while any(alive(pid) for pid in process_ids) and time.perf_counter() - begin < 15:
        time.sleep(0.2)
    check("closing the editor ends every worker", not any(alive(pid) for pid in process_ids))
    check("and removes the workers' file", not os.path.exists(args_file), args_file)
    print("FAILS", fails, flush=True)


if __name__ == "__main__":
    main()
