"""Build chunk meshes in worker processes, so parsing and meshing use every core.

Python threads share one interpreter lock, so the editor's two mesh threads
never ran in parallel and competed with the UI thread. Worker processes each
open their own read-only view of the world from disk.

Disk is only the truth for regions without unsaved edits: the editor sends
chunks from edited regions to its thread pool instead, and bumps the
generation after a save so workers drop the region data they read earlier.
This module must not import pygame or OpenGL; workers are spawned fresh.
"""

from __future__ import annotations

import os
import pickle
import tempfile
import threading
import time
from concurrent.futures import BrokenExecutor, Future, ProcessPoolExecutor, wait
from pathlib import Path

_state: dict = {}


def _init_worker(world_path: str, args_file: str) -> None:
    """`args_file` holds (texture_args, lod_args) as the editor wrote them (see
    MeshWorkerPool): each worker reads them itself."""
    try:
        with open(args_file, "rb") as source:
            texture_args, lod_args = pickle.load(source)
    except (OSError, EOFError, pickle.UnpicklingError):
        # The editor was closed while this worker was starting (it removes
        # the file), or the file cannot be read. Nothing to work with: said
        # by the first job (_warm_up), not here, where it would only be
        # printed as an error of a process nobody waits for any more.
        _state.update(path=world_path, failed=True)
        return
    _state.update(path=world_path, texture_args=texture_args, lod_args=lod_args,
                  lod_colors=None, world=None, generation=None)


def _worker_world(path: str, generation: int):
    """The world a job is for: the pool outlives a world (opening the next one
    starts no new processes), so each job names its world."""
    from daiku.world.level import JavaWorld
    if _state["world"] is None or _state["generation"] != generation or _state["path"] != path:
        _state["world"] = None  # let the last world's cached regions go first
        _state["world"] = JavaWorld(Path(path), lock=False)
        _state["world"]._chunk_cache_limit = 64  # per process; neighbours mostly hit the edge cache
        # A worker gets a chunk here and a block of tiles there: the edges it
        # reads are asked for again soon (see _build_tiles) or not at all.
        _state["world"]._render_boundary_cache_limit = 512
        _state["generation"] = generation
        _state["path"] = path
    return _state["world"]


def _warm_up(path: str, generation: int, until: float) -> None:
    """Load modules and open the world (with what reading its chunks needs:
    the first chunk of a worker is then as quick as the next), then stay busy
    until every worker has been spawned (an idle worker would take the next
    job instead of a new one)."""
    if _state.get("failed"):
        raise RuntimeError("the mesh workers' file could not be read")
    import daiku.render.chunk_mesh  # noqa: F401
    import daiku.render.region_lod  # noqa: F401
    try:
        if path:
            _worker_world(path, generation).codec  # (an older world's block table)
        else:  # the editor shows its menu: the world may be an older one
            import daiku.world.legacy_chunks  # noqa: F401
            from daiku.formats import legacy_ids
            legacy_ids.prepare()
    except Exception:
        pass  # the job that needs the world, or the table, says what is wrong with it
    delay = until - time.time()
    if delay > 0:
        time.sleep(delay)


def _build(path: str, dimension: str, chunk_x: int, chunk_z: int, detail: int, generation: int):
    from daiku.render.chunk_mesh import chunk_vertices, load_chunk_geometry
    world = _worker_world(path, generation)
    geometry = load_chunk_geometry(world, dimension, chunk_x, chunk_z,
                                   *_state["texture_args"], detail)
    return chunk_vertices(geometry)


def _build_tiles(path: str, dimension: str, chunks: tuple, detail: int, generation: int) -> list:
    """The meshes of several chunks next to each other in one job (see
    MeshWorkerPool.submit_tiles): for each, (True, what _build gives) or
    (False, what went wrong)."""
    results = []
    for chunk_x, chunk_z in chunks:
        try:
            results.append((True, _build(path, dimension, chunk_x, chunk_z, detail, generation)))
        except Exception as error:
            results.append((False, f"{type(error).__name__}: {error}"))
    return results


