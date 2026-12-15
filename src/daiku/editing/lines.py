"""Geometry of the Line tool: straight segments and smooth curves through
control points, as block positions, with a thickness and a mirror copy.

Everything here is pure (no world access), so it is cheap to recompute for
the live preview whenever a point moves.
"""
from __future__ import annotations

import math

MAX_BLOCKS = 2_000_000  # a line larger than this is refused (a typo in thickness, say)


def segment(a, b):
    """The blocks of a straight 3D line from a to b, ends included. Each step
    moves one block along the longest axis, so the line has no gaps and no
    doubled blocks (26-connected, like a pixel line drawn in 3D)."""
    ax, ay, az = a
    dx, dy, dz = b[0] - ax, b[1] - ay, b[2] - az
    steps = max(abs(dx), abs(dy), abs(dz))
    if steps == 0:
        return [tuple(a)]
    return [(ax + round(dx * i / steps), ay + round(dy * i / steps), az + round(dz * i / steps))
            for i in range(steps + 1)]


def _catmull_rom(p0, p1, p2, p3, t, alpha=0.5):
    """A point of the centripetal Catmull-Rom curve between p1 and p2: it
    passes through every control point without loops or overshoot at sharp
    turns (the curve a hull line or a road needs)."""
    def knot(ti, pa, pb):
        distance = math.dist(pa, pb)
        return ti + max(distance, 1e-6) ** alpha
    t0 = 0.0
    t1 = knot(t0, p0, p1)
    t2 = knot(t1, p1, p2)
    t3 = knot(t2, p2, p3)
    u = t1 + (t2 - t1) * t

    def lerp(pa, pb, ta, tb):
        if tb - ta < 1e-9:
            return pa
        wa, wb = (tb - u) / (tb - ta), (u - ta) / (tb - ta)
        return tuple(wa * x + wb * y for x, y in zip(pa, pb))
    a1, a2, a3 = lerp(p0, p1, t0, t1), lerp(p1, p2, t1, t2), lerp(p2, p3, t2, t3)
    b1, b2 = lerp(a1, a2, t0, t2), lerp(a2, a3, t1, t3)
    return lerp(b1, b2, t1, t2)


def curve_spans(points, closed=False, per_block=4, lead=None):
    """Samples of the smooth curve through ``points``, one list per span
    (span i runs from point i to the next), about ``per_block`` samples per
    block of length. Needs 3 or more points (2 with a ``lead``: the point
    before the first, on a line this one continues, so it leaves that line's
    end smoothly)."""
    pts = [tuple(float(v) for v in p) for p in points]
    if closed:
        ring = [pts[-1]] + pts + [pts[0], pts[1]]
        spans = len(pts)
    else:
        # The ends are extended straight on, so the curve leaves them smoothly.
        first = (tuple(float(v) for v in lead) if lead is not None
                 else tuple(2 * a - b for a, b in zip(pts[0], pts[1])))
        last = tuple(2 * a - b for a, b in zip(pts[-1], pts[-2]))
        ring = [first] + pts + [last]
        spans = len(pts) - 1
    out = []
    for i in range(spans):
        p0, p1, p2, p3 = ring[i], ring[i + 1], ring[i + 2], ring[i + 3]
        count = max(2, int(math.dist(p1, p2) * per_block) + 1)
        out.append([_catmull_rom(p0, p1, p2, p3, k / count) for k in range(count)])
    return out


def _curved(points, curve, closed, lead):
    """Whether the path is drawn as a curve (3 points, or 2 continuing a line)."""
    return curve and (len(points) >= 3 or (lead is not None and len(points) >= 2 and not closed))


def path_spans(points, curve=False, closed=False, lead=None):
    """Samples along the drawn path, one list per span between two control
    points (span i: point i to the next), about one per block: where a click
    on the line lands between two points."""
    if len(points) < 2:
        return []
    if _curved(points, curve, closed, lead):
        return curve_spans(points, closed, per_block=1, lead=lead)
    pairs = list(zip(points, points[1:]))
    if closed and len(points) > 2:
        pairs.append((points[-1], points[0]))
    spans = []
    for a, b in pairs:
        count = max(2, int(math.dist(a, b)) + 1)
        spans.append([tuple(a[i] + (b[i] - a[i]) * k / count for i in range(3)) for k in range(count)])
    return spans


