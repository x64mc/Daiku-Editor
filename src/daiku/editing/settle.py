"""After an edit: the neighbour-dependent states around it, worked out again.

A world of 1.13 or newer stores a stair's corner shape and which sides a
fence, pane or wall joins. The game works them out again only when a
neighbour changes (Block.updateShape), so blocks written by the editor keep
whatever they were given: two stairs set side by side stay straight until
something next to them is broken in the game. This does that update at once,
for the blocks changed and the ring around them, with the same rules used
for old worlds (editing.shapes).

Old (pre-1.13) worlds do not store these states, and their blocks are given
them when they are drawn and copied, so they need none of this.
"""
from __future__ import annotations

from types import SimpleNamespace

import numpy as np

from daiku.editing.shapes import (_DOUBLE_PLANTS, _MUSHROOM_BLOCKS, _PLANT_OF, _SNOWY_BLOCKS, _kind,
                                   complete_pairs, is_paired, tripwire_attached, update_shapes)
from daiku.world.chunk import BlockState

AIR = BlockState("minecraft:air")
_MARGIN = 2  # blocks read around a chunk column: the ring updated and what it sees
_MORE = frozenset({"minecraft:redstone_wire", "minecraft:note_block", "minecraft:tripwire",
                   "minecraft:chorus_plant", "minecraft:vine", "minecraft:pale_hanging_moss",
                   "minecraft:pointed_dripstone", "minecraft:scaffolding"}) | _SNOWY_BLOCKS | _MUSHROOM_BLOCKS


def is_shaped(name: str) -> bool:
    """Blocks whose state the update may change."""
    return (_kind(name) is not None or name.endswith(("_stairs", "_door", "_fence_gate", "_leaves", "_bed"))
            or name in _MORE or name in _DOUBLE_PLANTS or name in _PLANT_OF or is_paired(name))


def changed_columns(change) -> dict:
    """{(chunk_x, chunk_z): [low_y, high_y]} of the blocks an undo record changed."""
    columns: dict = {}

    def add(chunk_x, chunk_z, y0, y1):
        span = columns.get((chunk_x, chunk_z))
        if span is None:
            columns[(chunk_x, chunk_z)] = [y0, y1]
        else:
            span[0], span[1] = min(span[0], y0), max(span[1], y1)

    def walk(item):
        if hasattr(item, "parts"):
            for part in item.parts:
                walk(part)
        elif hasattr(item, "sections"):  # BulkChanges
            for chunk_x, chunk_z, section_y, *_rest in item.sections:
                add(chunk_x, chunk_z, section_y * 16, section_y * 16 + 15)
        elif isinstance(item, list):
            for entry in item:
                if (isinstance(entry, tuple) and len(entry) == 3 and isinstance(entry[0], tuple)
                        and len(entry[0]) == 3):
                    x, y, z = entry[0]
                    add(x >> 4, z >> 4, y, y)
    walk(change)
    return columns


def settle_iter(session, columns, block_shapes, y_range, pairs_only=False):
    """Work the shapes out again around each changed chunk column, writing
    through ``session`` (an EditSession, so the changes can join the edit's
    undo step). Yields (done, total); returns the number of blocks changed.
    ``pairs_only`` (an old world, whose shapes are worked out when drawn)
    only gives lone door, bed and tall plant halves their other half, and
    hooks up tripwire (stored in the data value there)."""
    relevant: dict = {}
    test = is_paired if pairs_only else is_shaped

    def section_has_shaped(chunk_x, chunk_z, section_y):
        key = (chunk_x, chunk_z, section_y)
        found = relevant.get(key)
        if found is None:
            chunk = session._chunk(chunk_x * 16, chunk_z * 16)
            section = chunk.read_section(section_y) if chunk is not None else None
            found = relevant[key] = section is not None and any(test(s.name) for s in section[1])
        return found

    changed = 0
    total = len(columns)
    for done, ((chunk_x, chunk_z), (low_y, high_y)) in enumerate(sorted(columns.items()), 1):
        y0, y1 = max(low_y - 2, y_range[0]), min(high_y + 2, y_range[1])
        if any(section_has_shaped(chunk_x + dx, chunk_z + dz, sy)
               for dx in (-1, 0, 1) for dz in (-1, 0, 1) for sy in range(y0 >> 4, (y1 >> 4) + 1)):
            changed += _settle_box(session, (chunk_x * 16 - _MARGIN, y0, chunk_z * 16 - _MARGIN),
                                   (chunk_x * 16 + 15 + _MARGIN, y1, chunk_z * 16 + 15 + _MARGIN),
                                   (max(low_y - 1, y_range[0]), min(high_y + 1, y_range[1])), block_shapes,
                                   pairs_only)
        if done % 8 == 0 or done == total:
            yield done, total
    # Old worlds too: there a tripwire's "attached" is stored in its data
    # value (it is not worked out when drawn, unlike the string's sides).
    changed += _settle_tripwire(session, columns, y_range)
    return changed


