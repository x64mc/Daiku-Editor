"""Scatter Objects: place your own schematics (trees, ruins, rocks...) at
random spots on the ground of a selection, each turned at random.

plan_scatter only decides where things go (so the editor can show the
layout first); the editor then pastes each placement with paste_iter.
"""
from __future__ import annotations

from dataclasses import dataclass

from daiku.editing import brush as brushes
from daiku.editing.patterns import FLUID_NAMES
from daiku.editing.schematic import transform
from daiku.editing.terrain import check_size, column_tops


@dataclass(frozen=True)
class Placement:
    index: int            # which object of the list
    turns: int            # quarter turns counter-clockwise seen from above (0-3)
    mirror: bool          # mirrored east-west before turning
    origin: tuple         # (x, y, z) of the turned object's low corner


def turned_size(size, turns):
    width, height, length = size
    return (length, height, width) if turns % 2 else (width, height, length)


def variant(schematic, turns, mirror):
    """The object as it will be placed (rotate/mirror only reorder blocks:
    no copy of the block array)."""
    result = schematic
    if mirror:
        result = transform(result, "mirror_x")
    for _ in range(turns % 4):
        result = transform(result, "rotate")
    return result


def ground_tops(session, low, high):
    """{(x, z): y} of the ground (terrain or water) of each column."""
    check_size(low, high)
    return column_tops(session, low, high,
                       lambda s: s.name in FLUID_NAMES or brushes.is_terrain(s))


def plan_scatter(session, low, high, sizes, count, spacing, rng, turn=True, mirror=False,
                 sink=0, avoid_water=True, tops=None):
    """Up to ``count`` placements, kept ``spacing`` blocks apart and wholly
    inside the selection's columns. ``sizes``: (w, h, l) of each object.
    The bottom layer of an object goes ``sink`` blocks into the ground."""
    if not sizes:
        return []
    if tops is None:
        tops = ground_tops(session, low, high)
    if not tops:
        return []
    columns = list(tops)
    placed = []   # (x0, z0, x1, z1) footprints, inclusive
    plans = []
    attempts = max(50, count * 40)
    for _ in range(attempts):
        if len(plans) >= count:
            break
        index = rng.randrange(len(sizes))
        turns = rng.randrange(4) if turn else 0
        flip = bool(mirror and rng.random() < 0.5)
        width, height, length = turned_size(sizes[index], turns)
        if width > high[0] - low[0] + 1 or length > high[2] - low[2] + 1:
            continue
        cx, cz = columns[rng.randrange(len(columns))]
        x0 = min(max(cx - width // 2, low[0]), high[0] - width + 1)
        z0 = min(max(cz - length // 2, low[2]), high[2] - length + 1)
        x1, z1 = x0 + width - 1, z0 + length - 1
        if any(not (x1 + spacing < a or x0 > c + spacing or z1 + spacing < b or z0 > d + spacing)
               for a, b, c, d in placed):
            continue
        centre = (x0 + width // 2, z0 + length // 2)
        y = tops.get(centre)
        if y is None:
            continue
        if avoid_water:
            state = session.get(centre[0], y, centre[1])
            if state is None or state.name in FLUID_NAMES:
                continue
        base = y + 1 - sink
        if base < session.min_y or base + height - 1 > session.max_y:
            continue
        placed.append((x0, z0, x1, z1))
        plans.append(Placement(index, turns, flip, (x0, base, z0)))
    return plans
