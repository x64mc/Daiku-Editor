"""Which blocks of the selection an edit touches: the selection's shape
(box, ellipsoid, cylinder, polygon) and part of it (walls, faces, edges, the
inside for Hollow), as ``inside(xs, ys, zs)`` tests on numpy arrays of world
coordinates (see bulk.box_edit_iter). WorldEdit's //walls, //faces,
//outline, //hollow and its ellipsoid / cylinder / polygon selections."""
from __future__ import annotations

import numpy as np

SHAPES = ("box", "ellipsoid", "cylinder", "polygon")
PARTS = ("all", "walls", "faces", "edges")

_AXES = ((1, 0, 0), (0, 1, 0), (0, 0, 1))


def polygon_grid(points, low, high):
    """bool[z, x] over the box's columns: inside the polygon through the
    points' (x, z) (block centres), its edges included."""
    x0, z0 = low[0], low[2]
    width, length = high[0] - x0 + 1, high[2] - z0 + 1
    grid = np.zeros((length, width), dtype=bool)
    if len(points) < 2:
        return grid
    px = np.array([p[0] for p in points], dtype=np.float64)
    pz = np.array([p[2] for p in points], dtype=np.float64)
    xs = np.arange(x0, x0 + width, dtype=np.float64)[None, :]
    zs = np.arange(z0, z0 + length, dtype=np.float64)[:, None]
    if len(points) >= 3:
        inside = np.zeros((length, width), dtype=bool)
        for i in range(len(points)):
            ax, az, bx, bz = px[i - 1], pz[i - 1], px[i], pz[i]
            crosses = (az > zs) != (bz > zs)
            with np.errstate(divide="ignore", invalid="ignore"):
                at_x = ax + (zs - az) * (bx - ax) / (bz - az)
            inside ^= crosses & (xs < at_x)
        grid |= inside
    # The edges themselves (as the Line tool draws them).
    ring = list(points) + ([points[0]] if len(points) >= 3 else [])
    for (ax, _ay, az), (bx, _by, bz) in zip(ring, ring[1:]):
        steps = max(abs(bx - ax), abs(bz - az), 1)
        for i in range(steps + 1):
            gx = int(round(ax + (bx - ax) * i / steps)) - x0
            gz = int(round(az + (bz - az) * i / steps)) - z0
            if 0 <= gx < width and 0 <= gz < length:
                grid[gz, gx] = True
    return grid


def shape_inside(shape, low, high, polygon=()):
    """inside(xs, ys, zs) for the selection's shape (the box's bounds included)."""
    lo = np.array(low)
    hi = np.array(high)

    def in_box(xs, ys, zs):
        return ((xs >= lo[0]) & (xs <= hi[0]) & (ys >= lo[1]) & (ys <= hi[1])
                & (zs >= lo[2]) & (zs <= hi[2]))
    if shape == "ellipsoid" or shape == "cylinder":
        centre = (lo + hi) / 2.0
        radius = (hi - lo) / 2.0 + 0.5

        def inside(xs, ys, zs):
            d = ((xs - centre[0]) / radius[0]) ** 2 + ((zs - centre[2]) / radius[2]) ** 2
            if shape == "ellipsoid":
                d = d + ((ys - centre[1]) / radius[1]) ** 2
            return in_box(xs, ys, zs) & (d <= 1.0 + 1e-9)
        return inside
    if shape == "polygon" and len(polygon) >= 2:
        grid = polygon_grid(polygon, low, high)

        def inside(xs, ys, zs):
            ok = in_box(xs, ys, zs)
            gx = np.clip(xs - lo[0], 0, grid.shape[1] - 1)
            gz = np.clip(zs - lo[2], 0, grid.shape[0] - 1)
            return ok & grid[gz, gx]
        return inside
    return in_box


def part_inside(inside, part):
    """The part of a shape: all of it, its walls (the sides, open at top and
    bottom), faces (the whole skin) or edges (where two faces meet)."""
    if part == "all":
        return inside

    def test(xs, ys, zs):
        here = inside(xs, ys, zs)
        open_axes = []
        for dx, dy, dz in _AXES:
            exposed = (~inside(xs + dx, ys + dy, zs + dz)) | (~inside(xs - dx, ys - dy, zs - dz))
            open_axes.append(np.broadcast_to(exposed, np.broadcast(xs, ys, zs).shape))
        if part == "walls":
            return here & (open_axes[0] | open_axes[2])
        if part == "faces":
            return here & (open_axes[0] | open_axes[1] | open_axes[2])
        count = open_axes[0].astype(np.int8) + open_axes[1] + open_axes[2]
        return here & (count >= 2)
    return test


def core_inside(inside, thickness=1):
    """The inside left after peeling ``thickness`` blocks off every side
    (what //hollow empties)."""
    thickness = max(1, int(thickness))

    def test(xs, ys, zs):
        result = inside(xs, ys, zs)
        for dx, dy, dz in _AXES:
            for k in range(1, thickness + 1):
                result = result & inside(xs + k * dx, ys + k * dy, zs + k * dz) \
                    & inside(xs - k * dx, ys - k * dy, zs - k * dz)
        return result
    return test


def mask_schematic(schematic, inside, air_index):
    """Blocks of the copied box outside ``inside`` become air (palette index
    ``air_index``); the copy's low corner is schematic.origin."""
    height, length, width = schematic.blocks.shape
    ox, oy, oz = schematic.origin
    keep = np.broadcast_to(inside(np.arange(ox, ox + width)[None, None, :], np.arange(oy, oy + height)[:, None, None],
                                  np.arange(oz, oz + length)[None, :, None]), schematic.blocks.shape)
    blocks = np.array(schematic.blocks)
    blocks[~keep] = air_index
    return blocks
