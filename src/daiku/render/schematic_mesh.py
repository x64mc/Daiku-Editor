"""Quads for a copied region (paste preview and copy-panel thumbnails).

Only faces next to air or see-through blocks are emitted, textured with the
block's faces; plants (cross models) become two crossed quads. Coordinates
are relative to the schematic's low corner.
"""

from __future__ import annotations

import time

import numpy as np

from daiku.render.chunk_mesh import is_see_through

MAX_FACES = 600_000
MAX_PREVIEW_VOLUME = 24_000_000

# Face corners in image order: top-left, top-right, bottom-right, bottom-left.
_FACES = (
    ("top", (0, 1, 0), 1.0, ((0, 1, 0), (1, 1, 0), (1, 1, 1), (0, 1, 1))),
    ("bottom", (0, -1, 0), 0.5, ((0, 0, 1), (1, 0, 1), (1, 0, 0), (0, 0, 0))),
    ("north", (0, 0, -1), 0.8, ((1, 1, 0), (0, 1, 0), (0, 0, 0), (1, 0, 0))),
    ("south", (0, 0, 1), 0.8, ((0, 1, 1), (1, 1, 1), (1, 0, 1), (0, 0, 1))),
    ("west", (-1, 0, 0), 0.6, ((0, 1, 0), (0, 1, 1), (0, 0, 1), (0, 0, 0))),
    ("east", (1, 0, 0), 0.6, ((1, 1, 1), (1, 1, 0), (1, 0, 0), (1, 0, 1))),
)
_CROSS = (((0, 1, 0), (1, 1, 1), (1, 0, 1), (0, 0, 0)), ((1, 1, 0), (0, 1, 1), (0, 0, 1), (1, 0, 0)))
_AIR = frozenset({"minecraft:air", "minecraft:cave_air", "minecraft:void_air", "minecraft:structure_void"})


_last_pause = [0.0]


def _pause():
    """Runs on a worker thread: every ~15 ms of work, step aside for 3 ms so
    the window keeps drawing smoothly (one Python thread runs at a time; a
    busy worker otherwise slows every frame of the editor)."""
    now = time.perf_counter()
    if now - _last_pause[0] > 0.015:
        time.sleep(0.003)
        _last_pause[0] = time.perf_counter()


# Neighbour offsets (dx, dy, dz) in block_models' direction order.
_MODEL_DIRECTIONS = ((1, 0, 0), (-1, 0, 0), (0, 0, 1), (0, 0, -1), (0, 1, 0), (0, -1, 0))


