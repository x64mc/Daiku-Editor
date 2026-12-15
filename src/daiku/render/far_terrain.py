"""The editor's far terrain: one coarse mesh per region past the surface tiles.

Region meshes come from region_lod (worker processes for regions as saved,
the editor's thread pool for regions with unsaved edits). Each is one vertex
buffer drawn with glMultiDrawArrays, one range per chunk, so the chunks the
editor already draws as full or surface meshes are skipped.
"""

from __future__ import annotations

import ctypes
import math
import os

import numpy as np
from OpenGL.GL import (
    GL_ARRAY_BUFFER, GL_COLOR_ARRAY, GL_FLOAT, GL_QUADS, GL_STATIC_DRAW, GL_TEXTURE_2D,
    GL_UNSIGNED_BYTE, GL_VERTEX_ARRAY, glBindBuffer, glBufferData, glColorPointer,
    glDeleteBuffers, glDisable, glDisableClientState, glDrawArrays, glEnableClientState,
    glGenBuffers, glMultiDrawArrays, glVertexPointer,
)

from daiku.render.region_lod import CHUNKS, build_region_lod, cell_size_for

# Surface tiles reach at least this many chunks (the editor's detail distance
# may push them further); region meshes take over past them.
SURFACE_LIMIT = 24


class FarTerrain:
    memory_limit = 256 * 1024 * 1024

    def __init__(self):
        self.regions: dict[tuple, dict] = {}  # (dimension, rx, rz) -> entry
        self.jobs: dict[tuple, tuple] = {}  # key -> (future, cell, revision)
        self.revisions: dict[tuple, int] = {}  # bumped by edits
        self.bytes = 0
        self.skip_version = None  # fine-mesh set the draw counts were made for

    # ---- lifetime ----

    def clear(self):
        for future, _cell, _revision in self.jobs.values():
            future.cancel()
        self.jobs.clear()
        for key in tuple(self.regions):
            self._drop(key)
        self.revisions.clear()
        self.skip_version = None

    def _drop(self, key):
        entry = self.regions.pop(key, None)
        if entry is not None:
            if entry["buffer"]:
                glDeleteBuffers(1, [entry["buffer"]])
            self.bytes -= entry["bytes"]

    def invalidate_chunk(self, dimension, chunk_x, chunk_z):
        """An edit: the region's mesh is rebuilt from the edited world."""
        key = (dimension, chunk_x >> 5, chunk_z >> 5)
        self.revisions[key] = self.revisions.get(key, 0) + 1
        entry = self.regions.get(key)
        if entry is not None:
            entry["stale"] = True

    # ---- loading ----

    def update(self, world, dimension, camera_x, camera_z, radius, fine_radius, pool, executor,
               changed_regions, lod_colors):
        """Schedule region meshes within `radius` chunks when that reaches past
        the chunk meshes (fine_radius), nearest first; drop the ones that fell
        out of range."""
        center_x, center_z = camera_x / 16.0, camera_z / 16.0
        active = radius > fine_radius
        for key in tuple(self.regions):
            if not active or key[0] != dimension or self._distance(key, center_x, center_z) > radius + CHUNKS:
                self._drop(key)
                self.skip_version = None
        for key, (future, _cell, _revision) in tuple(self.jobs.items()):
            if not active or key[0] != dimension or self._distance(key, center_x, center_z) > radius + CHUNKS:
                if future.cancel():
                    del self.jobs[key]
        if not active or world is None:
            return
        self._collect(dimension)
        if pool is not None and pool.starting:
            # The workers are there in a moment. A region built on the editor's
            # own threads meanwhile (a second or two of work) would hold up
            # its frames just when the first chunks are to appear.
            return
        workers = pool.workers if pool is not None and pool.ready.is_set() else 1
        if len(self.jobs) >= max(1, workers // 2):
            return  # leave most workers to the chunk meshes near the camera
        present = self._region_files(world, dimension)
        wanted = []
        for rx, rz in present:
            key = (dimension, rx, rz)
            distance = self._distance(key, center_x, center_z)
            if distance > radius or key in self.jobs:
                continue
            cell = cell_size_for(distance)
            entry = self.regions.get(key)
            if entry is not None and entry["cell"] == cell and not entry["stale"]:
                continue
            wanted.append((distance, key, cell))
        wanted.sort()
        for distance, key, cell in wanted[:max(1, workers // 2) - len(self.jobs)]:
            if self.bytes > self.memory_limit and key not in self.regions:
                break
            live = (key[1], key[2]) in changed_regions
            if live or pool is None or not pool.ready.is_set():
                future = executor.submit(build_region_lod, world, dimension, key[1], key[2], cell,
                                         lod_colors, lod_colors.block_shapes)
            else:
                future = pool.submit_region(dimension, key[1], key[2], cell)
            self.jobs[key] = (future, cell, self.revisions.get(key, 0))

    @staticmethod
    def _distance(key, center_x, center_z):
        """Chunks from the camera to the region's nearest chunk (square distance)."""
        _dimension, rx, rz = key
        dx = max(rx * CHUNKS - center_x, 0.0, center_x - (rx * CHUNKS + CHUNKS))
        dz = max(rz * CHUNKS - center_z, 0.0, center_z - (rz * CHUNKS + CHUNKS))
        return max(dx, dz)

    _files_cache = (None, None, 0.0)

    def _region_files(self, world, dimension):
        import time
        path, regions, when = self._files_cache
        directory = world.region_directory(dimension)
        if path != directory or time.monotonic() - when > 5.0:
            regions = []
            try:
                # (The sizes come with the listing: asking for each file's
                # took 30 ms for 200 regions, every five seconds.)
                with os.scandir(directory) as entries:
                    for entry in entries:
                        parts = entry.name.split(".")
                        if len(parts) != 4 or parts[0] != "r" or parts[3] != "mca":
                            continue
                        try:
                            if entry.stat().st_size > 8192:
                                regions.append((int(parts[1]), int(parts[2])))
                        except (ValueError, OSError):
                            continue
            except OSError:
                pass  # no such folder: this dimension holds nothing
            self._files_cache = (directory, regions, time.monotonic())
        return regions

    def _collect(self, dimension):
        for key, (future, cell, revision) in tuple(self.jobs.items()):
            if not future.done():
                continue
            del self.jobs[key]
            try:
                result = future.result()
            except Exception:
                result = None
            if key[0] != dimension:
                continue
            stale = revision != self.revisions.get(key, 0)
            self._drop(key)
            self.skip_version = None
            if result is None:
                self.regions[key] = {"buffer": 0, "first": None, "count": None, "draw": None,
                                     "cell": cell, "bytes": 0, "stale": stale}
                continue
            vertices, first, count = result
            buffer = glGenBuffers(1)
            glBindBuffer(GL_ARRAY_BUFFER, buffer)
            glBufferData(GL_ARRAY_BUFFER, vertices.nbytes, vertices, GL_STATIC_DRAW)
            glBindBuffer(GL_ARRAY_BUFFER, 0)
            self.regions[key] = {"buffer": buffer, "first": first, "count": count, "draw": count,
                                 "cell": cell, "bytes": int(vertices.nbytes),
                                 "vertices": len(vertices), "ranges": None, "stale": stale}
            self.bytes += int(vertices.nbytes)

    # ---- drawing ----

    def draw(self, dimension, fine_keys, fine_version):
        """Draw every region mesh except the chunks in fine_keys (drawn finer)."""
        if not self.regions:
            return 0
        if self.skip_version != fine_version:
            self._apply_skips(fine_keys)
            self.skip_version = fine_version
        glDisable(GL_TEXTURE_2D)
        glEnableClientState(GL_VERTEX_ARRAY)
        glEnableClientState(GL_COLOR_ARRAY)
        drawn = 0
        for key, entry in self.regions.items():
            if not entry["buffer"] or key[0] != dimension:
                continue
            glBindBuffer(GL_ARRAY_BUFFER, entry["buffer"])
            glVertexPointer(3, GL_FLOAT, 16, ctypes.c_void_p(0))
            glColorPointer(4, GL_UNSIGNED_BYTE, 16, ctypes.c_void_p(12))
            ranges = entry["ranges"]
            if ranges is None:
                glDrawArrays(GL_QUADS, 0, entry["vertices"])
            elif len(ranges[0]):
                glMultiDrawArrays(GL_QUADS, ranges[0], ranges[1], len(ranges[0]))
            drawn += 1
        glBindBuffer(GL_ARRAY_BUFFER, 0)
        glDisableClientState(GL_COLOR_ARRAY)
        glDisableClientState(GL_VERTEX_ARRAY)
        return drawn

    def _apply_skips(self, fine_keys):
        """Per region: None to draw it whole, else (first, count) arrays of the
        runs of chunks left to draw."""
        by_region: dict[tuple, list] = {}
        for chunk_x, chunk_z in fine_keys:
            by_region.setdefault((chunk_x >> 5, chunk_z >> 5), []).append(
                (chunk_z & 31) * CHUNKS + (chunk_x & 31))
        for key, entry in self.regions.items():
            if not entry["buffer"]:
                continue
            skipped = by_region.get((key[1], key[2]))
            if not skipped:
                entry["ranges"] = None
                continue
            count = entry["count"].copy()
            count[np.asarray(skipped, dtype=np.int64)] = 0
            keep = count > 0
            entry["ranges"] = (np.ascontiguousarray(entry["first"][keep], dtype=np.int32),
                               np.ascontiguousarray(count[keep], dtype=np.int32))


def far_plane(radius_chunks: int) -> float:
    """MCEdit's 4000-block far plane, or past the farthest region mesh."""
    return max(4000.0, (radius_chunks + CHUNKS + 2) * 16 * math.sqrt(2.0))
