"""A small, coarse copy of a big schematic file, for its library thumbnail,
made without loading the file.

A 769 x 769 x 769 MCEdit schematic holds 455 million blocks: loading it
takes seconds and about a gigabyte of memory. To show it in the library we
only need its shape, so the file's NBT is read as a stream: the block arrays
are decoded a few megabytes at a time and boiled down into cells of
f x f x f blocks (f chosen so the result is at most ~96 cells across),
each cell taking the top-most block inside it. Memory stays at a few tens
of megabytes whatever the file's size.

read_coarse(path, big_volume, cancel) ->
    ("small", (w, h, l), None)       the file is small: load it normally
    ("coarse", (w, h, l), Schematic) the reduced copy (palette of plain states)
    ("box", (w, h, l) or None, None) shape unknown (format not streamable)

Supports MCEdit/old WorldEdit .schematic, Sponge .schem v1-v3 and
.litematic. Structure .nbt files are small by nature (structure blocks stop
at 48 blocks) and are always loaded normally.
"""
from __future__ import annotations

import gzip
import struct
from pathlib import Path

import numpy as np

from daiku.editing.schematic import Schematic
from daiku.world.chunk import BlockState

CELLS_ACROSS = 96
_INLINE_ARRAY_BYTES = 1 << 16  # arrays bigger than this are streamed, not kept
_CHUNK = 1 << 20
AIR = BlockState("minecraft:air")
_AIR_NAMES = ("minecraft:air", "minecraft:cave_air", "minecraft:void_air", "minecraft:structure_void")


class Cancelled(Exception):
    pass


class _Small(Exception):
    pass


# ---- A streaming NBT reader ----

class _Stream:
    def __init__(self, path: Path):
        raw = open(path, "rb")
        magic = raw.read(2)
        raw.seek(0)
        self.file = gzip.GzipFile(fileobj=raw) if magic == b"\x1f\x8b" else raw
        self.raw = raw

    def read(self, n: int) -> bytes:
        data = self.file.read(n)
        if len(data) != n:
            raise ValueError("The file ends early (damaged)")
        return data

    def skip(self, n: int):
        while n > 0:
            step = min(n, _CHUNK)
            self.read(step)
            n -= step

    def close(self):
        self.file.close()
        self.raw.close()


_SCALARS = {1: ">b", 2: ">h", 3: ">i", 4: ">q", 5: ">f", 6: ">d"}
_ARRAYS = {7: (1, ">i1"), 11: (4, ">i4"), 12: (8, ">i8")}


def _name(stream) -> str:
    (length,) = struct.unpack(">H", stream.read(2))
    return stream.read(length).decode("utf-8", "replace")


def _payload(stream, tag_type, path, stack, on_array):
    if tag_type in _SCALARS:
        fmt = _SCALARS[tag_type]
        return struct.unpack(fmt, stream.read(struct.calcsize(fmt)))[0]
    if tag_type in _ARRAYS:
        size, dtype = _ARRAYS[tag_type]
        (length,) = struct.unpack(">i", stream.read(4))
        if length * size > _INLINE_ARRAY_BYTES:
            on_array(path, tag_type, length, stream, stack)  # it reads (or skips) the bytes
            return ("array", length)
        return np.frombuffer(stream.read(length * size), dtype=dtype)
    if tag_type == 8:
        return _name(stream)
    if tag_type == 9:
        item_type = stream.read(1)[0]
        (length,) = struct.unpack(">i", stream.read(4))
        return [_payload(stream, item_type, path + (i,), stack, on_array) for i in range(max(0, length))]
    if tag_type == 10:
        out = {}
        stack.append(out)
        while True:
            child = stream.read(1)[0]
            if child == 0:
                break
            key = _name(stream)
            out[key] = _payload(stream, child, path + (key,), stack, on_array)
        stack.pop()
        return out
    raise ValueError(f"Unknown NBT tag type {tag_type}")


def _parse(path: Path, on_array) -> dict:
    stream = _Stream(path)
    try:
        if stream.read(1)[0] != 10:
            raise ValueError("Not an NBT file")
        _name(stream)
        return _payload(stream, 10, (), [], on_array)
    finally:
        stream.close()