def schematic_quads(schematic, face_info, is_cross, fallback_color, model_info=None):
    """(textured, plain): interleaved float32 [x y z u v r g b] rows, 4 per
    quad; plain rows are blocks without a texture (drawn with colour only).
    None when the region has too many faces. face_info(name, face) -> (uv region, rgb) or
    None; is_cross(name) -> bool; fallback_color(name) -> rgb 0..255;
    model_info(state) -> (StateQuads, tint rgb 0..1) for blocks drawn from
    their game model (fences, stairs, slabs...), or None."""
    if schematic.volume > MAX_PREVIEW_VOLUME:
        return None  # building it would need gigabytes; the box outline is drawn instead
    palette = schematic.palette
    count = len(palette)
    present = np.bincount(schematic.blocks.reshape(-1), minlength=count) > 0
    air = np.array([state.name in _AIR for state in palette])
    models = [None] * count
    if model_info is not None:
        for i in np.flatnonzero(present & ~air):
            models[i] = model_info(palette[i])
            if i % 64 == 0:
                _pause()
    modelled = np.array([m is not None for m in models])
    cross = np.array([is_cross(state.name) for state in palette]) & ~air & ~modelled
    clear = np.array([is_see_through(state.name.partition(":")[2]) or state.name.endswith("_leaves")
                      for state in palette])
    ids = schematic.blocks.astype(np.int32)  # half the work space of int64 for big copies
    solid = ~air[ids] & ~cross[ids] & ~modelled[ids]
    occluding = solid & ~clear[ids]
    padded_ids = np.pad(ids, 1, constant_values=-1)
    padded_occ = np.pad(occluding, 1, constant_values=False)
    height, length, width = ids.shape
    rows = []
    faces_total = 0
    for face, (dx, dy, dz), shade, corners in _FACES:
        neighbor_occ = padded_occ[1 + dy:1 + dy + height, 1 + dz:1 + dz + length, 1 + dx:1 + dx + width]
        neighbor_ids = padded_ids[1 + dy:1 + dy + height, 1 + dz:1 + dz + length, 1 + dx:1 + dx + width]
        exposed = solid & ~neighbor_occ & ~(clear[ids] & (neighbor_ids == ids))
        ys, zs, xs = np.nonzero(exposed)
        if not ys.size:
            continue
        faces_total += ys.size
        if faces_total > MAX_FACES:
            return None
        rows.append(_quads(xs, ys, zs, ids[ys, zs, xs], corners, shade, face, palette, count,
                           face_info, fallback_color))
    ys, zs, xs = np.nonzero(cross[ids])
    if ys.size:
        for corners in _CROSS:
            rows.append(_quads(xs, ys, zs, ids[ys, zs, xs], corners, 1.0, "south", palette, count,
                               face_info, fallback_color))
    # Every modelled block's position, grouped by palette index in one sort
    # (searching the whole box once per state took seconds for big palettes).
    flat = np.flatnonzero(modelled[ids].reshape(-1))
    flat = flat[np.argsort(ids.reshape(-1)[flat], kind="stable")]
    flat_ids = ids.reshape(-1)[flat]
    starts = np.searchsorted(flat_ids, np.arange(count))
    ends = np.searchsorted(flat_ids, np.arange(count), side="right")
    for index in np.nonzero(modelled)[0]:
        _pause()
        quads, tint = models[index]
        if not len(quads) or starts[index] == ends[index]:
            continue
        ys, zs, xs = np.unravel_index(flat[starts[index]:ends[index]], ids.shape)
        faces_total += ys.size * len(quads)
        if faces_total > MAX_FACES:
            return None
        # All quads of this state at all its blocks at once: (quad, block).
        hidden = np.zeros((7, ys.size), dtype=bool)  # row 6: faces that are never culled
        for d, (dx, dy, dz) in enumerate(_MODEL_DIRECTIONS):
            hidden[d] = padded_occ[1 + ys + dy, 1 + zs + dz, 1 + xs + dx]
        cull = np.where(quads.cull >= 0, quads.cull, 6).astype(np.int64)
        quad_index, block_index = np.nonzero(~hidden[cull])
        if not quad_index.size:
            continue
        origins = np.column_stack((xs, ys, zs)).astype(np.float32)
        base = np.array(fallback_color(palette[index].name), dtype=np.float32) / 255.0
        colors = np.where(quads.tinted[:, None], np.asarray(tint, dtype=np.float32)[None, :],
                          np.where(quads.textured[:, None], np.float32(1.0), base[None, :]))
        colors = (colors * quads.shade[:, None]).astype(np.float32)
        out = np.empty((quad_index.size, 4, 8), dtype=np.float32)
        out[:, :, 0:3] = origins[block_index][:, None, :] + quads.positions[quad_index]
        out[:, :, 3:5] = quads.uvs[quad_index]
        out[:, :, 5:8] = colors[quad_index][:, None, :]
        with_texture = quads.textured[quad_index]
        rows.append((out[with_texture].reshape(-1, 8), out[~with_texture].reshape(-1, 8)))
    textured = [r[0] for r in rows]
    plain = [r[1] for r in rows]
    empty = np.zeros((0, 8), dtype=np.float32)
    return (np.concatenate(textured) if textured else empty,
            np.concatenate(plain) if plain else empty)


def _quads(xs, ys, zs, block_ids, corners, shade, face, palette, count, face_info, fallback_color):
    regions = np.zeros((count, 4), dtype=np.float32)
    textured = np.ones(count, dtype=bool)
    colors = np.zeros((count, 3), dtype=np.float32)
    for i in np.unique(block_ids):  # only the blocks on these faces, not the whole palette
        state = palette[i]
        info = face_info(state.name, face)
        if info is None:
            textured[i] = False
            colors[i] = [c / 255.0 for c in fallback_color(state.name)]
        else:
            regions[i] = info[0]
            colors[i] = info[1]
    region = regions[block_ids]
    color = colors[block_ids] * shade
    n = xs.size
    out = np.empty((n, 4, 8), dtype=np.float32)
    uv_corners = ((0, 3), (2, 3), (2, 1), (0, 1))  # (u index, v index) into region
    for k, (cx, cy, cz) in enumerate(corners):
        out[:, k, 0] = xs + cx
        out[:, k, 1] = ys + cy
        out[:, k, 2] = zs + cz
        out[:, k, 3] = region[:, uv_corners[k][0]]
        out[:, k, 4] = region[:, uv_corners[k][1]]
        out[:, k, 5:8] = color
    with_texture = textured[block_ids]
    return out[with_texture].reshape(-1, 8), out[~with_texture].reshape(-1, 8)