_TRIPWIRE = ("minecraft:tripwire_hook", "minecraft:tripwire")


def _settle_tripwire(session, columns, y_range):
    """Tripwire lines run up to 41 blocks, past the boxes above: the hooks
    and string in and next to the changed columns are worked out on the
    world itself, writing the whole line (in whichever chunk it lies)."""
    cells = []
    seen = set()
    for (chunk_x, chunk_z), (low_y, high_y) in columns.items():
        y0, y1 = max(low_y - 1, y_range[0]), min(high_y + 1, y_range[1])
        for cx in (chunk_x - 1, chunk_x, chunk_x + 1):
            for cz in (chunk_z - 1, chunk_z, chunk_z + 1):
                chunk = session._chunk(cx * 16, cz * 16)
                if chunk is None:
                    continue
                for section_y in range(y0 >> 4, (y1 >> 4) + 1):
                    if (cx, cz, section_y) in seen:
                        continue
                    seen.add((cx, cz, section_y))
                    section = chunk.read_section(section_y)
                    if section is None:
                        continue
                    indices, states = section
                    wanted = [i for i, state in enumerate(states) if state.name in _TRIPWIRE]
                    if not wanted:
                        continue
                    for y, z, x in zip(*np.nonzero(np.isin(indices, wanted))):
                        cells.append((cx * 16 + int(x), section_y * 16 + int(y), cz * 16 + int(z)))
    if not cells:
        return 0
    changed = 0
    for (x, y, z), state in tripwire_attached(session.get, cells).items():
        changed += session.set(x, y, z, state)
    return changed


def _settle_box(session, low, high, write_y, block_shapes, pairs_only=False):
    width, height, length = (high[i] - low[i] + 1 for i in range(3))
    blocks = np.zeros((height, length, width), dtype=np.uint32)
    palette, index = [AIR], {AIR: 0}
    for chunk_z in range(low[2] >> 4, (high[2] >> 4) + 1):
        for chunk_x in range(low[0] >> 4, (high[0] >> 4) + 1):
            chunk = session._chunk(chunk_x * 16, chunk_z * 16)
            if chunk is None:
                continue
            x0, x1 = max(low[0], chunk_x * 16), min(high[0], chunk_x * 16 + 15)
            z0, z1 = max(low[2], chunk_z * 16), min(high[2], chunk_z * 16 + 15)
            for section_y in range(low[1] >> 4, (high[1] >> 4) + 1):
                section = chunk.read_section(section_y)
                if section is None:
                    continue
                indices, states = section
                for state in states:
                    if state not in index:
                        index[state] = len(palette)
                        palette.append(state)
                lut = np.array([index[state] for state in states], dtype=np.uint32)
                y0, y1 = max(low[1], section_y * 16), min(high[1], section_y * 16 + 15)
                blocks[y0 - low[1]:y1 - low[1] + 1, z0 - low[2]:z1 - low[2] + 1, x0 - low[0]:x1 - low[0] + 1] = \
                    lut[indices[y0 - section_y * 16:y1 - section_y * 16 + 1,
                                z0 - chunk_z * 16:z1 - chunk_z * 16 + 1,
                                x0 - chunk_x * 16:x1 - chunk_x * 16 + 1]]
    box = SimpleNamespace(palette=palette, blocks=blocks)
    before = blocks.copy()
    # The other halves first, so the shapes see the whole door or bed.
    changed = complete_pairs(box)
    if not pairs_only:
        changed += update_shapes(box, block_shapes, chests=False)
    if not changed:
        return 0
    # Written back: the chunk column and the ring of one around it; the
    # outer ring was read only so that ring sees its neighbours.
    inner = (slice(write_y[0] - low[1], write_y[1] - low[1] + 1),
             slice(_MARGIN - 1, length - _MARGIN + 1), slice(_MARGIN - 1, width - _MARGIN + 1))
    now = box.blocks
    diff = np.zeros(now.shape, dtype=bool)
    diff[inner] = now[inner] != before[inner]
    changed = 0
    for y, z, x in zip(*np.nonzero(diff)):
        changed += session.set(low[0] + int(x), low[1] + int(y), low[2] + int(z), box.palette[int(now[y, z, x])])
    return changed
