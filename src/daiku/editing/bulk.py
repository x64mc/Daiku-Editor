"""Large box edits (Delete / Fill / Replace) done one chunk section at a time.

Instead of visiting every block in Python, each 16x16x16 section is mapped
through its palette with numpy, so millions of blocks take seconds. Undo is
kept compact: per section, the changed cells and their old and new palette
indices (zlib-packed), not one Python tuple per block.
"""
from __future__ import annotations

import zlib

import numpy as np

from daiku.world.chunk import BlockState

AIR = BlockState("minecraft:air")
_FULL = 4096


def _pack(array: np.ndarray) -> bytes:
    return zlib.compress(np.ascontiguousarray(array, dtype=np.uint16).tobytes(), 1)


def _unpack(data: bytes) -> np.ndarray:
    return np.frombuffer(zlib.decompress(data), dtype=np.uint16)


class BulkChanges:
    """One undo step made of whole-section records. ``len()`` is the number of
    blocks changed, as with the plain (position, old, new) lists."""

    def __init__(self):
        self.sections = []
        self.count = 0

    def __len__(self) -> int:
        return self.count

    def __bool__(self) -> bool:
        return self.count > 0

    def record(self, chunk_x, chunk_z, section_y, positions, old, new, states):
        size = int(positions.size)
        if not size:
            return
        packed_positions = None if size == _FULL else _pack(positions)
        self.sections.append((chunk_x, chunk_z, section_y, packed_positions,
                              _pack(old), _pack(new), list(states), size))
        self.count += size

    def apply_iter(self, get_chunk, undo: bool, touched: set):
        """Write the old (undo) or new (redo) blocks back; yields progress."""
        order = list(reversed(self.sections)) if undo else self.sections
        total = len(order)
        for done, (chunk_x, chunk_z, section_y, packed, old, new, states, _size) in enumerate(order, 1):
            chunk = get_chunk(chunk_x, chunk_z)
            if chunk is not None:
                positions = np.arange(_FULL) if packed is None else _unpack(packed).astype(np.int64)
                values = _unpack(old if undo else new)
                mask = np.zeros(_FULL, dtype=bool)
                mask[positions] = True
                ids = np.zeros(_FULL, dtype=np.int64)
                ids[positions] = values
                try:
                    chunk.write_section(section_y, mask.reshape(16, 16, 16), ids.reshape(16, 16, 16), states)
                except NotImplementedError:
                    base_y = section_y * 16
                    for k, value in zip(positions.tolist(), values.tolist()):
                        chunk.set_block(k & 15, base_y + (k >> 8), (k >> 4) & 15, states[value])
                touched.add(chunk)
            if done % 16 == 0 or done == total:
                yield done, total


def box_edit_iter(get_chunk, low, high, mapper, y_range=(-64, 319), changes=None, touched=None,
                  chance=100.0, rng=None, inside=None):
    """Change every block in the box [low, high] for which ``mapper(state)``
    gives a new state (None keeps the block). ``chance`` (0-100) changes only
    that share of them, picked at random. Ungenerated chunks are left alone.
    ``inside(xs, ys, zs)`` (numpy arrays of world coordinates, broadcast
    against each other) limits the edit to part of the box: an ellipsoid, the
    walls, the blocks an expression picks...

    Yields (done, total) chunk columns; returns (changes, touched, skipped),
    where skipped counts sections that would need over 256 block states.
    Pass your own ``changes`` (a BulkChanges) and ``touched`` set to keep what
    was written if the edit stops part-way.
    """
    changes = BulkChanges() if changes is None else changes
    touched = set() if touched is None else touched
    y_low, y_high = max(low[1], y_range[0]), min(high[1], y_range[1])
    random = None
    if chance < 100.0:
        random = np.random.default_rng(rng.getrandbits(63) if rng is not None else None)
    cache = {}

    def mapped(state):
        result = cache.get(state, cache)
        if result is cache:
            result = mapper(state)
            if result == state:
                result = None
            cache[state] = result
        return result

    skipped = 0
    chunk_xs = range(low[0] >> 4, (high[0] >> 4) + 1)
    chunk_zs = range(low[2] >> 4, (high[2] >> 4) + 1)
    total, done = len(chunk_xs) * len(chunk_zs), 0
    for chunk_z in chunk_zs:
        for chunk_x in chunk_xs:
            chunk = get_chunk(chunk_x, chunk_z)
            if chunk is not None and y_low <= y_high and chance > 0.0:
                x0, x1 = max(low[0], chunk_x * 16), min(high[0], chunk_x * 16 + 15)
                z0, z1 = max(low[2], chunk_z * 16), min(high[2], chunk_z * 16 + 15)
                for section_y in range(y_low >> 4, (y_high >> 4) + 1):
                    y0, y1 = max(y_low, section_y * 16), min(y_high, section_y * 16 + 15)
                    region = (slice(y0 - section_y * 16, y1 - section_y * 16 + 1),
                              slice(z0 - chunk_z * 16, z1 - chunk_z * 16 + 1),
                              slice(x0 - chunk_x * 16, x1 - chunk_x * 16 + 1))
                    section = chunk.read_section(section_y)
                    if section is None:  # not stored: all air
                        indices, states = None, [AIR]
                    else:
                        indices, states = section
                    targets, lookup = [], np.full(len(states), -1, dtype=np.int64)
                    target_index = {}
                    for i, state in enumerate(states):
                        new = mapped(state)
                        if new is None:
                            continue
                        j = target_index.get(new)
                        if j is None:
                            j = target_index[new] = len(targets)
                            targets.append(new)
                        lookup[i] = j
                    if not targets:
                        continue
                    sub = lookup[indices[region]] if indices is not None else \
                        np.full(tuple(s.stop - s.start for s in region), lookup[0], dtype=np.int64)
                    mask = np.zeros((16, 16, 16), dtype=bool)
                    ids = np.zeros((16, 16, 16), dtype=np.int64)
                    picked = sub >= 0
                    if inside is not None:
                        picked &= np.broadcast_to(inside(np.arange(x0, x1 + 1)[None, None, :],
                                                         np.arange(y0, y1 + 1)[:, None, None],
                                                         np.arange(z0, z1 + 1)[None, :, None]), picked.shape)
                    if random is not None:
                        picked &= random.random(sub.shape) * 100.0 < chance
                    if not picked.any():
                        continue
                    mask[region] = picked
                    ids[region] = np.where(picked, sub, 0)
                    try:
                        positions, old, new, section_states = chunk.write_section(section_y, mask, ids, targets)
                    except NotImplementedError:
                        skipped += 1
                        continue
                    if positions.size:
                        touched.add(chunk)
                        changes.record(chunk_x, chunk_z, section_y, positions, old, new, section_states)
            done += 1
            yield done, total
    return changes, touched, skipped


def save_iter(chunks, on_saved=None):
    """Write edited chunks back to their regions; yields progress."""
    chunks = list(chunks)
    total = len(chunks)
    for done, chunk in enumerate(chunks, 1):
        chunk.save()
        if on_saved is not None:
            on_saved(chunk)
        if done % 8 == 0 or done == total:
            yield done, total
