"""World-folder discovery and level.dat metadata."""

from __future__ import annotations

import gzip
import msvcrt
import threading
from collections import OrderedDict
from pathlib import Path

import nbtlib


DIMENSIONS = {
    "Overworld": Path("region"),
    "Nether": Path("DIM-1") / "region",
    "End": Path("DIM1") / "region",
}


class JavaWorld:
    def __init__(self, path: Path, lock: bool = True):
        """lock=False opens a read-only view for mesh worker processes: it never
        takes session.lock and must never save."""
        self.path = Path(path).resolve()
        self.level_dat_path = self.path / "level.dat"
        if not self.level_dat_path.is_file():
            raise FileNotFoundError(f"No level.dat in {self.path}")
        with gzip.open(self.level_dat_path, "rb") as stream:
            self.level_data = nbtlib.File.parse(stream, byteorder="big")
        data = self.level_data.get("Data", {})
        self.name = str(data.get("LevelName", self.path.name))
        self.data_version = int(data.get("DataVersion", 0))
        self._regions = {}
        # Entity regions (<dimension>/entities/r.X.Z.mca), opened only when
        # entities are edited; saved with the block regions.
        self._entity_regions = {}
        self._regions_lock = threading.RLock()
        self._chunk_cache = OrderedDict()
        self._chunk_cache_limit = 256
        # (dimension, cx, cz) -> chunk_facing_edges(): ~25 KB each.
        self._render_boundary_cache = OrderedDict()
        self._render_boundary_cache_limit = 2048
        self._session_file = None
        self.read_only = not lock
        self._codec = None
        from daiku.world.players import Players
        self.players = Players(self)
        if lock:
            self.acquire_session_lock()

    # ---- Worlds older than 1.18 (daiku.world.legacy_chunks) ----

    @property
    def legacy(self) -> bool:
        from daiku.world.legacy_chunks import FIRST_NATIVE
        return 0 <= int(self.data_version or 0) < FIRST_NATIVE

    @property
    def codec(self):
        """Reads and writes this world's chunk format, or None (1.18+)."""
        if self._codec is None and self.legacy:
            from daiku.world.legacy_chunks import codec_for, release_guess
            guess = None if self.data_version else release_guess(self.level_data)
            self._codec = codec_for(self, guess)
        return self._codec

    @property
    def entities_in_chunks(self) -> bool:
        """Before 1.17 entities are kept in the block chunks (Level.Entities)."""
        from daiku.world.legacy_chunks import ENTITY_FILES
        return int(self.data_version or 0) < ENTITY_FILES

    @property
    def height_range(self) -> tuple[int, int]:
        return (0, 255) if self.legacy else (-64, 319)

    def acquire_session_lock(self) -> None:
        if self._session_file is not None:
            return
        lock_file = open(self.path / "session.lock", "a+b")
        lock_file.seek(0, 2)
        if lock_file.tell() == 0:
            lock_file.write(b"\x00")
            lock_file.flush()
        lock_file.seek(0)
        try:
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            lock_file.close()
            raise PermissionError("This world is already open in Minecraft or another editor") from error
        self._session_file = lock_file

    def close(self) -> None:
        if self._session_file is not None:
            self._session_file.seek(0)
            try:
                msvcrt.locking(self._session_file.fileno(), msvcrt.LK_UNLCK, 1)
            finally:
                self._session_file.close()
                self._session_file = None

    def __enter__(self):
        return self

    def __exit__(self, _exc_type, _exc, _tb):
        self.close()

    def open_chunk(self, chunk_x: int, chunk_z: int, dimension: str = "Overworld"):
        from daiku.world.chunk import JavaChunk
        from daiku.world.region import AnvilRegion
        key = (dimension, int(chunk_x), int(chunk_z))
        with self._regions_lock:
            region_x, region_z, local_x, local_z = AnvilRegion.region_coordinates(chunk_x, chunk_z)
            region = self.open_region(region_x, region_z, dimension)
            record = region.records.get(AnvilRegion.chunk_index(local_x, local_z))
            cached = self._chunk_cache.get(key)
            if cached is not None:
                # A chunk parsed before another copy of it was saved (the
                # cache dropped the copy being edited, then a mesh job read
                # the old record) is stale: parse the region's record again.
                if cached.dirty or getattr(cached, "_record", record) is record:
                    self._chunk_cache.move_to_end(key)
                    return cached
                del self._chunk_cache[key]
            tag = region.read_chunk(local_x, local_z)
            if tag is None:
                return None
            chunk = JavaChunk(tag, region, local_x, local_z, self.codec)
            chunk._record = record
            self._chunk_cache[key] = chunk
            while len(self._chunk_cache) > self._chunk_cache_limit:
                self._chunk_cache.popitem(last=False)
            return chunk

    def _chunk_record(self, chunk_x: int, chunk_z: int, dimension: str = "Overworld"):
        """The region's current record object for a chunk (identity marks a version)."""
        from daiku.world.region import AnvilRegion
        region_x, region_z, local_x, local_z = AnvilRegion.region_coordinates(chunk_x, chunk_z)
        with self._regions_lock:
            region = self.open_region(region_x, region_z, dimension)
            return region.records.get(AnvilRegion.chunk_index(local_x, local_z))

    def chunk_positions(self, dimension: str = "Overworld"):
        """Every chunk the dimension holds, as an (N, 2) int32 array of (cx, cz):
        MCEdit's level.allChunks. Only the 4 KiB location table of each region
        file is read; regions already open answer from memory, so unsaved
        creations and deletions count.

        The files are read without the world's lock held. Opening a file for
        the first time since it was written (a world Minecraft has just
        saved, or a new copy) takes milliseconds, a virus scanner looking at
        it first, and a world has hundreds: the editor, which draws the first
        chunks of a world while a thread of its own reads this list, would
        wait a second for the lock."""
        import numpy as np
        import re
        from daiku.world.region import CHUNKS_PER_REGION
        name = re.compile(r"^r\.(-?\d+)\.(-?\d+)\.mca$")
        local = np.arange(CHUNKS_PER_REGION * CHUNKS_PER_REGION, dtype=np.int32)
        local_x, local_z = local % CHUNKS_PER_REGION, local // CHUNKS_PER_REGION
        parts = []
        with self._regions_lock:
            open_regions = {(rx, rz): region for (dim, rx, rz), region in self._regions.items()
                            if dim == dimension}
        directory = self.region_directory(dimension)
        for path in (directory.iterdir() if directory.is_dir() else ()):
            match = name.match(path.name)
            if not match:
                continue
            region_x, region_z = int(match.group(1)), int(match.group(2))
            if (region_x, region_z) in open_regions:
                continue
            try:
                with open(path, "rb") as stream:
                    header = stream.read(4096)
            except OSError:
                continue
            if len(header) < 4096:
                continue
            locations = np.frombuffer(header, dtype=">u4")
            present = (locations >> 8) != 0  # sector offset 0 = no chunk
            parts.append(np.column_stack((local_x[present] + region_x * CHUNKS_PER_REGION,
                                          local_z[present] + region_z * CHUNKS_PER_REGION)))
        with self._regions_lock:
            for (region_x, region_z), region in open_regions.items():
                indices = np.fromiter(region.records.keys(), dtype=np.int32)
                parts.append(np.column_stack((indices % CHUNKS_PER_REGION + region_x * CHUNKS_PER_REGION,
                                              indices // CHUNKS_PER_REGION + region_z * CHUNKS_PER_REGION)))
        if not parts:
            return np.zeros((0, 2), dtype=np.int32)
        return np.concatenate(parts).astype(np.int32)

    def region_directory(self, dimension: str = "Overworld") -> Path:
        try:
            relative = DIMENSIONS[dimension]
        except KeyError as error:
            raise ValueError(f"unsupported dimension: {dimension}") from error
        return self.path / relative

    def region_path(self, region_x: int, region_z: int, dimension: str = "Overworld") -> Path:
        return self.region_directory(dimension) / f"r.{region_x}.{region_z}.mca"

    def open_region(self, region_x: int, region_z: int, dimension: str = "Overworld"):
        from daiku.world.region import AnvilRegion
        key = (dimension, int(region_x), int(region_z))
        with self._regions_lock:
            if key not in self._regions:
                self._regions[key] = AnvilRegion(self.region_path(region_x, region_z, dimension), region_x, region_z)
            return self._regions[key]

    def _relight_neighbors(self) -> None:
        """Light crosses chunk borders, so chunks next to an edited chunk are
        relit too (a removed torch or hill no longer lights or shades them)."""
        from daiku.world.region import CHUNKS_PER_REGION
        edited = set()
        for (dimension, region_x, region_z), region in self._regions.items():
            for index in region.changed:
                if index in region.records:
                    edited.add((dimension, region_x * CHUNKS_PER_REGION + index % CHUNKS_PER_REGION,
                                region_z * CHUNKS_PER_REGION + index // CHUNKS_PER_REGION))
        for dimension, chunk_x, chunk_z in edited:
            chunk = self.open_chunk(chunk_x, chunk_z, dimension)
            if chunk is None:
                continue
            pruned = chunk.prune_block_entities()
            codec = chunk.codec
            added = (chunk.complete_block_entities()
                     if codec is None or getattr(codec, "completes_block_entities", False) else 0)
            if pruned or added:
                chunk.save()
        codec = self.codec
        if codec is not None and codec.own_light:
            # 1.13 and older: the light is computed here and stored.
            from daiku.world import lighting
            for dimension in {key[0] for key in edited}:
                lighting.relight(self, dimension, [(x, z) for d, x, z in edited if d == dimension])
            return
        for dimension, chunk_x, chunk_z in edited:
            for dx in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    key = (dimension, chunk_x + dx, chunk_z + dz)
                    if (dx or dz) and key not in edited:
                        chunk = self.open_chunk(key[1], key[2], dimension)
                        if chunk is not None and chunk.chunk_tag.get("isLightOn"):
                            chunk.dirty = True
                            chunk.save()

    # ---- Entities (1.17+: their own region files) ----

    def entity_directory(self, dimension: str = "Overworld") -> Path:
        return self.region_directory(dimension).parent / "entities"

    def open_entity_region(self, region_x: int, region_z: int, dimension: str = "Overworld"):
        from daiku.world.region import AnvilRegion
        key = (dimension, int(region_x), int(region_z))
        with self._regions_lock:
            if key not in self._entity_regions:
                path = self.entity_directory(dimension) / f"r.{region_x}.{region_z}.mca"
                self._entity_regions[key] = AnvilRegion(path, region_x, region_z)
            return self._entity_regions[key]

    def read_entity_chunk(self, chunk_x: int, chunk_z: int, dimension: str = "Overworld"):
        """The entity chunk's NBT (with an "Entities" list), or None."""
        from daiku.world.region import AnvilRegion
        if self.entities_in_chunks:
            import copy
            chunk = self.open_chunk(chunk_x, chunk_z, dimension)
            if chunk is None:
                return None
            return nbtlib.File({"Entities": copy.deepcopy(chunk.root.get("Entities")
                                                          or nbtlib.List[nbtlib.Compound]())})
        region_x, region_z, local_x, local_z = AnvilRegion.region_coordinates(chunk_x, chunk_z)
        with self._regions_lock:
            return self.open_entity_region(region_x, region_z, dimension).read_chunk(local_x, local_z)

    def write_entity_chunk(self, chunk_x: int, chunk_z: int, tag, dimension: str = "Overworld") -> None:
        from daiku.world.region import AnvilRegion
        if self.entities_in_chunks:
            import copy
            with self._regions_lock:
                chunk = self.open_chunk(chunk_x, chunk_z, dimension)
                if chunk is None:
                    return  # no chunk there: the game would not keep them
                chunk.root["Entities"] = copy.deepcopy(tag.get("Entities") or nbtlib.List[nbtlib.Compound]())
                chunk.dirty = True
                chunk.save()
            return
        region_x, region_z, local_x, local_z = AnvilRegion.region_coordinates(chunk_x, chunk_z)
        with self._regions_lock:
            self.open_entity_region(region_x, region_z, dimension).set_chunk(local_x, local_z, tag)

    def has_unsaved_changes(self) -> bool:
        with self._regions_lock:
            return any(region.changed for region in self._regions.values()) or \
                any(region.changed for region in self._entity_regions.values()) or \
                self.players.has_unsaved_changes()

    def save(self) -> int:
        if self.read_only:
            raise PermissionError("this world was opened read-only")
        saved = 0
        with self._regions_lock:
            self._relight_neighbors()
            for region in (*self._regions.values(), *self._entity_regions.values()):
                if region.changed:
                    if not region.path.parent.is_dir():
                        region.path.parent.mkdir(parents=True)
                    region.save()
                    saved += 1
            saved += self.players.save()  # level.dat and playerdata
        return saved