# ---- Boiling blocks down into cells ----

class _Coarse:
    """Takes a box's block values in file order (x fastest, then z, then y),
    a few at a time; keeps per cell the top-most non-air value (-1: empty)."""

    def __init__(self, size, factor):
        self.w, self.h, self.l = size
        self.f = factor
        self.cw, self.ch, self.cl = (-(-n // factor) for n in size)
        self.cells = np.full((self.ch, self.cl, self.cw), -1, dtype=np.int32)
        self.pending = []
        self.pending_count = 0
        self.layer = 0  # first block layer (y) of the pending slab
        self.total = 0

    def feed(self, values):
        """values: int array of the next blocks; air already mapped to -1."""
        volume = self.w * self.h * self.l
        values = values[:max(0, volume - self.total)]
        self.total += values.size
        self.pending.append(values.astype(np.int32, copy=False))
        self.pending_count += values.size
        slab = self.f * self.w * self.l
        while self.pending_count >= slab or (self.total >= volume and self.pending_count):
            data = np.concatenate(self.pending) if len(self.pending) > 1 else self.pending[0]
            take = min(slab, data.size)
            self._slab(data[:take])
            rest = data[take:]
            self.pending = [rest] if rest.size else []
            self.pending_count = rest.size

    def _slab(self, data):
        layers = data.size // (self.w * self.l)
        f = self.f
        slab = data[:layers * self.w * self.l].reshape(layers, self.l, self.w)
        cy = self.layer // f
        band = 16  # cell rows at a time: a few megabytes of work space
        for z0 in range(0, self.cl, band):
            z1 = min(self.cl, z0 + band)
            part = slab[:, z0 * f:z1 * f, :]
            block = np.full((f, (z1 - z0) * f, self.cw * f), -1, dtype=np.int32)
            block[:layers, :part.shape[1], :self.w] = part
            rows = block.reshape(f, z1 - z0, f, self.cw, f).transpose(1, 3, 0, 2, 4).reshape(z1 - z0, self.cw, -1)
            filled = rows >= 0
            last = rows.shape[2] - 1 - np.argmax(filled[:, :, ::-1], axis=2)  # highest y with a block
            top = np.take_along_axis(rows, last[:, :, None], axis=2)[:, :, 0]
            if cy < self.ch:
                self.cells[cy, z0:z1] = np.where(filled.any(axis=2), top, -1)
        self.layer += f


def _factor(size) -> int:
    return max(1, -(-max(size) // CELLS_ACROSS))


def _stream_bytes(stream, length, cancel, use):
    left = length
    while left > 0:
        if cancel is not None and cancel.is_set():
            raise Cancelled
        step = min(left, _CHUNK)
        use(stream.read(step))
        left -= step


def _stream_varints(stream, length, cancel, coarse, air):
    carry = b""

    def use(chunk):
        nonlocal carry
        data = np.frombuffer(carry + chunk, dtype=np.uint8)
        complete = np.flatnonzero(data < 128)
        end = int(complete[-1]) + 1 if complete.size else 0
        carry = data[end:].tobytes()
        if end:
            from daiku.formats.schematic_files import decode_varints
            values = decode_varints(data[:end])
            coarse.feed(np.where(air[np.minimum(values, air.size - 1)], -1, values))
    _stream_bytes(stream, length, cancel, use)


def _stream_litematic(stream, length, cancel, coarse, bits, count, air):
    from daiku.formats.schematic_files import unpack_litematic
    per_chunk = bits * 16384  # longs holding exactly 64 * 16384 entries
    left, done = length, 0
    while left > 0:
        if cancel is not None and cancel.is_set():
            raise Cancelled
        n = min(left, per_chunk)
        longs = np.frombuffer(stream.read(n * 8), dtype=">i8").astype(np.int64)
        entries = min(count - done, n * 64 // bits)
        if entries > 0:
            values = unpack_litematic(longs, bits, entries)
            coarse.feed(np.where(air[np.minimum(values, air.size - 1)], -1, values))
            done += entries
        left -= n


# ---- The formats ----

def read_coarse(path, big_volume: int, cancel=None, on_size=None):
    """on_size((w, h, l)) is called as soon as a big file's size is known."""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".nbt":
        return "small", None, None
    state = {"kind": None, "size": None, "coarse": {}, "pending": False}

    def dims(compound):
        try:
            return tuple(int(compound[k]) & 0xFFFF for k in ("Width", "Height", "Length"))
        except (KeyError, TypeError):
            return None

    def check_small(size):
        if size is not None and size[0] * size[1] * size[2] <= big_volume:
            raise _Small
        if size is not None and on_size is not None:
            on_size(size)

    def on_array(where, tag_type, length, stream, stack):
        size_of = _ARRAYS[tag_type][0]
        if where == ("Blocks",) and tag_type == 7 and suffix != ".litematic":
            state["kind"] = "legacy"
            size = state["size"] = state["size"] or dims(stack[0])
            if size is not None:
                check_small(size)
                coarse = state["coarse"][0] = _Coarse(size, _factor(size))
                def use(chunk):
                    ids = np.frombuffer(chunk, np.uint8).astype(np.int32)
                    ids[ids == 0] = -1  # air
                    coarse.feed(ids)
                _stream_bytes(stream, length, cancel, use)
                return
        elif where in (("BlockData",), ("Schematic", "Blocks", "Data")) and tag_type == 7:
            state["kind"] = "sponge"
            holder = stack[0] if where == ("BlockData",) else stack[1]
            size = state["size"] = state["size"] or dims(holder)
            palette = (stack[0] if where == ("BlockData",) else stack[-1]).get("Palette")
            if size is not None and isinstance(palette, dict):
                check_small(size)
                air = np.zeros(max(palette.values(), default=0) + 1, dtype=bool)
                for key, value in palette.items():
                    air[value] = str(key).partition("[")[0] in _AIR_NAMES
                coarse = state["coarse"][0] = _Coarse(size, _factor(size))
                _stream_varints(stream, length, cancel, coarse, air)
                return
        elif len(where) == 3 and where[0] == "Regions" and where[2] == "BlockStates" and tag_type == 12:
            state["kind"] = "litematic"
            region = stack[-1]
            palette, size = region.get("BlockStatePalette"), region.get("Size")
            if palette is not None and size is not None:
                box = tuple(abs(int(size[k])) for k in "xyz")
                full = state["size"]
                if full is not None:
                    check_small(full)
                bits = max(2, (len(palette) - 1).bit_length())
                air = np.array([str(entry.get("Name", "")) in _AIR_NAMES for entry in palette] or [True])
                coarse = state["coarse"][where[1]] = _Coarse(box, state["factor"])
                _stream_litematic(stream, length, cancel, coarse, bits, box[0] * box[1] * box[2], air)
                return
        state["pending"] = True
        stream.skip(length * size_of)

    def litematic_box(root):
        regions = root.get("Regions") or {}
        boxes = {}
        for name, region in regions.items():
            pos = [int(region["Position"][k]) for k in "xyz"]
            size = [int(region["Size"][k]) for k in "xyz"]
            boxes[name] = ([p + (s + 1 if s < 0 else 0) for p, s in zip(pos, size)], [abs(s) for s in size])
        if not boxes:
            return None, boxes
        low = [min(b[0][k] for b in boxes.values()) for k in range(3)]
        high = [max(b[0][k] + b[1][k] for b in boxes.values()) for k in range(3)]
        return (low, tuple(high[k] - low[k] for k in range(3))), boxes

    try:
        if suffix == ".litematic":
            # The enclosing box comes from the regions' metadata; read it first
            # (a pass that skips every block array), then stream the blocks.
            state["kind"] = "litematic"
            meta = _parse(path, lambda w, t, n, s, st: s.skip(n * _ARRAYS[t][0]))
            enclosing, boxes = litematic_box(meta)
            if enclosing is None:
                return "box", None, None
            state["size"] = enclosing[1]
            check_small(enclosing[1])
            state["factor"] = _factor(enclosing[1])
            root = _parse(path, on_array)
        else:
            root = _parse(path, on_array)
            if state["size"] is None:
                state["size"] = dims(root) or dims(root.get("Schematic") or {})
                check_small(state["size"])
            if state["pending"] and not state["coarse"] and state["size"] is not None:
                state["pending"] = False
                root = _parse(path, on_array)  # the sizes came after the blocks: once more
    except _Small:
        return "small", state["size"], None
    if state["size"] is None:
        return "box", None, None
    size = state["size"]
    if size[0] * size[1] * size[2] <= big_volume:
        return "small", size, None
    if not state["coarse"]:
        return "box", size, None
    return "coarse", size, _to_schematic(state, root, size, boxes if suffix == ".litematic" else None)


def _to_schematic(state, root, size, boxes):
    """The cells as a Schematic with a palette of plain block states."""
    kind = state["kind"]
    if kind == "litematic":
        factor = state["factor"]
        enclosing_low = [min(b[0][k] for b in boxes.values()) for k in range(3)]
        cw, ch, cl = (-(-n // factor) for n in size)
        cells = np.full((ch, cl, cw), -1, dtype=np.int64)
        states, index = [], {}
        for name, coarse in state["coarse"].items():
            palette = root["Regions"][name]["BlockStatePalette"]
            names = [str(entry.get("Name", "minecraft:air")) for entry in palette]
            lut = np.array([index.setdefault(n, len(index)) for n in names] or [0], dtype=np.int64)
            low = boxes[name][0]
            ox, oy, oz = ((low[k] - enclosing_low[k]) // factor for k in range(3))
            part = coarse.cells
            region = cells[oy:oy + part.shape[0], oz:oz + part.shape[1], ox:ox + part.shape[2]]
            part = part[:region.shape[0], :region.shape[1], :region.shape[2]]
            keep = part >= 0
            region[keep] = lut[np.minimum(part[keep], lut.size - 1)]
        states = [BlockState(n) for n, _ in sorted(index.items(), key=lambda item: item[1])]
    else:
        cells = state["coarse"][0].cells.astype(np.int64)
        if kind == "legacy":
            from daiku.formats.legacy_ids import flattening_table, legacy_to_state
            table = flattening_table()
            top = int(cells.max()) if cells.size else 0
            states = [legacy_to_state(table, i, 0) or BlockState("minecraft:stone") for i in range(max(0, top) + 1)]
            states = [BlockState(s.name) for s in states]
        else:
            body = root.get("Schematic") if isinstance(root.get("Schematic"), dict) else root
            palette = body.get("Palette") or (body.get("Blocks") or {}).get("Palette") or {}
            top = max(palette.values(), default=0)
            names = ["minecraft:stone"] * (top + 1)
            for key, value in palette.items():
                names[value] = str(key).partition("[")[0]
            states = [BlockState(n) for n in names]
    return _cells_schematic(cells, states)


def coarse_from_schematic(schematic):
    """The same coarse copy, of a schematic already in memory (a small file
    whose full mesh would be needlessly heavy for a thumbnail, such as one
    holding thousands of different block states)."""
    size = schematic.size
    coarse = _Coarse(size, _factor(size))
    air = np.array([state.name in _AIR_NAMES for state in schematic.palette])
    flat = schematic.blocks.reshape(-1).astype(np.int32)
    flat[air[flat]] = -1
    coarse.feed(flat)
    return _cells_schematic(coarse.cells.astype(np.int64), [BlockState(s.name) for s in schematic.palette])


def _cells_schematic(cells, states):
    used = np.unique(cells[cells >= 0])
    palette = [AIR] + [states[int(i)] if int(i) < len(states) else BlockState("minecraft:stone") for i in used]
    lut = np.zeros(int(used.max()) + 2 if used.size else 1, dtype=np.uint32)
    lut[used] = np.arange(1, used.size + 1, dtype=np.uint32)
    blocks = np.where(cells >= 0, lut[np.maximum(cells, 0)], 0).astype(np.uint32)
    return Schematic(blocks, palette, [])
