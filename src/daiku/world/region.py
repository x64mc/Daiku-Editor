"""Read and safely rewrite Java Anvil region files (.mca)."""

from __future__ import annotations

import gzip
import io
import math
import struct
import time
import zlib
from dataclasses import dataclass
from pathlib import Path

import nbtlib

from daiku.storage.backups import save_file_with_backups


SECTOR_BYTES = 4096
HEADER_BYTES = 2 * SECTOR_BYTES
CHUNKS_PER_REGION = 32
MAX_SECTOR_OFFSET = 1 << 24


class RegionFormatError(ValueError):
    """The region file or one of its chunk records is malformed."""


@dataclass(frozen=True)
class ChunkRecord:
    compressed_payload: bytes
    compression: int
    timestamp: int

    @property
    def external(self) -> bool:
        return bool(self.compression & 0x80)


class AnvilRegion:
    """A region's 1024 chunk slots, retaining untouched compressed payloads."""

    def __init__(self, path: Path, region_x: int, region_z: int):
        self.path = Path(path)
        self.region_x = int(region_x)
        self.region_z = int(region_z)
        self.records: dict[int, ChunkRecord] = {}
        self.changed: set[int] = set()
        if self.path.exists():
            data = self.path.read_bytes()
            if data:  # the game leaves 0-byte files for regions that never held chunks
                self._read_header(data)

    @staticmethod
    def chunk_index(local_x: int, local_z: int) -> int:
        if not (0 <= local_x < CHUNKS_PER_REGION and 0 <= local_z < CHUNKS_PER_REGION):
            raise ValueError("local chunk coordinates must be in the range 0..31")
        return local_x + local_z * CHUNKS_PER_REGION

    @staticmethod
    def region_coordinates(chunk_x: int, chunk_z: int) -> tuple[int, int, int, int]:
        region_x, local_x = divmod(int(chunk_x), CHUNKS_PER_REGION)
        region_z, local_z = divmod(int(chunk_z), CHUNKS_PER_REGION)
        return region_x, region_z, local_x, local_z

    def _read_header(self, data: bytes) -> None:
        if len(data) < HEADER_BYTES:
            raise RegionFormatError(f"{self.path} is shorter than the 8 KiB region header")
        # Old versions (1.2 - 1.7) did not always pad the last sector.
        sector_count = math.ceil(len(data) / SECTOR_BYTES)
        for index in range(CHUNKS_PER_REGION * CHUNKS_PER_REGION):
            location = data[index * 4:index * 4 + 4]
            sector_offset = int.from_bytes(location[:3], "big")
            allocated = location[3]
            timestamp = struct.unpack_from(">I", data, SECTOR_BYTES + index * 4)[0]
            if sector_offset == 0:
                if allocated != 0:
                    raise RegionFormatError(f"empty location entry {index} has a sector count")
                continue
            if sector_offset < 2 or allocated == 0 or sector_offset + allocated > sector_count:
                raise RegionFormatError(f"chunk slot {index} has an invalid sector range")
            start = sector_offset * SECTOR_BYTES
            length = struct.unpack_from(">I", data, start)[0]
            if length < 1 or length > allocated * SECTOR_BYTES - 4 or start + 4 + length > len(data):
                raise RegionFormatError(f"chunk slot {index} has an invalid record length")
            compression = data[start + 4]
            record_end = start + 4 + length
            compressed = data[start + 5:record_end]
            self.records[index] = ChunkRecord(compressed, compression, timestamp)

    def global_chunk_coordinates(self, index: int) -> tuple[int, int]:
        local_x = index % CHUNKS_PER_REGION
        local_z = index // CHUNKS_PER_REGION
        return self.region_x * CHUNKS_PER_REGION + local_x, self.region_z * CHUNKS_PER_REGION + local_z

    def read_chunk(self, local_x: int, local_z: int):
        index = self.chunk_index(local_x, local_z)
        record = self.records.get(index)
        if record is None:
            return None
        compressed = record.compressed_payload
        compression = record.compression & 0x7F
        if record.external:
            chunk_x, chunk_z = self.global_chunk_coordinates(index)
            external_path = self.path.parent / f"c.{chunk_x}.{chunk_z}.mcc"
            try:
                compressed = external_path.read_bytes()
            except OSError as error:
                raise RegionFormatError(f"external chunk file is missing: {external_path}") from error
        try:
            if compression == 1:
                raw_nbt = gzip.decompress(compressed)
            elif compression == 2:
                raw_nbt = zlib.decompress(compressed)
            elif compression == 3:
                raw_nbt = compressed
            elif compression == 4:
                raise RegionFormatError("LZ4-compressed chunks are not supported yet")
            else:
                raise RegionFormatError(f"unknown chunk compression type: {compression}")
            return nbtlib.File.parse(io.BytesIO(raw_nbt), byteorder="big")
        except RegionFormatError:
            raise
        except Exception as error:
            raise RegionFormatError(f"could not decode chunk slot {index}: {error}") from error

    def set_chunk(self, local_x: int, local_z: int, chunk: nbtlib.File) -> None:
        index = self.chunk_index(local_x, local_z)
        buffer = io.BytesIO()
        chunk.write(buffer, byteorder="big")
        self.records[index] = ChunkRecord(zlib.compress(buffer.getvalue()), 2, int(time.time()))
        self.changed.add(index)

    def delete_chunk(self, local_x: int, local_z: int) -> None:
        index = self.chunk_index(local_x, local_z)
        self.records.pop(index, None)
        self.changed.add(index)

    def to_bytes(self) -> bytes:
        header = bytearray(HEADER_BYTES)
        output = bytearray(header)
        sector = 2
        locations: dict[int, tuple[int, int]] = {}

        for index in sorted(self.records):
            record = self.records[index]
            if record.external:
                payload = b""
            else:
                payload = record.compressed_payload
            length = 1 + len(payload)
            sectors = math.ceil((4 + length) / SECTOR_BYTES)
            if sectors > 255:
                raise RegionFormatError(f"chunk slot {index} exceeds the 255-sector Anvil limit")
            if sector >= MAX_SECTOR_OFFSET:
                raise RegionFormatError("region exceeds the maximum 24-bit sector address")
            locations[index] = (sector, sectors)

            start = sector * SECTOR_BYTES
            required = start + sectors * SECTOR_BYTES
            if len(output) < required:
                output.extend(b"\x00" * (required - len(output)))
            struct.pack_into(">I", output, start, length)
            output[start + 4] = record.compression
            output[start + 5:start + 5 + len(payload)] = payload
            sector += sectors

        now = int(time.time())
        for index in range(CHUNKS_PER_REGION * CHUNKS_PER_REGION):
            if index in locations:
                offset, count = locations[index]
                output[index * 4:index * 4 + 4] = offset.to_bytes(3, "big") + bytes((count,))
            timestamp = now if index in self.changed else self.records.get(index, ChunkRecord(b"", 0, 0)).timestamp
            struct.pack_into(">I", output, SECTOR_BYTES + index * 4, timestamp & 0xFFFFFFFF)
        return bytes(output)

    def save(self) -> None:
        if not self.changed:
            return
        data = self.to_bytes()
        save_file_with_backups(self.path, lambda staged: staged.write_bytes(data))
        self.changed.clear()
