"""Fast reading and writing of Minecraft structure files (.nbt).

A structure lists every block as its own small compound ({pos: [x, y, z],
state: n}), which is millions of objects for a big copy. Going through a
general NBT library takes minutes, so the plain block entries are written
and read here as fixed 36-byte records with numpy; only entries with block
entity data ("nbt") go through nbtlib.
"""
from __future__ import annotations

import gzip
import io
import struct

import nbtlib
import numpy as np

_POS_FIRST = np.dtype([
    ("t1", "u1"), ("n1", ">u2"), ("s1", "S3"), ("et", "u1"), ("len", ">i4"),
    ("x", ">i4"), ("y", ">i4"), ("z", ">i4"),
    ("t2", "u1"), ("n2", ">u2"), ("s2", "S5"), ("state", ">i4"), ("end", "u1")])
_STATE_FIRST = np.dtype([
    ("t2", "u1"), ("n2", ">u2"), ("s2", "S5"), ("state", ">i4"),
    ("t1", "u1"), ("n1", ">u2"), ("s1", "S3"), ("et", "u1"), ("len", ">i4"),
    ("x", ">i4"), ("y", ">i4"), ("z", ">i4"), ("end", "u1")])
assert _POS_FIRST.itemsize == _STATE_FIRST.itemsize == 36
_RECORD = 36
_CHUNK = 1 << 20


def _named(out, name: str, tag) -> None:
    encoded = name.encode("utf-8")
    out.write(bytes([tag.tag_id]) + struct.pack(">H", len(encoded)) + encoded)
    tag.write(out)


def _entity_entries(mobs):
    out = nbtlib.List[nbtlib.Compound]()
    for (x, y, z), nbt in mobs or ():
        out.append(nbtlib.Compound({
            "pos": nbtlib.List[nbtlib.Double]([nbtlib.Double(x), nbtlib.Double(y), nbtlib.Double(z)]),
            "blockPos": nbtlib.List[nbtlib.Int]([nbtlib.Int(int(np.floor(v))) for v in (x, y, z)]),
            "nbt": nbt}))
    return out


def write_structure(blocks, palette_tags, entities, path, data_version: int, mobs=()) -> None:
    """blocks: [y][z][x] indices into palette_tags; entities: {(x, y, z): nbt}
    (block entities); mobs: [((x, y, z) floats, nbt)]."""
    height, length, width = blocks.shape
    flat = blocks.reshape(-1)
    count = flat.size
    special = np.zeros(count, dtype=bool)
    for x, y, z in entities:
        special[(y * length + z) * width + x] = True
    with gzip.open(str(path), "wb", compresslevel=4) as out:
        out.write(b"\x0a\x00\x00")  # root compound, empty name
        _named(out, "DataVersion", nbtlib.Int(data_version))
        _named(out, "size", nbtlib.List[nbtlib.Int]([nbtlib.Int(width), nbtlib.Int(height), nbtlib.Int(length)]))
        _named(out, "palette", nbtlib.List[nbtlib.Compound](palette_tags))
        _named(out, "entities", _entity_entries(mobs))
        out.write(b"\x09" + struct.pack(">H", 6) + b"blocks" + b"\x0a" + struct.pack(">i", count))
        for begin in range(0, count, _CHUNK):
            index = np.arange(begin, min(count, begin + _CHUNK))
            keep = ~special[index]
            index = index[keep]
            records = np.zeros(index.size, dtype=_POS_FIRST)
            records["t1"], records["n1"], records["s1"], records["et"], records["len"] = 9, 3, b"pos", 3, 3
            records["t2"], records["n2"], records["s2"] = 3, 5, b"state"
            records["x"] = index % width
            records["z"] = (index // width) % length
            records["y"] = index // (width * length)
            records["state"] = flat[index]
            out.write(records.tobytes())
        for (x, y, z), nbt in entities.items():
            entry = nbtlib.Compound({
                "pos": nbtlib.List[nbtlib.Int]([nbtlib.Int(x), nbtlib.Int(y), nbtlib.Int(z)]),
                "state": nbtlib.Int(int(flat[(y * length + z) * width + x])),
                "nbt": nbt})
            entry.write(out)
        out.write(b"\x00")


def read_structure(path, info=None):
    """Returns (size, palettes, xs, ys, zs, states, nbt_entries, mobs);
    nbt_entries are ((x, y, z), Compound), mobs ((x, y, z) floats, Compound).
    A dict passed as ``info`` gets the file's "data_version"."""
    with open(path, "rb") as handle:
        data = handle.read()
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    buf = io.BytesIO(data)
    if buf.read(1) != b"\x0a":
        raise ValueError("Not a structure file")
    buf.read(struct.unpack(">H", buf.read(2))[0])
    fields, parts, special = {}, [], []
    while True:
        tag_type = buf.read(1)[0]
        if tag_type == 0:
            break
        name = buf.read(struct.unpack(">H", buf.read(2))[0]).decode("utf-8", "replace")
        if name == "blocks" and tag_type == 9:
            element, count = buf.read(1)[0], struct.unpack(">i", buf.read(4))[0]
            if element == 10 and count > 0:
                pos = _read_blocks(data, buf.tell(), count, parts, special)
                buf.seek(pos)
            continue
        fields[name] = nbtlib.tag.Base.all_tags[tag_type].parse(buf, "big")
    size = [int(v) for v in fields["size"]]
    if info is not None:
        info["data_version"] = int(fields.get("DataVersion", 0) or 0)
    palettes =[list(fields["palette"])] if "palette" in fields else [list(p) for p in fields.get("palettes", [])]
    if parts:
        xs, ys, zs, states = (np.concatenate([p[k] for p in parts]) for k in range(4))
    else:
        xs = ys = zs = states = np.zeros(0, dtype=np.int64)
    mobs = []
    for entry in fields.get("entities") or ():
        pos = entry.get("pos") or entry.get("blockPos")
        if pos is not None and len(pos) == 3 and isinstance(entry.get("nbt"), nbtlib.Compound):
            mobs.append((tuple(float(v) for v in pos), entry["nbt"]))
    return size, palettes, xs, ys, zs, states, special, mobs


def _read_blocks(data, pos, count, parts, special):
    done = 0
    buf = io.BytesIO(data)
    while done < count:
        available = min(count - done, _CHUNK, (len(data) - pos) // _RECORD)
        taken = 0
        if available:
            for layout in (_POS_FIRST, _STATE_FIRST):
                seg = np.frombuffer(data, dtype=layout, count=available, offset=pos)
                ok = ((seg["t1"] == 9) & (seg["n1"] == 3) & (seg["s1"] == b"pos") & (seg["et"] == 3)
                      & (seg["len"] == 3) & (seg["t2"] == 3) & (seg["n2"] == 5) & (seg["s2"] == b"state")
                      & (seg["end"] == 0))
                taken = available if ok.all() else int(np.argmin(ok))
                if taken:
                    seg = seg[:taken]
                    parts.append((seg["x"].astype(np.int64), seg["y"].astype(np.int64),
                                  seg["z"].astype(np.int64), seg["state"].astype(np.int64)))
                    break
        if taken:
            pos += taken * _RECORD
            done += taken
            continue
        buf.seek(pos)  # an entry with block entity data, or another layout
        entry = nbtlib.Compound.parse(buf, "big")
        pos = buf.tell()
        x, y, z = (int(v) for v in entry["pos"])
        parts.append((np.array([x]), np.array([y]), np.array([z]), np.array([int(entry["state"])])))
        if "nbt" in entry:
            special.append(((x, y, z), entry["nbt"]))
        done += 1
    return pos