class _TileFuture(Future):
    """One chunk's share of a _build_tiles job. As a job of its own, it can be
    cancelled only until a worker has taken the job."""

    def __init__(self, job, mates: list):
        super().__init__()
        self.job = job      # the Future of the whole job
        self._mates = mates  # the shares of that job, this one among them

    def cancel(self) -> bool:
        if self.job.running() or not super().cancel():
            return False
        if all(mate.cancelled() for mate in self._mates):
            self.job.cancel()  # nobody waits for it any more
        return True


def _share_out(job, shares: list) -> None:
    """A _build_tiles job is over: every chunk's share gets its result."""
    try:
        results = job.result()
    except BaseException as error:  # cancelled with the pool, or a worker died
        results = [(False, error)] * len(shares)
    for share, (built, value) in zip(shares, results):
        if not share.set_running_or_notify_cancel():
            continue  # this chunk was cancelled meanwhile
        if built:
            share.set_result(value)
        else:
            share.set_exception(value if isinstance(value, BaseException) else RuntimeError(value))


def _build_region(path: str, dimension: str, region_x: int, region_z: int, cell: int, generation: int):
    from daiku.render.region_lod import LodColors, build_region_lod, drop_region
    world = _worker_world(path, generation)
    if _state["lod_colors"] is None:
        _state["lod_colors"] = LodColors(*_state["lod_args"])
    try:
        return build_region_lod(world, dimension, region_x, region_z, cell, _state["lod_colors"],
                                _state["lod_colors"].block_shapes)
    finally:
        drop_region(world, dimension, region_x, region_z)


FILE_PREFIX = "daiku-mesh-"  # then the editor's process id, "-" and a random part


def _process_runs(process_id: int) -> bool:
    """Whether a process with this id runs (True when that cannot be told)."""
    try:
        import ctypes
        kernel = ctypes.windll.kernel32
        kernel.OpenProcess.restype = ctypes.c_void_p
        handle = kernel.OpenProcess(0x1000, False, process_id)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        kernel.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code))
        kernel.CloseHandle(ctypes.c_void_p(handle))
        return code.value == 259  # STILL_ACTIVE
    except Exception:
        return True


def _forget_old_files() -> None:
    """Remove what a run that ended badly (or was closed while a worker still
    read its file) left of MeshWorkerPool's files: those of an editor that no
    longer runs, and any that are a day old."""
    try:
        for path in Path(tempfile.gettempdir()).glob(FILE_PREFIX + "*.bin"):
            owner = path.name[len(FILE_PREFIX):].partition("-")[0]
            if owner == str(os.getpid()):
                continue
            try:
                if (owner.isdigit() and not _process_runs(int(owner))) or time.time() - path.stat().st_mtime > 86400:
                    path.unlink()
            except OSError:
                pass  # (in use after all, or gone already)
    except OSError:
        pass


def default_worker_count() -> int:
    # Leave cores for the UI thread and the GL driver.
    return max(2, min(8, (os.cpu_count() or 4) - 2))


BASE_WORKERS = 2    # always running while a world is open
EXTRA_AFTER = 0.5   # seconds of work without a pause before the other workers are started
EXTRA_IDLE = 30.0   # seconds without work before they are stopped again
WORK_PAUSE = 0.25   # a gap shorter than this between jobs is no pause
START_PATIENCE = 10.0  # seconds the editor waits for the workers before it does their work itself


