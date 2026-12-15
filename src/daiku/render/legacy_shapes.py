"""Neighbour-dependent shapes of pre-1.13 chunks, for drawing only.

Worlds of 1.12 and older store an id and 4 data bits per block: which way a
fence, pane, iron bars or wall connects, a stair's corner, a door's hinge
(kept in its upper half), a tall flower's upper half and double chests are
not stored. The game works them out from the neighbours when it loads the
chunk; the 1.13 conversion table alone gives every pane and fence its bare
post and every wall no shape at all (up=false, no sides: nothing drawn).

``shaped_view`` gives the mesh builder a copy of a chunk's palettes with
those states worked out (``daiku.editing.shapes``, the rules the game uses),
reading the touching column of each neighbour chunk. The chunk itself is not
changed: what is saved stays the stored id and data.
"""
from __future__ import annotations

from types import SimpleNamespace

import numpy as np

from daiku.world.chunk import BlockState

# Blocks whose drawn state depends on their neighbours (shapes.update_shapes).
_SUFFIXES = ("_fence", "_wall", "_pane", "_stairs", "_door", "_fence_gate")
_NAMES = {"minecraft:iron_bars", "minecraft:chest", "minecraft:trapped_chest", "minecraft:redstone_wire",
          "minecraft:sunflower", "minecraft:lilac", "minecraft:rose_bush", "minecraft:peony",
          "minecraft:tall_grass", "minecraft:large_fern"}
# (dx, dz) of each side neighbour, and where its touching column goes in the padded box [y, z, x].
_SIDES = ((1, 0, (slice(None), slice(1, 17), 17), (slice(None), slice(None), 0)),
          (-1, 0, (slice(None), slice(1, 17), 0), (slice(None), slice(None), 15)),
          (0, 1, (slice(None), 17, slice(1, 17)), (slice(None), 0, slice(None))),
          (0, -1, (slice(None), 0, slice(1, 17)), (slice(None), 15, slice(None))))


def _shaped(name: str) -> bool:
    return name in _NAMES or name.endswith(_SUFFIXES)


def _is_legacy(chunk) -> bool:
    from daiku.world.legacy_chunks import NumericCodec
    return isinstance(getattr(chunk, "codec", None), NumericCodec)


def _sections(chunk):
    """{section y: (list of BlockState, [y, z, x] palette indices)} of a chunk."""
    out = {}
    for section_y in chunk._sections_by_y:
        palette = chunk._palette_cache.get(section_y)
        if palette is None:
            continue
        states = [BlockState.from_tag(tag) for tag in palette.palette]
        out[section_y] = (states, np.asarray(palette.indices, dtype=np.uint16).reshape((16, 16, 16)))
    return out


def shaped_view(chunk, open_neighbor, block_shapes=None):
    """The chunk as it should be drawn: itself when nothing in it needs a
    shape worked out, else a stand-in whose palettes hold the worked-out
    states. ``open_neighbor(dx, dz)`` opens a side neighbour (or None)."""
    if not _is_legacy(chunk) or not chunk._sections_by_y:
        return chunk
    sections = _sections(chunk)
    if not any(_shaped(s.name) for states, _i in sections.values() for s in states):
        return chunk
    from daiku.editing.shapes import update_shapes

    min_section, max_section = min(sections), max(sections)
    height = (max_section - min_section + 1) * 16
    palette = [BlockState("minecraft:air")]
    index = {palette[0]: 0}

    def lut_of(states):
        lut = np.empty(len(states), dtype=np.uint32)
        for i, state in enumerate(states):
            j = index.get(state)
            if j is None:
                j = index[state] = len(palette)
                palette.append(state)
            lut[i] = j
        return lut

    # The chunk padded with one block of each side neighbour and one layer
    # of air above (walls look at the block above them). Axes [y, z, x].
    blocks = np.zeros((height + 1, 18, 18), dtype=np.uint32)
    for section_y, (states, indices) in sections.items():
        start = (section_y - min_section) * 16
        blocks[start:start + 16, 1:17, 1:17] = lut_of(states)[indices]
    for dx, dz, target, source in _SIDES:
        neighbor = open_neighbor(dx, dz)
        if neighbor is None:
            continue
        for section_y, (states, indices) in _sections(neighbor).items():
            if not min_section <= section_y <= max_section:
                continue
            start = (section_y - min_section) * 16
            column = lut_of(states)[indices[source]]
            rows = slice(start, start + 16)
            blocks[(rows,) + target[1:]] = column

    box = SimpleNamespace(palette=palette, blocks=blocks)
    if not update_shapes(box, block_shapes, more=False):
        return chunk
    palette = box.palette
    blocks = box.blocks

    cache = {}
    for section_y in sections:
        start = (section_y - min_section) * 16
        part = blocks[start:start + 16, 1:17, 1:17]
        used, inverse = np.unique(part, return_inverse=True)
        cache[section_y] = SimpleNamespace(palette=[palette[int(i)].to_tag() for i in used],
                                           indices=inverse.reshape(-1).astype(np.uint16))
    return _ShapedChunk(chunk, cache)


class _ShapedChunk:
    """A chunk with other palettes for drawing; everything else is the chunk's."""

    def __init__(self, chunk, palettes):
        self._chunk = chunk
        self._palette_cache = palettes

    def __getattr__(self, name):
        return getattr(self._chunk, name)