def curve_samples(points, closed=False, lead=None):
    """Points along a smooth curve through ``points`` (block centres), about
    four per block of length, so no block is skipped when they are joined."""
    pts = [tuple(float(v) for v in p) for p in points]
    if not _curved(pts, True, closed, lead):
        return pts
    out = [sample for span in curve_spans(pts, closed, lead=lead) for sample in span]
    out.append(pts[0] if closed else pts[-1])
    return out


def path_blocks(points, curve=False, closed=False, lead=None):
    """The blocks of the line through the control points (in order, without
    repeats): straight segments between them, or one smooth curve."""
    if not points:
        return []
    if _curved(points, curve, closed, lead):
        samples = [tuple(int(math.floor(c + 0.5)) for c in s) for s in curve_samples(points, closed, lead)]
    else:
        samples = [tuple(p) for p in points] + ([tuple(points[0])] if closed and len(points) > 2 else [])
    out, seen = [], set()
    for a, b in zip(samples, samples[1:] or samples):
        for block in segment(a, b):
            if block not in seen:
                seen.add(block)
                out.append(block)
    return out


def brush_offsets(thickness):
    """The blocks a line of this thickness covers around each of its blocks:
    a ball of that diameter (1 = the line alone)."""
    thickness = max(1, int(thickness))
    if thickness == 1:
        return [(0, 0, 0)]
    low = -(thickness // 2)
    centre = low + (thickness - 1) / 2.0
    limit = (thickness / 2.0) ** 2 + 0.25
    out = []
    for x in range(low, low + thickness):
        for y in range(low, low + thickness):
            for z in range(low, low + thickness):
                if (x - centre) ** 2 + (y - centre) ** 2 + (z - centre) ** 2 <= limit:
                    out.append((x, y, z))
    return out


def mirror_block(block, axis, centre):
    """The block's mirror image across the plane axis = centre (a whole
    number: the plane runs through that block row; .5: between two rows)."""
    out = list(block)
    index = 0 if axis == "x" else 2
    out[index] = int(round(2 * centre - block[index]))
    return tuple(out)


def line_blocks(points, curve=False, closed=False, thickness=1, mirror=None, centre=0.0, limit=MAX_BLOCKS,
                lead=None):
    """Every block the Line tool sets: the path, thickened, plus its mirror
    image (mirror "x" or "z", across ``centre``). Raises ValueError past
    ``limit``."""
    path = path_blocks(points, curve, closed, lead)
    offsets = brush_offsets(thickness)
    if len(path) * len(offsets) > limit * 4:
        raise ValueError(f"the line would set more than {limit:,} blocks")
    blocks = set()
    for x, y, z in path:
        for ox, oy, oz in offsets:
            blocks.add((x + ox, y + oy, z + oz))
    if mirror in ("x", "z"):
        blocks |= {mirror_block(block, mirror, centre) for block in blocks}
    if len(blocks) > limit:
        raise ValueError(f"the line would set {len(blocks):,} blocks (at most {limit:,})")
    return sorted(blocks)


SECTIONS = ("line", "ellipse", "box")
HALVES = ("whole", "lower", "upper")


def _dense_path(points, curve, closed, per_block=8, lead=None):
    """Points along the path, about ``per_block`` per block (block centres
    are the control points' coordinates)."""
    pts = [tuple(float(v) for v in p) for p in points]
    if _curved(pts, curve, closed, lead):
        out = [sample for span in curve_spans(pts, closed, per_block, lead) for sample in span]
        out.append(pts[0] if closed else pts[-1])
        return out
    if len(pts) == 1:
        return pts
    ring = pts + ([pts[0]] if closed and len(pts) > 2 else [])
    out = []
    for a, b in zip(ring, ring[1:]):
        count = max(1, int(math.ceil(math.dist(a, b) * per_block)))
        out += [tuple(a[i] + (b[i] - a[i]) * k / count for i in range(3)) for k in range(count)]
    out.append(ring[-1])
    return out


def _path_frames(samples, closed):
    """(tangent, side, up) unit vectors at each sample: ``side`` is level
    (across the path), ``up`` is the section's up, square to both."""
    import numpy as np
    pts = np.asarray(samples, dtype=np.float64)
    if len(pts) == 1:
        tangent = np.array([[1.0, 0.0, 0.0]])
    else:
        if closed and len(pts) > 2:
            ahead, behind = np.roll(pts, -1, axis=0), np.roll(pts, 1, axis=0)
        else:
            ahead = np.vstack((pts[1:], pts[-1:]))
            behind = np.vstack((pts[:1], pts[:-1]))
        tangent = ahead - behind
        lengths = np.linalg.norm(tangent, axis=1)
        # Repeated points (a doubled click) borrow the nearest real direction.
        good = lengths > 1e-9
        if not good.any():
            tangent[:] = (1.0, 0.0, 0.0)
            lengths[:] = 1.0
        else:
            index = np.arange(len(pts))
            nearest = np.maximum.accumulate(np.where(good, index, -1))
            first = int(np.argmax(good))
            nearest = np.where(nearest < 0, first, nearest)
            tangent, lengths = tangent[nearest], lengths[nearest]
        tangent = tangent / lengths[:, None]
    side = np.cross(tangent, np.array([0.0, 1.0, 0.0]))
    norm = np.linalg.norm(side, axis=1)
    vertical = norm < 1e-3
    side[vertical] = (1.0, 0.0, 0.0)
    norm[vertical] = 1.0
    side /= norm[:, None]
    up = np.cross(side, tangent)
    up /= np.linalg.norm(up, axis=1)[:, None]
    return pts, tangent, side, up


class Cancelled(Exception):
    """A sweep stopped because a newer one replaced it (see sweep_blocks' cancel)."""


def sweep_blocks(points, curve=False, closed=False, section="ellipse", width=5, height=5, hollow=0,
                 half="whole", end_scale=100, mirror=None, centre=0.0, limit=MAX_BLOCKS, cancel=None,
                 start_scale=100, anchor="centre", lead=None):
    """The blocks of a cross-section (an ellipse or a box ``width`` x
    ``height`` blocks) swept along the line, for hulls and fuselages. The
    section stands square to the path, its width level. ``hollow`` keeps a
    shell that thick (the ends closed), ``half`` keeps the section's lower or
    upper half (a hull open on top), ``start_scale`` / ``end_scale`` (percent)
    size the section at the first and the last point (straight in between).

    ``anchor`` says where the points are on the section: "centre" (its
    middle), "bottom" (the section stands on the points: a click on the ground
    puts the hull on the ground) or "top" (it hangs from them: sunk in).
    ``cancel`` (a threading.Event) stops a sweep that is no longer wanted:
    Cancelled is raised."""
    import numpy as np

    from daiku.editing.brush import _erode
    samples = _dense_path(points, curve, closed, lead=lead)
    pts, tangent, side, up = _path_frames(samples, closed)
    if lead is not None and len(pts) > 1 and not closed:
        # The first section square to the line this one continues, not to its own first step.
        ahead = pts[1] - np.asarray(lead, dtype=np.float64)
        length = np.linalg.norm(ahead)
        if length > 1e-9:
            tangent[0] = ahead / length
            s0 = np.cross(tangent[0], (0.0, 1.0, 0.0))
            if np.linalg.norm(s0) > 1e-3:
                side[0] = s0 / np.linalg.norm(s0)
                up[0] = np.cross(side[0], tangent[0])
                up[0] /= np.linalg.norm(up[0])
    # Half sizes just inside width / 2, so an odd width covers exactly that many blocks.
    a, b = max(0.0, width / 2.0 - 0.01), max(0.0, height / 2.0 - 0.01)
    steps = np.linspace(0.0, 1.0, len(pts))
    first = max(0, start_scale) / 100.0
    scale = first + (max(0, end_scale) / 100.0 - first) * steps
    if anchor in ("bottom", "top"):
        # Whole blocks from the middle to the section's lowest (or highest) row there.
        rows = np.floor(b * scale + 0.01)
        low_rows = np.zeros_like(rows) if half == "upper" else rows
        high_rows = np.zeros_like(rows) if half == "lower" else rows
        shift = low_rows if anchor == "bottom" else -high_rows
        pts = pts + up * shift[:, None]
    # Grid points over the section, grown by a block: each grid point names
    # the cell it falls in, and that cell is kept if its centre is inside
    # the section of a nearby sample (so a width-1 sweep stays one block thin).
    reach = max(a, b) * max(1.0, float(scale.max())) + 0.75
    step = 0.45
    k = int(math.ceil(reach / step))
    grid = np.arange(-k, k + 1) * step
    gu, gv = np.meshgrid(grid, grid, indexing="ij")
    gu, gv = gu.ravel(), gv.ravel()
    estimate = len(pts) * len(gu)
    if estimate > 400_000_000:
        raise ValueError("the sweep is too large (narrow it or shorten the line)")
    full_parts, kept_parts = [], []
    batch = max(1, 800_000 // len(gu))
    origin = np.floor(pts[0] + 0.5).astype(np.int64)
    bias = 1 << 20  # cells as one int64 key each (offsets from the first point), for a fast unique

    def keys(cells):
        rel = cells - origin + bias
        return np.unique((rel[:, 0] << 42) | (rel[:, 1] << 21) | rel[:, 2])

    def cells_of(key_array):
        rel = np.stack((key_array >> 42, (key_array >> 21) & ((1 << 21) - 1), key_array & ((1 << 21) - 1)), axis=1)
        return rel - bias + origin

    for start in range(0, len(pts), batch):
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        sl = slice(start, start + batch)
        sa, sb = a * scale[sl][:, None], b * scale[sl][:, None]
        near = (np.abs(gu)[None] <= sa + 0.75) & (np.abs(gv)[None] <= sb + 0.75)
        p, t, s, u = pts[sl][:, None, :], tangent[sl][:, None, :], side[sl][:, None, :], up[sl][:, None, :]
        world = p + gu[None, :, None] * s + gv[None, :, None] * u
        cells = np.floor(world + 0.5).astype(np.int64)
        # The cell centre in this sample's frame.
        offset = cells - p
        along = np.abs(np.einsum("nmk,nmk->nm", offset, np.broadcast_to(t, offset.shape)))
        cu = np.einsum("nmk,nmk->nm", offset, np.broadcast_to(s, offset.shape))
        cv = np.einsum("nmk,nmk->nm", offset, np.broadcast_to(u, offset.shape))
        with np.errstate(divide="ignore", invalid="ignore"):
            if section == "box":
                inside = (np.abs(cu) <= sa + 1e-9) & (np.abs(cv) <= sb + 1e-9)
            else:
                inside = (np.where(sa > 0, (cu / sa) ** 2, np.where(np.abs(cu) < 1e-9, 0.0, np.inf))
                          + np.where(sb > 0, (cv / sb) ** 2, np.where(np.abs(cv) < 1e-9, 0.0, np.inf))) <= 1.0
        inside &= near & (along <= 0.3)
        full_parts.append(keys(cells[inside]))
        if half != "whole":
            keep = inside & ((cv <= 1e-9) if half == "lower" else (cv >= -1e-9))
            kept_parts.append(keys(cells[keep]))
    full = cells_of(np.unique(np.concatenate(full_parts)))
    kept = full if half == "whole" else cells_of(np.unique(np.concatenate(kept_parts)))
    if hollow > 0 and len(full):
        low = full.min(axis=0)
        shape = full.max(axis=0) - low + 1
        if int(np.prod(shape)) > 200_000_000:
            raise ValueError("the sweep is too large to hollow")
        solid = np.zeros(shape, dtype=bool)
        solid[tuple((full - low).T)] = True
        core = solid
        for _ in range(int(hollow)):
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            core = _erode(core)
            if not core.any():
                break
        local = kept - low
        kept = kept[~core[tuple(local.T)]]
    blocks = {tuple(int(v) for v in row) for row in kept}
    if mirror in ("x", "z"):
        blocks |= {mirror_block(block, mirror, centre) for block in blocks}
    if len(blocks) > limit:
        raise ValueError(f"the sweep would set {len(blocks):,} blocks (at most {limit:,})")
    return sorted(blocks)