class MeshWorkerPool:
    """The editor's mesh workers; submit() returns a Future of vertices or None.
    One pool serves world after world (retarget()): the processes are started
    once per run (and again only when the textures change).

    Two workers are always there. Each process holds 90-100 MB once it has
    read some chunks, used or not, so the others (up to `max_workers` in all)
    run only while there is much to read: they start with a world being
    opened, and when work has been coming in for EXTRA_AFTER seconds (flying,
    a longer view distance), and stop after EXTRA_IDLE seconds with nothing to
    do. The editor calls tick() every frame for that.

    What every worker needs to know of the textures (3 MB) is written to a
    file once and read by each worker itself. Handed to the processes as they
    are started, it took a quarter of a second for each, one after the other,
    and held up the editor's own thread meanwhile: the first chunks of a world
    waited for that."""

    def __init__(self, world_path: Path, texture_args: tuple, workers: int | None = None,
                 lod_args: tuple = ()):
        self.max_workers = workers or default_worker_count()
        self.base_workers = min(BASE_WORKERS, self.max_workers)
        self.world_path = str(world_path)
        self.generation = 0
        try:
            handle, self._args_file = tempfile.mkstemp(prefix=f"{FILE_PREFIX}{os.getpid()}-", suffix=".bin")
        except OSError:
            handle, self._args_file = None, ""  # no workers then (see _begin)
        self._init_args = (str(world_path), self._args_file)
        self._futures = set()        # jobs of the two workers that stay
        self._extra_futures = set()  # jobs of the others
        self._closed = False
        self._failed = False         # the workers could not be started
        self._busy_since = None      # when the work now going on began
        self._last_work = time.monotonic()  # the last job handed in or finished
        self._created = time.monotonic()
        # numpy's bundled OpenBLAS commits a buffer per CPU thread at import
        # (~490 MB on a 16-thread CPU) that meshing never uses. Spawned
        # workers inherit this environment, so set it before they start.
        os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
        self._executor = self._new_executor(self.base_workers)
        self._extra = None
        self._extra_ready = threading.Event()
        self._extra_lock = threading.Lock()
        self._written = threading.Event()  # the file is there: processes may be started
        # The executor spawns inside submit(): all of that is done on a
        # background thread; the editor meshes on its own threads until
        # `ready` is set.
        self.ready = threading.Event()
        threading.Thread(target=self._begin, args=(handle, (texture_args, lod_args)),
                         name="mesh-pool-start", daemon=True).start()

    def _begin(self, handle, args: tuple) -> None:
        try:
            for attempt in range(3):
                try:
                    data = pickle.dumps(args, protocol=pickle.HIGHEST_PROTOCOL)
                    break
                except RuntimeError:  # a table changed just then (the editor's thread fills some as it goes)
                    if attempt == 2:
                        raise
            with os.fdopen(handle, "wb") as target:
                target.write(data)
        except Exception:
            self._failed = True  # no workers: the editor goes on meshing on its own threads
            return
        self._written.set()
        warm = self._spawn(self._executor, self.base_workers)
        self._start_extra()  # a world is being opened, or will be: much to read
        if not self._when_spawned(warm, self.ready):
            self._failed = True
        _forget_old_files()

    def _new_executor(self, count: int) -> ProcessPoolExecutor:
        return ProcessPoolExecutor(max_workers=count, initializer=_init_worker, initargs=self._init_args)

    def _spawn(self, executor: ProcessPoolExecutor, count: int) -> list:
        """Start `count` processes (one for each job handed in while no worker
        is free): the jobs that keep them busy until all are there."""
        try:
            until = time.time() + 0.25 + 0.01 * count  # (a process takes longer than that to start)
            return [executor.submit(_warm_up, self.world_path, self.generation, until) for _ in range(count)]
        except RuntimeError:
            return []  # shut down while starting

    def _when_spawned(self, warm: list, ready: threading.Event) -> bool:
        """Set `ready` once every one of these workers has started; False if
        one could not (they are left alone then: no job is given to them)."""
        if not warm:
            return False
        wait(warm)
        if any(job.cancelled() or job.exception() is not None for job in warm):
            return False
        ready.set()
        return True

    def _spawn_all(self, executor: ProcessPoolExecutor, count: int, ready: threading.Event) -> None:
        self._when_spawned(self._spawn(executor, count), ready)

    @property
    def starting(self) -> bool:
        """The workers are not there yet but will be in a moment: work that is
        theirs is better left to wait than done on the editor's own threads."""
        return (not self.ready.is_set() and not self._closed and not self._failed
                and time.monotonic() - self._created < START_PATIENCE)

    @property
    def workers(self) -> int:
        """How many workers take jobs now."""
        return self.base_workers + self.extra_workers

    @property
    def extra_workers(self) -> int:
        if self._extra is not None and self._extra_ready.is_set():
            return self.max_workers - self.base_workers
        return 0

    def process_ids(self) -> list:
        """The worker processes running now (for measuring memory)."""
        found = []
        for executor in (self._executor, self._extra):
            found += list(getattr(executor, "_processes", None) or ())
        return found

    def _submit(self, function, *args):
        now = time.monotonic()
        pending = len(self._futures) + len(self._extra_futures)
        if self._busy_since is None or (not pending and now - self._last_work > WORK_PAUSE):
            self._busy_since = now  # work begins (again) after a pause
        elif now - self._busy_since > EXTRA_AFTER:
            self._start_extra()
        self._last_work = now
        executor, futures = self._executor, self._futures
        extra = self.extra_workers
        if extra and len(self._extra_futures) * self.base_workers < len(self._futures) * extra:
            executor, futures = self._extra, self._extra_futures  # the less loaded side, per worker
        try:
            future = executor.submit(function, self.world_path, *args, self.generation)
        except BrokenExecutor:
            if executor is not self._extra:
                raise
            # One of the extra processes died: go on with the two that stay.
            self._extra = None
            executor.shutdown(wait=False, cancel_futures=True)
            executor, futures = self._executor, self._futures
            future = executor.submit(function, self.world_path, *args, self.generation)
        futures.add(future)
        future.add_done_callback(lambda done, futures=futures: self._job_done(done, futures))
        return future

    def _job_done(self, future, futures) -> None:
        futures.discard(future)
        self._last_work = time.monotonic()

    def submit(self, dimension: str, chunk_x: int, chunk_z: int, detail: int):
        """Future of a chunk's mesh; `detail` is one of chunk_mesh's DETAIL_ levels."""
        return self._submit(_build, dimension, chunk_x, chunk_z, int(detail))

    def submit_tiles(self, dimension: str, chunks, detail: int) -> list:
        """A Future of the mesh of each of `chunks` [(chunk x, chunk z)], built
        by one worker as one job (each has `job`, that job's Future).

        A surface tile needs the edges of the four chunks around it, and reading
        a chunk is most of the work of a tile. Chunks handed in one by one go to
        whichever worker is free, so each tile would read four chunks more than
        its own; the tiles of a block of chunks read each other's and only the
        ring around the block besides."""
        chunks = tuple((int(chunk_x), int(chunk_z)) for chunk_x, chunk_z in chunks)
        job = self._submit(_build_tiles, dimension, chunks, int(detail))
        shares = []
        shares.extend(_TileFuture(job, shares) for _ in chunks)
        job.add_done_callback(lambda done: _share_out(done, shares))
        return shares

    def submit_region(self, dimension: str, region_x: int, region_z: int, cell: int):
        """Future of a region's far terrain (see region_lod.build_region_lod)."""
        return self._submit(_build_region, dimension, region_x, region_z, cell)

    def _start_extra(self) -> None:
        count = self.max_workers - self.base_workers
        with self._extra_lock:  # (asked for by the editor and by the thread that starts the pool)
            if self._extra is not None or count <= 0 or self._closed or not self._written.is_set():
                return
            self._extra = self._new_executor(count)
            self._extra_ready = threading.Event()
            threading.Thread(target=self._spawn_all, args=(self._extra, count, self._extra_ready),
                             name="mesh-pool-more", daemon=True).start()

    def tick(self) -> None:
        """Once a frame: stop the extra workers when there has been no work
        for EXTRA_IDLE seconds."""
        if self._extra is None or self._futures or self._extra_futures:
            return
        if not self._extra_ready.is_set() or time.monotonic() - self._last_work < EXTRA_IDLE:
            return
        extra, self._extra = self._extra, None
        self._busy_since = None
        extra.shutdown(wait=False)  # nothing is queued: the processes end

    def world_saved(self) -> None:
        """Region files changed on disk: later jobs reopen the world."""
        self.generation += 1

    def retarget(self, world_path: Path) -> None:
        """Later jobs are for this world (the processes stay). A world being
        opened is much to read: the other workers are started at once."""
        self.world_path = str(world_path)
        self.generation += 1
        self._last_work = time.monotonic()  # (not stopped for having had nothing to do in the menu)
        self._start_extra()

    def wait_idle(self, timeout: float = 10.0) -> None:
        """Let running jobs finish reading region files before a save replaces them."""
        pending = tuple(self._futures) + tuple(self._extra_futures)
        if pending:
            wait(pending, timeout=timeout)

    def shutdown(self) -> None:
        with self._extra_lock:
            self._closed = True
            extra, self._extra = self._extra, None
        self._executor.shutdown(wait=False, cancel_futures=True)
        if extra is not None:
            extra.shutdown(wait=False, cancel_futures=True)
        try:
            os.remove(self._args_file)  # (every worker read it as it started)
        except OSError:
            pass
