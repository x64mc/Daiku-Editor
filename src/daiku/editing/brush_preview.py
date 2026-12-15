"""The brush as real blocks, for the Brush panel's turnable 3D view: the
shape filled with the pattern, the stamp's own blocks, or a patch of ground
showing what a terrain brush does (a hill for Raise, a dip for Lower...)."""
from __future__ import annotations

import random

import numpy as np

from daiku.editing import brush as brushes
from daiku.editing.schematic import Schematic
from daiku.world.chunk import BlockState

AIR = BlockState("minecraft:air")
GRASS = BlockState("minecraft:grass_block", (("snowy", "false"),))
DIRT = BlockState("minecraft:dirt")
STONE = BlockState("minecraft:stone")
GLASS = BlockState("minecraft:white_stained_glass")
MAX_PREVIEW = 400_000  # blocks drawn at most (a radius-64 ball's shell is about 100 000)


def _grid(points: np.ndarray, states: list) -> Schematic:
    """Schematic from (n, 3) positions and their states (low corner at 0)."""
    if len(points) == 0:
        return Schematic(np.zeros((1, 1, 1), dtype=np.uint32), [AIR])
    points = np.asarray(points, dtype=np.int64)
    low = points.min(axis=0)
    size = points.max(axis=0) - low + 1
    palette, index = [AIR], {}
    ids = np.empty(len(states), dtype=np.uint32)
    for i, state in enumerate(states):
        j = index.get(state)
        if j is None:
            j = index[state] = len(palette)
            palette.append(state)
        ids[i] = j
    blocks = np.zeros((size[1], size[2], size[0]), dtype=np.uint32)
    rel = points - low
    blocks[rel[:, 1], rel[:, 2], rel[:, 0]] = ids
    return Schematic(blocks, palette)


def _pick(pattern, count, fallback, seed=7):
    if pattern is None or not pattern.states:
        return [fallback] * count
    rng = random.Random(seed)
    return [pattern.pick(rng) for _ in range(count)]


def _ground(radius, heights, top, fill):
    """Columns in a disc: heights[iz, ix] blocks tall (0 = none)."""
    points, states = [], []
    r = radius
    for iz in range(2 * r + 1):
        for ix in range(2 * r + 1):
            h = int(heights[iz, ix])
            for y in range(h):
                points.append((ix, y, iz))
                states.append(top if y == h - 1 else fill)
    return points, states


def _disc(radius):
    offsets = np.arange(-radius, radius + 1, dtype=np.float64)
    distance = np.sqrt(offsets[None, :] ** 2 + offsets[:, None] ** 2) / (radius + 0.5)
    return distance


def preview_schematic(mode: str, shape, radius: int, strength: int, pattern=None, stamp=None,
                      own_blocks=True, scatter_kind="trees") -> Schematic:
    """What one dab of the brush looks like, as blocks."""
    r = max(0, int(radius))
    if mode in ("raise", "lower", "smooth", "scatter"):
        r = min(r, brushes.MAX_RADIUS)
        distance = _disc(r)
        inside = distance <= 1.0
        base = 2
        if mode == "raise":
            falloff = np.clip(1.0 - distance ** 2, 0.0, 1.0) ** 1.5
            heights = np.where(inside, base + np.round(strength * falloff), 0)
            return _grid(*_ground(r, heights, GRASS, DIRT))
        if mode == "lower":
            falloff = np.clip(1.0 - distance ** 2, 0.0, 1.0) ** 1.5
            deep = base + strength
            heights = np.where(inside, np.maximum(1, deep - np.round(strength * falloff)), 0)
            return _grid(*_ground(r, heights, GRASS, DIRT))
        heights = np.where(inside, base, 0)
        if mode == "scatter" and scatter_kind == "ores":
            points, states = _ground(r, np.where(inside, 3, 0), STONE, STONE)
            rng = random.Random(3)
            ores = _pick(pattern, len(points), BlockState("minecraft:iron_ore"))
            states = [ore if rng.random() * 100 < strength else state for state, ore in zip(states, ores)]
            return _grid(points, states)
        points, states = _ground(r, heights, GRASS, DIRT)
        if mode == "scatter":
            rng = random.Random(5)
            plant = BlockState("minecraft:short_grass") if scatter_kind == "plants" else \
                BlockState("minecraft:oak_sapling")
            for iz in range(2 * r + 1):
                for ix in range(2 * r + 1):
                    if inside[iz, ix] and rng.random() * 100 < strength:
                        points.append((ix, base, iz))
                        states.append(plant)
        return _grid(points, states)
    if isinstance(shape, brushes.Stamp) or stamp is not None:
        stamp = stamp if stamp is not None else shape
        points = stamp.offsets
        if mode == "fill" and own_blocks:
            states = list(stamp.states)
        else:
            states = _pick(pattern, len(points), GLASS if mode in ("erase", "erode") else STONE)
        return _grid(points[:MAX_PREVIEW], states[:MAX_PREVIEW])
    offsets = np.asarray(brushes._shape_array(shape))
    total = len(offsets)
    offsets = _surface(offsets)[:MAX_PREVIEW]
    if mode in ("erase", "erode"):
        states = [GLASS] * len(offsets)
    else:
        states = _pick(pattern, len(offsets), STONE)
    schematic = _grid(offsets, states)
    schematic.preview_total = total  # the caption counts the whole shape, not just its shell
    return schematic


SURFACE_FROM = 60_000  # bigger shapes are drawn as their outer shell (the inside is never seen)


def _surface(points: np.ndarray) -> np.ndarray:
    """The points with a free side (so a radius-64 ball is drawn whole, not cut off)."""
    if len(points) <= SURFACE_FROM:
        return points
    rel = points - points.min(axis=0)
    grid = np.zeros(tuple(rel.max(axis=0) + 3), dtype=bool)
    grid[rel[:, 0] + 1, rel[:, 1] + 1, rel[:, 2] + 1] = True
    inner = (grid[1:-1, 1:-1, 1:-1] & grid[:-2, 1:-1, 1:-1] & grid[2:, 1:-1, 1:-1]
             & grid[1:-1, :-2, 1:-1] & grid[1:-1, 2:, 1:-1] & grid[1:-1, 1:-1, :-2] & grid[1:-1, 1:-1, 2:])
    return points[~inner[rel[:, 0], rel[:, 1], rel[:, 2]]]
