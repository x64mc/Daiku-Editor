"""The Line tool: straight lines and smooth curves through points clicked in
the world (a deck line, a hull's curve, a road), with a thickness and a
mirror copy across a centre line. A mixin of PygameEditor.

Clicks add control points; a point can be dragged (Shift: up and down) or
nudged from the panel. Nothing reaches the world until Draw Line (Enter),
which is one Undo step.
"""
from __future__ import annotations

import math

import numpy as np
import pygame
from OpenGL.GL import (GL_BLEND, GL_DEPTH_TEST, GL_FLOAT, GL_LINE_LOOP, GL_LINE_STRIP, GL_LINES,
                       GL_ONE_MINUS_SRC_ALPHA, GL_QUADS, GL_SRC_ALPHA, GL_TEXTURE_2D, GL_VERTEX_ARRAY,
                       glBegin, glBlendFunc, glColor4f, glDepthMask, glDisable, glDisableClientState,
                       glDrawArrays, glEnable, glEnableClientState, glEnd, glLineWidth, glVertex3f,
                       glVertexPointer, GL_FALSE, GL_TRUE)
from OpenGL.GLU import gluProject

from daiku.editing import lines
from daiku.editing.session import EditSession
from daiku.world.chunk import BlockState

YELLOW = (244, 239, 0)
WHITE = (237, 237, 237)
MUTED = (155, 155, 155)
LINK = (177, 177, 255)
ERROR = (255, 140, 100)
AIR = ("minecraft:air", "minecraft:cave_air", "minecraft:void_air")
PREVIEW_LIMIT = 150_000  # more blocks than this are drawn as their outline only
NUDGES = (("−X", 0, -1), ("+X", 0, 1), ("−Y", 1, -1), ("+Y", 1, 1), ("−Z", 2, -1), ("+Z", 2, 1))
_FACES = (  # (neighbour offset, the face's four corners in a unit cube)
    ((1, 0, 0), ((1, 0, 0), (1, 1, 0), (1, 1, 1), (1, 0, 1))),
    ((-1, 0, 0), ((0, 0, 0), (0, 0, 1), (0, 1, 1), (0, 1, 0))),
    ((0, 1, 0), ((0, 1, 0), (0, 1, 1), (1, 1, 1), (1, 1, 0))),
    ((0, -1, 0), ((0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1))),
    ((0, 0, 1), ((0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1))),
    ((0, 0, -1), ((0, 0, 0), (0, 1, 0), (1, 1, 0), (1, 0, 0))),
)


def exposed_quads(blocks):
    """Vertices (float32, n*4 x 3) of the faces of ``blocks`` that touch no
    other block of the set: the outer skin, so a thick line stays cheap."""
    if not len(blocks):
        return np.zeros((0, 3), dtype=np.float32)
    arr = np.asarray(blocks, dtype=np.int64)
    low = arr.min(axis=0) - 1
    shifted = arr - low
    dims = shifted.max(axis=0) + 2
    keys = (shifted[:, 0] * dims[1] + shifted[:, 1]) * dims[2] + shifted[:, 2]
    present = np.sort(keys)
    out = []
    for (dx, dy, dz), corners in _FACES:
        nkeys = ((shifted[:, 0] + dx) * dims[1] + shifted[:, 1] + dy) * dims[2] + shifted[:, 2] + dz
        pos = np.searchsorted(present, nkeys)
        pos[pos >= len(present)] = 0
        visible = arr[present[pos] != nkeys]
        if not len(visible):
            continue
        quad = np.asarray(corners, dtype=np.float32)
        out.append((visible[:, None, :].astype(np.float32) + quad[None, :, :]).reshape(-1, 3))
    return np.concatenate(out) if out else np.zeros((0, 3), dtype=np.float32)


class LinePointsChange:
    """Points added, moved or deleted: a step of Undo / Redo of its own (it
    changes no blocks, as a selection change)."""
    __slots__ = ("before", "after")

    def __init__(self, before, after):
        self.before, self.after = before, after


class LineToolMixin:
    """Editor methods of the Line tool (see the module docstring)."""

    # ---- undo of the points ----

    def _line_snapshot(self):
        return (tuple(self.line_points), self.line_selected, self.line_lead)

    def _line_record(self, before):
        """One Undo step from ``before`` (a snapshot) to the points now."""
        after = self._line_snapshot()
        if (after[0], after[2]) != (before[0], before[2]):
            self.undo_stack.append(LinePointsChange(before, after))
            self.redo_stack.clear()

    def _line_restore(self, change, undo):
        points, selected, lead = change.before if undo else change.after
        self.line_lead = lead
        self.line_points = list(points)
        self.line_selected = selected if selected is None or selected < len(points) else None
        self.line_drag = None
        if self.active_tool != "line" and self.active_tool != "paste":
            self._set_tool("line")
        count = len(points)
        self.status = (("Undo: " if undo else "Redo: ") + "line points · "
                       + (f"{count} point{'s' if count != 1 else ''}" if count else "none"))

    def _init_line_tool(self):
        self.line_points = []
        self.line_selected = None
        self.line_drag = None  # {"index", "shift"} while a point is dragged
        self.line_pending = None  # a press on the line between points, until it drags or ends
        self.line_hover = None  # what a press would grab (see _line_hover_at)
        self.line_curve = False
        self.line_closed = False
        self.line_thickness = 1
        # Sweep: a cross-section carried along the line (lines.SECTIONS; "line" = no sweep).
        self.line_section = "line"
        self.line_width = 9
        self.line_height = 5
        self.line_hollow = 0  # shell thickness; 0 = solid
        self.line_half = "whole"  # lines.HALVES: keep the section's lower or upper half
        self.line_end_scale = 100  # percent: the section at the last point
        self.line_start_scale = 100  # percent: the section at the first point
        # Where the points are on the section (lines.sweep_blocks' anchor): "bottom"
        # stands a hull on the ground that was clicked, instead of half sunk in it.
        self.line_anchor = "bottom"
        self.line_lead = None  # the point before the first, on the line this one continues
        self.line_job = None  # (key, cancel event, result list) of the sweep being worked out
        self.line_busy = False  # the preview is the centre line until the sweep is ready
        self.line_adv_open = False  # the Details dialog (a big view of the section)
        self.line_adv_wheel = []
        self.line_adv_section = (None, None)  # (params, cells) of the section the dialog shows
        self.line_mirror = None  # None, "x" or "z"
        self.line_mirror_centre = 0.0
        self.line_only_air = False
        self.line_on_face = True  # a click puts the point in the air before the face
        self.line_block = BlockState("minecraft:stone")
        self.recent_blocks.setdefault("line", [])
        self.line_preview_key = None
        self.line_preview_base = []  # the line's blocks without the Symmetry images
        self.line_preview = (None, np.zeros((0, 3), dtype=np.float32), "")  # (blocks, quads, error)

    # ---- the line ----

    def _line_sweeping(self):
        return self.line_section != "line"

    def _line_params(self):
        sweep = ((self.line_section, self.line_width, self.line_height, self.line_hollow, self.line_half,
                  self.line_end_scale, self.line_start_scale, self.line_anchor)
                 if self._line_sweeping() else None)
        # While a point is dragged a sweep previews as its centre line (a big
        # sweep takes a moment to build); it is built when the point lands.
        dragging = self.line_drag is not None and sweep is not None
        return (tuple(self.line_points), self.line_curve, self.line_closed, self.line_thickness,
                self.line_mirror, self.line_mirror_centre, self.symmetry, tuple(self.symmetry_centre),
                self.line_lead, None if dragging else sweep)

    def _line_show(self, blocks, busy=False):
        self.line_preview_base = blocks
        blocks = self._symmetry_positions(blocks)  # with the Symmetry mode's images
        quads = exposed_quads(blocks) if len(blocks) <= PREVIEW_LIMIT else np.zeros((0, 3), np.float32)
        self.line_preview = (blocks, quads, "")
        self.line_busy = busy

    def _line_blocks(self):
        """(blocks, preview quads, error) for the current points, cached.
        A sweep is worked out on a thread of its own (a big one takes
        seconds): until it is ready the preview is its centre line and
        line_busy is set, and the screen never waits for it."""
        key = self._line_params()
        if key != self.line_preview_key:
            self.line_preview_key = key
            self._line_cancel_job()
            sweep = key[-1]
            if not self.line_points:
                self.line_preview = ([], np.zeros((0, 3), dtype=np.float32), "")
                self.line_busy = False
            else:
                try:
                    centre = lines.line_blocks(self.line_points, self.line_curve, self.line_closed,
                                               1 if self._line_sweeping() else self.line_thickness,
                                               self.line_mirror, self.line_mirror_centre, lead=self.line_lead)
                    self._line_show(centre, busy=sweep is not None)
                    if sweep is not None:
                        self._line_start_job(key, sweep)
                except ValueError as problem:
                    self.line_preview = (None, np.zeros((0, 3), dtype=np.float32), str(problem))
                    self.line_busy = False
        self._line_collect_job()
        return self.line_preview

    def _line_start_job(self, key, sweep):
        import threading
        section, width, height, hollow, half, end_scale, start_scale, anchor = sweep
        points, curve, closed = list(self.line_points), self.line_curve, self.line_closed
        mirror, centre, lead = self.line_mirror, self.line_mirror_centre, self.line_lead
        cancel, result = threading.Event(), []

        def work():
            try:
                result.append(("ok", lines.sweep_blocks(points, curve, closed, section, width, height, hollow,
                                                        half, end_scale, mirror, centre, cancel=cancel,
                                                        start_scale=start_scale, anchor=anchor, lead=lead)))
            except lines.Cancelled:
                result.append(("cancelled", None))
            except ValueError as problem:
                result.append(("error", str(problem)))
            except Exception as problem:  # never leave the preview waiting for ever
                result.append(("error", f"{type(problem).__name__}: {problem}"))
        self.line_job = (key, cancel, result)
        # A daemon thread: closing the editor never waits for a sweep.
        threading.Thread(target=work, name="line-sweep", daemon=True).start()

    def _line_cancel_job(self):
        if self.line_job is not None:
            self.line_job[1].set()
            self.line_job = None

    def _line_collect_job(self):
        job = self.line_job
        if job is None or not job[2]:
            return
        self.line_job = None
        key, _cancel, result = job
        kind, value = result[0]
        if key != self.line_preview_key or kind == "cancelled":
            return
        if kind == "ok":
            self._line_show(value)
        else:
            self.line_preview = (None, np.zeros((0, 3), dtype=np.float32), value)
            self.line_busy = False

    def _line_wait_job(self) -> bool:
        """Draw Line needs the finished sweep: wait for it (Esc gives up)."""
        import time
        job = self.line_job
        if job is None:
            return True

        def wait():
            while not job[2]:
                time.sleep(0.01)
                yield 0, 1
            return True
        if self._run_with_progress("Shaping the sweep...", wait(), cancel=True) is None:
            return False
        self._line_collect_job()
        return not self.line_busy

    def _line_target(self, pos):
        return self._aim_point(pos, select_air=self.line_on_face)

    def _line_point_at(self, pos):
        """The index of the control point drawn under the cursor, or None."""
        best, best_d = None, 14.0
        for i, point in enumerate(self.line_points):
            screen = self._line_screen(point)
            if screen is None:
                continue
            d = math.dist(screen, pos)
            if d < best_d:
                best, best_d = i, d
        return best

    def _line_screen(self, point):
        if self.scene_projection is None:
            return None
        x, y, depth = gluProject(point[0] + 0.5, point[1] + 0.5, point[2] + 0.5, self.scene_modelview,
                                 self.scene_projection, self.scene_viewport)
        if not 0.0 < depth < 1.0:
            return None  # behind the camera
        return x, self.size[1] - y

    # ---- mouse ----

    def _line_project(self, samples):
        """Screen positions (n, 2) of world points, NaN where behind the camera."""
        pts = np.asarray(samples, dtype=np.float64).reshape(-1, 3)
        if self.scene_projection is None or not len(pts):
            return np.full((len(pts), 2), np.nan)
        homogeneous = np.column_stack((pts + 0.5, np.ones(len(pts))))
        # glGetDoublev's column-major arrays read as transposes: row vectors work.
        clip = (homogeneous @ np.asarray(self.scene_modelview, dtype=np.float64).reshape(4, 4)
                @ np.asarray(self.scene_projection, dtype=np.float64).reshape(4, 4))
        vx, vy, vw, vh = (float(v) for v in self.scene_viewport)
        out = np.full((len(pts), 2), np.nan)
        front = clip[:, 3] > 1e-6
        ndc = clip[front, :2] / clip[front, 3:4]
        out[front, 0] = vx + (ndc[:, 0] + 1.0) * 0.5 * vw
        out[front, 1] = self.size[1] - (vy + (ndc[:, 1] + 1.0) * 0.5 * vh)
        return out

    def _line_span_at(self, pos, reach=10.0):
        """(span, block) of the drawn line under the cursor between two control
        points: span i runs from point i to the next."""
        best, best_d = None, reach
        for span, samples in enumerate(lines.path_spans(self.line_points, self.line_curve,
                                                        self.line_closed, self.line_lead)):
            screen = self._line_project(samples)
            d = np.hypot(screen[:, 0] - pos[0], screen[:, 1] - pos[1])
            if not np.isfinite(d).any():
                continue
            k = int(np.nanargmin(d))
            if d[k] < best_d:
                best_d = float(d[k])
                best = (span, tuple(int(math.floor(c + 0.5)) for c in samples[k]))
        return best

    # ---- the selected point's X / Y / Z arrows ----

    AXIS_RGB = ((1.0, 0.45, 0.45), (0.45, 0.95, 0.45), (0.5, 0.65, 1.0))

    def _line_handle_frame(self):
        """(centre, length) of the selected point's axis arrows, or None."""
        if (self.top_view or self.line_selected is None or self.line_selected >= len(self.line_points)
                or self.scene_projection is None):
            return None
        centre = tuple(c + 0.5 for c in self.line_points[self.line_selected])
        eye = self._screen_ray((self.size[0] / 2, self.size[1] / 2))[0]
        return centre, max(1.6, min(14.0, math.dist(eye, centre) * 0.14))  # about the same size on screen

    def _line_axis_at(self, pos):
        """The axis (0, 1, 2) whose arrow is under the cursor, or None."""
        frame = self._line_handle_frame()
        if frame is None:
            return None
        centre, length = frame
        mouse = np.asarray(pos, dtype=np.float64)
        best, best_d = None, 9.0
        for axis in range(3):
            tip = list(centre)
            tip[axis] += length
            a, b = self._line_project(np.asarray([centre, tip]) - 0.5)
            if not (np.isfinite(a).all() and np.isfinite(b).all()):
                continue
            ab = b - a
            span = float(ab @ ab)
            if span < 36:
                continue  # end-on: the arrow is a dot, use another one
            # From a third of the way out: the point's own box stays a point to drag.
            t = max(0.3, min(1.05, float((mouse - a) @ ab) / span))
            d = float(np.hypot(*(mouse - (a + t * ab))))
            if d < best_d:
                best, best_d = axis, d
        return best

    def _line_axis_param(self, pos, centre, axis):
        """How far along ``axis`` from ``centre`` the cursor ray passes closest."""
        origin, direction = self._screen_ray(pos)
        v = np.asarray(direction, dtype=np.float64)
        w0 = np.asarray(centre, dtype=np.float64) - np.asarray(origin, dtype=np.float64)
        b, c = v[axis], float(v @ v)
        d, e = w0[axis], float(v @ w0)
        denom = c - b * b
        if abs(denom) < 1e-6:
            return None  # looking straight down the axis
        return (b * e - c * d) / denom

    def _draw_line_axes(self):
        frame = self._line_handle_frame()
        if frame is None:
            return
        centre, length = frame
        drag = self.line_drag or {}
        hover = self.line_hover if not drag else None
        for axis in range(3):
            active = drag.get("axis") == axis or hover == ("axis", axis)
            if drag and drag.get("axis") not in (None, axis):
                continue  # while one arrow drags, only it shows
            glLineWidth(5.0 if active else 2.5)
            r, g, b = self.AXIS_RGB[axis]
            glColor4f(min(1.0, r + 0.3) if active else r, min(1.0, g + 0.3) if active else g,
                      min(1.0, b + 0.3) if active else b, 1.0)
            tip = list(centre)
            tip[axis] += length
            others = [k for k in range(3) if k != axis]
            glBegin(GL_LINES)
            glVertex3f(*centre)
            glVertex3f(*tip)
            for k in others:  # the arrowhead
                for side in (1, -1):
                    end = list(tip)
                    end[axis] -= length * 0.22
                    end[k] += side * length * 0.1
                    glVertex3f(*tip)
                    glVertex3f(*end)
            glEnd()

    def _draw_line_axes_2d(self):
        if self.active_tool != "line":
            return
        frame = self._line_handle_frame()
        if frame is None:
            return
        centre, length = frame
        drag = self.line_drag or {}
        for axis, name in enumerate("XYZ"):
            if drag and drag.get("axis") not in (None, axis):
                continue
            tip = list(centre)
            tip[axis] += length * 1.18
            screen = self._line_screen([c - 0.5 for c in tip])
            if screen is not None:
                colour = tuple(int(c * 255) for c in self.AXIS_RGB[axis])
                self._text(name, screen[0], screen[1] - 8, colour, 13, True, "center")

    def _line_hover_at(self, pos):
        """What a press at pos would grab: ("axis", i), ("point", i), ("span", i, block) or None."""
        if not self.line_points:
            return None
        axis = self._line_axis_at(pos)
        if axis is not None:
            return ("axis", axis)
        index = self._line_point_at(pos)
        if index is not None:
            return ("point", index)
        found = self._line_span_at(pos)
        return ("span",) + found if found else None

    def _line_mouse_down(self, pos):
        axis = self._line_axis_at(pos)
        frame = self._line_handle_frame()
        if axis is not None and frame is not None:
            s0 = self._line_axis_param(pos, frame[0], axis)
            if s0 is not None:
                index = self.line_selected
                self.line_drag = {"index": index, "axis": axis, "centre": frame[0], "s0": s0,
                                  "start": self.line_points[index], "shift": False, "before": self._line_snapshot()}
                self.status = f"Point {index + 1}: drag along {'XYZ'[axis]} only"
                return
        index = self._line_point_at(pos)
        shift = bool(pygame.key.get_mods() & pygame.KMOD_SHIFT)
        if index is not None:
            self.line_selected = index
            self.line_drag = {"index": index, "shift": shift, "before": self._line_snapshot()}
            self.status = (f"Point {index + 1}: drag to move it" +
                           (" up and down" if shift else " (Shift+drag: up and down)"))
            return
        span = None if shift else self._line_span_at(pos)
        if span is not None:
            # On the line between two points: holding and dragging bends it
            # there (a new point is put in and follows the mouse); a click
            # without moving adds a point as anywhere else.
            self.line_pending = {"pos": pos, "span": span[0], "block": span[1]}
            self.status = "Hold and drag to bend the line here · release to add a point"
            return
        self._line_add_point(pos, shift)

    def _line_add_point(self, pos, shift, target=None):
        """A new point under the cursor, or at ``target`` (the air block at
        the reticle while the right mouse is held)."""
        if target is None:
            target = self._line_target(pos)
        if target is None:
            self.status = "Aim at a block to put a point there"
            return
        target = tuple(int(v) for v in target)
        before = self._line_snapshot()
        if self.line_selected is not None and shift and self.line_selected < len(self.line_points) - 1:
            self.line_points.insert(self.line_selected + 1, target)  # Shift+click: between two points
            self.line_selected += 1
        else:
            self.line_points.append(target)
            self.line_selected = len(self.line_points) - 1
        if len(self.line_points) == 1 and self.line_mirror:
            self._line_centre_on_point()
        self._line_record(before)
        count = len(self.line_points)
        self.status = (f"Point {self.line_selected + 1} at {target[0]}, {target[1]}, {target[2]} · "
                       f"{count} point{'s' if count != 1 else ''} · Enter draws the line")

    def _line_mouse_move(self, pos):
        pending = self.line_pending
        if pending is not None and self.line_drag is None:
            if math.dist(pos, pending["pos"]) <= 5:
                return
            # Dragged: a new point on the line, between the span's two points.
            self.line_pending = None
            before = self._line_snapshot()
            index = pending["span"] + 1
            self.line_points.insert(index, pending["block"])
            self.line_selected = index
            self.line_drag = {"index": index, "shift": bool(pygame.key.get_mods() & pygame.KMOD_SHIFT),
                              "before": before}
        drag = self.line_drag
        if drag is None or drag["index"] >= len(self.line_points):
            return
        point = self.line_points[drag["index"]]
        if "axis" in drag:
            s = self._line_axis_param(pos, drag["centre"], drag["axis"])
            if s is None or abs(s - drag["s0"]) > 4096:
                return
            new = list(drag["start"])
            new[drag["axis"]] += int(round(s - drag["s0"]))
            new = tuple(new)
            if new != point:
                self.line_points[drag["index"]] = new
                moved = new[drag["axis"]] - drag["start"][drag["axis"]]
                self.status = (f"Point {drag['index'] + 1} at {new[0]}, {new[1]}, {new[2]} "
                               f"({'XYZ'[drag['axis']]} {moved:+d})")
            return
        origin, direction = self._screen_ray(pos)
        if self.top_view:
            new = (math.floor(origin[0]), point[1], math.floor(origin[2]))
        elif drag["shift"]:
            # Up and down: the vertical plane through the point, facing the camera.
            nx, nz = direction[0], direction[2]
            length = math.hypot(nx, nz)
            if length < 1e-4:
                return
            nx, nz = nx / length, nz / length
            denom = direction[0] * nx + direction[2] * nz
            if abs(denom) < 1e-4:
                return
            t = ((point[0] + 0.5 - origin[0]) * nx + (point[2] + 0.5 - origin[2]) * nz) / denom
            if not 0 < t < 2048:
                return
            new = (point[0], math.floor(origin[1] + direction[1] * t), point[2])
        else:
            # Across: the level the point is at, under the cursor.
            if abs(direction[1]) < 1e-4:
                return
            t = (point[1] + 0.5 - origin[1]) / direction[1]
            if not 0 < t < 2048:
                return
            new = (math.floor(origin[0] + direction[0] * t), point[1], math.floor(origin[2] + direction[2] * t))
        if new != point:
            self.line_points[drag["index"]] = new
            self.status = f"Point {drag['index'] + 1} at {new[0]}, {new[1]}, {new[2]}"

    def _line_mouse_up(self, pos=None):
        pending, self.line_pending = self.line_pending, None
        if pending is not None and pos is not None:
            self._line_add_point(pos, False)  # a click on the line, not a drag
        drag, self.line_drag = self.line_drag, None
        if drag is not None and "before" in drag:
            self._line_record(drag["before"])
            count = len(self.line_points)
            self.status = (f"Point {drag['index'] + 1} of {count} moved · Ctrl+Z undoes it"
                           if drag["index"] < count else self.status)

    # ---- panel actions ----

    def _line_set_curve(self, curve):
        self.line_curve = curve
        self.status = ("Curve: one smooth line through all the points (3 or more)" if curve
                       else "Straight: a straight line from each point to the next")

    def _line_toggle_closed(self):
        self.line_closed = not self.line_closed
        self.status = "Closed: the last point joins the first" if self.line_closed else "Open line"

    def _line_set_thickness(self, value):
        self.line_thickness = max(1, min(15, int(value)))
        self.status = f"Line thickness: {self.line_thickness} block{'s' if self.line_thickness > 1 else ''}"

    def _line_set_mirror(self, axis):
        self.line_mirror = axis
        if axis and self.line_points:
            self._line_centre_on_point()
        self.status = ("Mirror off" if axis is None else
                       f"Mirror across {axis.upper()} = {self.line_mirror_centre:g} (the other half of the hull)")

    def _line_centre_on_point(self):
        """The mirror's centre line through the selected point (or the first)."""
        index = self.line_selected if self.line_selected is not None else 0
        if not self.line_points or self.line_mirror is None:
            return
        point = self.line_points[min(index, len(self.line_points) - 1)]
        self.line_mirror_centre = float(point[0] if self.line_mirror == "x" else point[2])
        self.status = f"Mirror centre: {self.line_mirror.upper()} = {self.line_mirror_centre:g}"

    def _line_shift_centre(self, step):
        self.line_mirror_centre += step
        self.status = (f"Mirror centre: {(self.line_mirror or 'x').upper()} = {self.line_mirror_centre:g}"
                       + (" (between two blocks: an even width)" if self.line_mirror_centre % 1 else ""))

    def _line_nudge(self, axis, step):
        if self.line_selected is None or self.line_selected >= len(self.line_points):
            self.status = "Click a point first"
            return
        before = self._line_snapshot()
        point = list(self.line_points[self.line_selected])
        point[axis] += step
        self.line_points[self.line_selected] = tuple(point)
        self._line_record(before)
        self.status = f"Point {self.line_selected + 1} at {point[0]}, {point[1]}, {point[2]}"

    def _line_delete_point(self):
        if not self.line_points:
            self.status = "No points"
            return
        index = self.line_selected if self.line_selected is not None else len(self.line_points) - 1
        index = min(index, len(self.line_points) - 1)
        before = self._line_snapshot()
        del self.line_points[index]
        if index == 0:
            self.line_lead = None  # the joint to the last line went with its point
        self.line_selected = min(index, len(self.line_points) - 1) if self.line_points else None
        self._line_record(before)
        self.status = f"Point {index + 1} deleted · {len(self.line_points)} left"

    def _line_clear(self):
        before = self._line_snapshot()
        self.line_points.clear()
        self.line_lead = None
        self.line_selected = None
        self.line_drag = None
        self._line_record(before)
        self.status = "Line cleared · Ctrl+Z brings the points back · click in the world to start a new one"

    def _line_continue(self):
        """A new line from this one's end, leaving it in the same direction and,
        for a sweep, at the size it ends with: pieces join without a step."""
        if len(self.line_points) < 2:
            self.status = "Put two points or more first: the next line goes on from the last one"
            return
        before = self._line_snapshot()
        if self.line_curve:
            samples = lines.curve_samples(self.line_points, False, self.line_lead)
            lead = samples[-2] if len(samples) >= 2 else self.line_points[-2]
        else:
            lead = self.line_points[-2]
        end = self.line_points[-1]
        self.line_lead = tuple(float(v) for v in lead)
        self.line_points = [end]
        self.line_selected = 0
        self.line_closed = False
        if self._line_sweeping():
            # Both sizes are percent of Width / Height: the new piece starts as the last one ended.
            self.line_start_scale = self.line_end_scale
        self._line_record(before)
        self.status = ("Continuing from the last point: click the next points · Enter draws"
                       + (f" · the section starts at {self.line_start_scale}%" if self._line_sweeping() else ""))

    def _line_select_point(self, step):
        if not self.line_points:
            return
        index = 0 if self.line_selected is None else (self.line_selected + step) % len(self.line_points)
        self.line_selected = index
        p = self.line_points[index]
        self.status = f"Point {index + 1} of {len(self.line_points)}: {p[0]}, {p[1]}, {p[2]}"

    def _line_key(self, key) -> bool:
        """Keys of the Line tool; True if used."""
        if key in (pygame.K_RETURN, pygame.K_KP_ENTER):
            self._line_draw()
        elif key in (pygame.K_BACKSPACE, pygame.K_DELETE):
            self._line_delete_point()
        elif key == pygame.K_ESCAPE and self.line_points:
            self._line_clear()
        elif key in (pygame.K_PAGEUP, pygame.K_PAGEDOWN):
            self._line_select_point(1 if key == pygame.K_PAGEDOWN else -1)
        else:
            return False
        return True

    def _line_draw(self):
        if not self.world:
            return
        if not self.line_points:
            self.status = "Click in the world to put the line's points first"
            return
        self._line_blocks()
        if not self._line_wait_job():
            self.status = "Not drawn: the sweep was still being worked out"
            return
        blocks, _quads, error = self.line_preview
        if blocks is None:
            self.status = f"Not drawn: {error}"
            return
        state = self.line_block
        only_air = self.line_only_air
        session = EditSession(self.world, self.dimension, self._edit_chunks)
        # Symmetry images take the mirrored block (stairs face the other way).
        states = {pos: state for pos in self.line_preview_base}
        if self.symmetry:
            for pos in self.line_preview_base:
                for image, kinds in self._symmetry_images(pos):
                    states.setdefault(image, self._mirrored_state(state, kinds))

        def run():
            total = len(blocks)
            for i, (x, y, z) in enumerate(blocks):
                block_state = states.get((x, y, z), state)
                if only_air:
                    current = session.get(x, y, z)
                    if current is None or current.name not in AIR:
                        continue
                session.set(x, y, z, block_state)
                if i % 4096 == 0:
                    yield i, total
            return True
        if len(blocks) > 50_000:
            self._run_with_progress("Drawing the line...", run())
        else:
            for _ in run():
                pass
        changed = session.changes()
        self._save_edited_chunks(session.take_touched())
        if changed:
            self.undo_stack.append(self._settled(changed))
            self.redo_stack.clear()
            self.status = (f"Line drawn: {len(changed):,} blocks of {self._block_label(state)} · "
                           f"Ctrl+Z to undo · the points stay for another try")
        else:
            self.status = "The line changed nothing (outside the world, or only into air was on)"

    # ---- panel ----

    def _line_panel_height(self):
        dummy = lambda *a, **k: None  # noqa: E731
        return self._line_layout(0, 0, dummy, dummy, dummy, [], []) + 6

    def _line_hint_count(self):
        return 1 if self._line_sweeping() else 3

    LINE_SECTION_LABELS = {"line": "Line", "ellipse": "Ellipse", "box": "Box"}
    LINE_HALF_LABELS = {"whole": "Whole", "lower": "Lower", "upper": "Upper"}
    # Where the section sits on the points ("air": Air aim puts the points in the air).
    LINE_PLACES = (("bottom", "On top"), ("centre", "Centred"), ("top", "Sunk in"), ("air", "In air"))
    SWEEP_LIMITS = {"line_width": (1, 96), "line_height": (1, 96), "line_hollow": (0, 16),
                    "line_end_scale": (0, 300), "line_start_scale": (0, 300)}

    def _line_place(self):
        return "air" if self.air_aim and not self.top_view else self.line_anchor

    def _line_set_place(self, place):
        if place == "air":
            self.air_aim = True
            self.line_anchor = "centre"
            self.status = (f"In air: a click puts the point {self.tool_distance} blocks in front of the camera "
                           f"(Ctrl+wheel: distance · Q: off)")
            return
        self.air_aim = False
        self.line_anchor = place
        self.status = {"bottom": "On top: the section stands on the blocks the points are on",
                       "centre": "Centred: the points are the middle of the section",
                       "top": "Sunk in: the section hangs below the points (its top at the points)"}[place]

    def _line_set_section(self, section):
        self.line_section = section
        self.status = ("Line: blocks along the path, Thickness thick" if section == "line" else
                       f"Sweep: a {section} section carried along the line (hulls, fuselages)")

    def _line_set_sweep(self, name, value):
        if name in self.SWEEP_LIMITS:
            low, high = self.SWEEP_LIMITS[name]
            value = max(low, min(high, int(value)))
        setattr(self, name, value)
        self.status = {
            "line_width": f"Sweep width: {self.line_width} blocks (level, across the line)",
            "line_height": f"Sweep height: {self.line_height} blocks",
            "line_hollow": (f"Hollow sweep: a shell {self.line_hollow} blocks thick" if self.line_hollow
                            else "Solid sweep"),
            "line_end_scale": f"The section at the last point: {self.line_end_scale}% of Width and Height",
            "line_start_scale": f"The section at the first point: {self.line_start_scale}% of Width and Height",
            "line_half": {"whole": "The whole section", "lower": "The lower half of the section (an open hull)",
                          "upper": "The upper half of the section"}[self.line_half],
        }[name]

    def _line_tool_controls(self, x, y, button, label, field, controls):
        self.panel_wheel_rows = []
        self._line_layout(x, y, button, label, field, controls, self.panel_wheel_rows)
        return controls

    def _line_sweep_summary(self):
        half = {"whole": "the whole section", "lower": "its lower half", "upper": "its upper half"}[self.line_half]
        return f"Size {self.line_start_scale}% → {self.line_end_scale}% · {half}"

    def _line_layout(self, x, y, button, label, field, controls, wheel):
        """Builds the Line panel's controls; -> the y below the last one."""
        label("Block:", y + 36)
        button("Pick from World", (x + 178, y + 32, 110, 20), lambda: self._arm_click("pick"),
               active=self.pick_armed == "pick")
        rect = (x + 12, y + 54, 276, 64)
        controls.append((rect, lambda: self._click_block_button("line", rect),
                         lambda: self._draw_block_button("line", rect)))
        button("Straight", (x + 12, y + 128, 88, 26), lambda: self._line_set_curve(False), active=not self.line_curve)
        button("Curve", (x + 104, y + 128, 88, 26), lambda: self._line_set_curve(True), active=self.line_curve)
        closed = (x + 202, y + 130, 90, 22)
        controls.append((closed, self._line_toggle_closed,
                         lambda: self._draw_checkbox("Closed", closed, self.line_closed)))
        label("Section:", y + 166)
        for i, section in enumerate(lines.SECTIONS):
            button(self.LINE_SECTION_LABELS[section], (x + 70 + i * 74, y + 162, 70, 24),
                   (lambda s=section: self._line_set_section(s)), active=self.line_section == section)
        ty = y + 194
        if not self._line_sweeping():
            label("Thickness", ty + 5)
            self._number_row(controls, wheel, field, "num_line_thickness", (x + 92, ty, 196, 26),
                             self.line_thickness, 1, 15, self._line_set_thickness)
            ty += 34
        else:
            for name, text in (("line_width", "Width"), ("line_height", "Height")):
                label(text, ty + 5)
                low, high = self.SWEEP_LIMITS[name]
                self._number_row(controls, wheel, field, "num_" + name, (x + 92, ty, 196, 26),
                                 getattr(self, name), low, high, (lambda v, n=name: self._line_set_sweep(n, v)))
                ty += 32
            hollow = (x + 12, ty + 3, 136, 22)
            controls.append((hollow, lambda: self._line_set_sweep("line_hollow", 0 if self.line_hollow else 1),
                             lambda: self._draw_checkbox(
                                 "Hollow" if self.line_hollow <= 1 else f"Hollow ({self.line_hollow})",
                                 hollow, bool(self.line_hollow))))
            button("Details…", (x + 154, ty, 134, 28), self._open_line_adv, active=self.line_adv_open)
            ty += 34
            summary = self._line_sweep_summary()
            controls.append(((0, 0, 0, 0), None, lambda t=ty: self._text(summary, x + 12, t, MUTED, 11)))
            ty += 20
            label("Place:", ty + 5)
            for i, (place, text) in enumerate(self.LINE_PLACES):
                button(text, (x + 62 + i * 57, ty, 55, 24), (lambda p=place: self._line_set_place(p)),
                       active=self._line_place() == place)
            ty += 32
        label("Mirror:", ty + 4)
        for i, (text, axis) in enumerate((("Off", None), ("Across X", "x"), ("Across Z", "z"))):
            button(text, (x + 70 + i * 74, ty, 70, 24), (lambda a=axis: self._line_set_mirror(a)),
                   active=self.line_mirror == axis)
        ty += 32
        if self.line_mirror:
            label(f"Centre {self.line_mirror.upper()} = {self.line_mirror_centre:g}", ty + 4)
            button("−½", (x + 150, ty, 40, 24), lambda: self._line_shift_centre(-0.5))
            button("+½", (x + 194, ty, 40, 24), lambda: self._line_shift_centre(0.5))
            button("Point", (x + 238, ty, 50, 24), self._line_centre_on_point)
        else:
            controls.append(((0, 0, 0, 0), None, lambda t=ty: self._text(
                "Mirror draws the other side too (hulls)", x + 12, t + 4, MUTED, 11)))
        ty += 32
        only_air = (x + 12, ty, 276, 22)
        controls.append((only_air, self._line_toggle_only_air,
                         lambda: self._draw_checkbox("Only into air (keep blocks)", only_air, self.line_only_air)))
        on_face = (x + 12, ty + 24, 276, 22)
        controls.append((on_face, self._line_toggle_on_face,
                         lambda: self._draw_checkbox("Points go in front of the face", on_face, self.line_on_face)))
        ty += 56
        count = len(self.line_points)
        if self.line_selected is not None and self.line_selected < count:
            p = self.line_points[self.line_selected]
            text = f"Point {self.line_selected + 1} of {count}:  {p[0]}, {p[1]}, {p[2]}"
        else:
            text = f"{count} points" if count else "No points yet: click in the world"
        controls.append(((0, 0, 0, 0), None, lambda t=ty: self._text(text, x + 12, t, YELLOW, 12)))
        if count:
            button("◀", (x + 236, ty - 4, 24, 20), lambda: self._line_select_point(-1))
            button("▶", (x + 264, ty - 4, 24, 20), lambda: self._line_select_point(1))
        ty += 20
        for i, (name, axis, step) in enumerate(NUDGES):
            button(name, (x + 12 + i * 46, ty, 42, 24), (lambda a=axis, s=step: self._line_nudge(a, s)))
        ty += 32
        button("Delete Point", (x + 12, ty, 89, 26), self._line_delete_point)
        button("Continue", (x + 105, ty, 90, 26), self._line_continue)
        button("Clear All", (x + 199, ty, 89, 26), self._line_clear)
        ty += 34

        def info(t=ty):
            blocks, _quads, error = self._line_blocks()
            if self.line_busy:
                self._text("Working out the sweep…", x + 12, t, LINK, 11)
            else:
                self._text(error or (f"{len(blocks):,} blocks" if blocks else ""), x + 12, t,
                           ERROR if error else MUTED, 11)
        controls.append(((0, 0, 0, 0), None, info))
        ty += 18
        button("Draw Line  (Enter)", (x + 12, ty, 276, 32), self._line_draw, big=True)
        ty += 42
        hints = ("Click: add a point · drag a point or its arrows: move it",
                 "Drag the line between points: bend it there",
                 "Continue: a new line on from the end, joined smoothly")
        # F1 lists every key.
        for i, line in enumerate(hints[:self._line_hint_count()]):
            controls.append(((0, 0, 0, 0), None,
                             lambda t=line, hy=ty + i * 18: self._text(t, x + 12, hy, MUTED, 11)))
        return ty + self._line_hint_count() * 18

    # ---- the Details dialog ----

    def _open_line_adv(self):
        if not self._line_sweeping():
            self._line_set_section("ellipse")
        self._unfocus_field()
        self.line_adv_open = True
        self.status = "Sweep details: sliders or typed numbers · the view shows the section as it will be drawn"

    def _close_line_adv(self):
        self._unfocus_field()
        self.line_adv_open = False
        self.slider_drag = None
        self.status = "Sweep settings applied"

    def _line_adv_rect(self):
        w, h = self.size
        dw, dh = min(940, w - 60), min(600, h - 110)
        return (int((w - dw) / 2), int(max(48, (h - dh) / 2)), int(dw), int(dh))

    def _line_section_cells(self):
        """The section's blocks [(across, up)] as a straight line draws them
        (the point at 0, 0), with the shell, the half and the place applied."""
        params = (self.line_section, self.line_width, self.line_height, self.line_hollow, self.line_half,
                  self.line_anchor)
        if self.line_adv_section[0] == params:
            return self.line_adv_section[1]
        a, b = max(0.0, self.line_width / 2.0 - 0.01), max(0.0, self.line_height / 2.0 - 0.01)
        rows = math.floor(b + 0.01)
        shift = 0
        if self.line_anchor == "bottom" and self.line_half != "upper":
            shift = rows
        elif self.line_anchor == "top" and self.line_half != "lower":
            shift = -rows
        ru, rv = int(math.ceil(a)) + 1, int(math.ceil(b)) + 1
        u, v = np.meshgrid(np.arange(-ru, ru + 1), np.arange(-rv, rv + 1), indexing="ij")
        if self.line_section == "box":
            full = (np.abs(u) <= a + 1e-9) & (np.abs(v) <= b + 1e-9)
        else:
            with np.errstate(divide="ignore", invalid="ignore"):
                full = (np.where(a > 0, (u / max(a, 1e-9)) ** 2, np.where(u == 0, 0.0, np.inf))
                        + np.where(b > 0, (v / max(b, 1e-9)) ** 2, np.where(v == 0, 0.0, np.inf))) <= 1.0
        kept = full.copy()
        if self.line_half == "lower":
            kept &= v <= 0
        elif self.line_half == "upper":
            kept &= v >= 0
        if self.line_hollow > 0:
            core = full
            for _ in range(int(self.line_hollow)):  # a long sweep's middle: four neighbours in the section
                padded = np.pad(core, 1)
                core = (padded[1:-1, 1:-1] & padded[2:, 1:-1] & padded[:-2, 1:-1]
                        & padded[1:-1, 2:] & padded[1:-1, :-2])
            kept &= ~core
        cells = [(int(cu), int(cv) + shift) for cu, cv in zip(u[kept], v[kept])]
        self.line_adv_section = (params, cells)
        return cells

    def _draw_line_section_view(self, rect):
        x, y, w, h = rect
        self._rect(x, y, w, h, (12, 14, 18), border=(70, 70, 70))
        cells = self._line_section_cells()
        if not cells:
            return
        us = [c[0] for c in cells] + [0]
        vs = [c[1] for c in cells] + [0, -1]
        low_u, high_u, low_v, high_v = min(us), max(us), min(vs), max(vs)
        size = max(2.0, min(28.0, (w - 40) / (high_u - low_u + 1), (h - 60) / (high_v - low_v + 1)))
        ox = x + w / 2 - (low_u + high_u + 1) * size / 2
        oy = y + h / 2 + (low_v + high_v + 1) * size / 2

        def cell_rect(cu, cv):
            return ox + cu * size, oy - (cv + 1) * size

        if self.line_on_face and self._line_place() != "air":
            # The block that was clicked: the point is in the air in front of it.
            gx, gy = cell_rect(low_u, -1)
            self._rect(gx, gy, (high_u - low_u + 1) * size, size, (70, 52, 34))
            self._text("the ground you click", x + 10, gy + size + 4, (150, 120, 90), 11)
        rows = {}
        for cu, cv in cells:
            rows.setdefault(cv, []).append(cu)
        colour = (110, 170, 230)
        whole = size >= 8  # big cells one by one (the blocks show), small ones a row at a time
        for cv, us_row in rows.items():
            us_row.sort()
            start = prev = us_row[0]
            for cu in us_row[1:] + [None]:
                if cu is not None and cu == prev + 1 and not whole:
                    prev = cu
                    continue
                rx, ry = cell_rect(start, cv)
                self._rect(rx, ry, (prev - start + 1) * size - (1 if size > 5 else 0),
                           size - (1 if size > 5 else 0), colour)
                if cu is not None:
                    start = prev = cu
        px, py = cell_rect(0, 0)
        self._rect(px, py, size, size, (0, 0, 0, 0), border=YELLOW, width=2)
        self._text("□ = the point", x + w - 10, y + 8, YELLOW, 11, False, "right")
        self._text(f"{self.line_width} × {self.line_height}", x + 10, y + 8, WHITE, 12, True)

    def _draw_line_taper(self, rect):
        """The section's size along the line, from the first point to the last."""
        x, y, w, h = rect
        self._rect(x, y, w, h, (12, 14, 18), border=(70, 70, 70))
        top = max(self.line_start_scale, self.line_end_scale, 100)
        columns = 48
        mid = y + h / 2
        for i in range(columns):
            t = (i + 0.5) / columns
            scale = self.line_start_scale + (self.line_end_scale - self.line_start_scale) * t
            bar = (h - 24) * scale / top
            self._rect(x + 8 + i * (w - 16) / columns, mid - bar / 2, (w - 16) / columns + 0.5, bar, (110, 170, 230))
        self._text(f"{self.line_start_scale}%", x + 8, y + h - 16, WHITE, 11)
        self._text(f"{self.line_end_scale}%", x + w - 8, y + h - 16, WHITE, 11, False, "right")

    def _line_adv_controls(self):
        x, y, w, h = self._line_adv_rect()
        controls = []
        self.line_adv_wheel = []

        def field(name, rect, placeholder):
            controls.append((rect, name, lambda: self._text_field(name, rect, placeholder)))

        def button(text, rect, action, active=False, big=False):
            draw = ((lambda: self._button(text, rect, True)) if big
                    else (lambda: self._small_button(text, rect, active)))
            controls.append((rect, action, draw))

        def text(value, tx, ty, color=WHITE, size=12, bold=False, align="left"):
            controls.append(((0, 0, 0, 0), None, lambda: self._text(value, tx, ty, color, size, bold, align)))

        view_w = w - 16 - 400
        section = (x + 16, y + 48, view_w, h - 48 - 44 - 110)
        taper = (x + 16, section[1] + section[3] + 26, view_w, 84)
        controls.append((section, None, lambda: self._draw_line_section_view(section)))
        text("Size along the line (first point → last)", taper[0], taper[1] - 18, MUTED, 11)
        controls.append((taper, None, lambda: self._draw_line_taper(taper)))
        button("Done", (x + w - 116, y + h - 40, 100, 30), self._close_line_adv, big=True)
        cx, cw = x + w - 384, 368
        ty = y + 48
        text("Section", cx, ty + 4, YELLOW, 13, True)
        for i, kind in enumerate(("ellipse", "box")):
            button(self.LINE_SECTION_LABELS[kind], (cx + 80 + i * 74, ty, 70, 24),
                   (lambda s=kind: self._line_set_section(s)), active=self.line_section == kind)
        ty += 34
        for name, label in (("line_width", "Width"), ("line_height", "Height"), ("line_hollow", "Hollow")):
            low, high = self.SWEEP_LIMITS[name]
            text(label, cx, ty + 6)
            self._number_row(controls, self.line_adv_wheel, field, "num_adv_" + name, (cx + 80, ty, cw - 80, 26),
                             getattr(self, name), low, high, (lambda v, n=name: self._line_set_sweep(n, v)))
            ty += 32
        text("Hollow: shell thickness, 0 = solid", cx + 80, ty, MUTED, 11)
        ty += 22
        text("Half", cx, ty + 4)
        for i, half in enumerate(lines.HALVES):
            button(self.LINE_HALF_LABELS[half], (cx + 80 + i * 74, ty, 70, 24),
                   (lambda hf=half: self._line_set_sweep("line_half", hf)), active=self.line_half == half)
        ty += 40
        text("Size at the ends", cx, ty + 4, YELLOW, 13, True)
        ty += 26
        for name, label in (("line_start_scale", "First point"), ("line_end_scale", "Last point")):
            low, high = self.SWEEP_LIMITS[name]
            text(label, cx, ty + 6)
            self._number_row(controls, self.line_adv_wheel, field, "num_adv_" + name, (cx + 80, ty, cw - 80, 26),
                             getattr(self, name), low, high, (lambda v, n=name: self._line_set_sweep(n, v)), 5,
                             centre=100, unit="%")
            ty += 32
        button("Same at both ends", (cx + 80, ty, 150, 24),
               lambda: self._line_set_sweep("line_end_scale", self.line_start_scale))
        ty += 40
        text("Place", cx, ty + 4, YELLOW, 13, True)
        ty += 26
        for i, (place, label) in enumerate(self.LINE_PLACES):
            button(label, (cx + i * 92, ty, 88, 26), (lambda p=place: self._line_set_place(p)),
                   active=self._line_place() == place)
        ty += 32
        text({"bottom": "The section stands on the clicked ground",
              "centre": "The points are the middle of the section",
              "top": "The section hangs below the points",
              "air": "Points go in the air (Ctrl+wheel: how far)"}[self._line_place()], cx, ty + 2, MUTED, 11)
        return controls

    def _draw_line_adv(self):
        if self.active_tool != "line":
            self.line_adv_open = False
            return
        w, h = self.size
        self._rect(0, 0, w, h, (0, 0, 0, 110))
        x, y, dw, dh = self._line_adv_rect()
        self._rect(x, y, dw, dh, (18, 22, 28, 245), border=(110, 110, 110))
        self._text("Line: Sweep Details", x + 16, y + 14, YELLOW, 16, True)
        blocks, _quads, error = self._line_blocks()
        info = ("Working out the sweep…" if self.line_busy else
                error or (f"{len(blocks):,} blocks with the points now" if blocks else ""))
        self._text(info, x + 230, y + 17, ERROR if error else MUTED, 12)
        for _rect, _action, draw in self._line_adv_controls():
            draw()

    def _click_line_adv(self, pos):
        for rect, action, _draw in self._line_adv_controls():
            if rect[2] and action is not None and self._inside(rect, pos):
                if not (isinstance(action, str) and action == self.block_field_focus):
                    self._unfocus_field()
                if isinstance(action, str):
                    self._focus_field(action)
                else:
                    action()
                return
        self._unfocus_field()

    def _wheel_line_adv(self, direction, pos):
        self._line_adv_controls()
        self._wheel_rows_hit(self.line_adv_wheel, direction, pos)

    def _line_toggle_only_air(self):
        self.line_only_air = not self.line_only_air
        self.status = ("The line goes only where there is air" if self.line_only_air
                       else "The line replaces whatever is in its way")

    def _line_toggle_on_face(self):
        self.line_on_face = not self.line_on_face
        self.status = ("A click puts the point in the air in front of the face" if self.line_on_face
                       else "A click puts the point on the block itself")

    # ---- 3D preview ----

    def _draw_line_preview(self):
        if self.active_tool != "line" or not self.line_points:
            return
        blocks, quads, _error = self._line_blocks()
        glDisable(GL_TEXTURE_2D)
        glEnable(GL_BLEND)
        glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)
        if len(quads):
            glDepthMask(GL_FALSE)
            glColor4f(1.0, 0.85, 0.15, 0.42)
            glEnableClientState(GL_VERTEX_ARRAY)
            glVertexPointer(3, GL_FLOAT, 0, quads)
            glDrawArrays(GL_QUADS, 0, len(quads))
            glDisableClientState(GL_VERTEX_ARRAY)
            glDepthMask(GL_TRUE)
        # The path and the points show through terrain.
        glDisable(GL_DEPTH_TEST)
        if self.line_mirror and blocks:
            self._draw_mirror_plane(blocks)
        glLineWidth(1.5)
        glColor4f(1.0, 1.0, 1.0, 0.55)
        glBegin(GL_LINE_LOOP if self.line_closed and len(self.line_points) > 2 else GL_LINE_STRIP)
        for px, py, pz in self.line_points:
            glVertex3f(px + 0.5, py + 0.5, pz + 0.5)
        glEnd()
        for i, point in enumerate(self.line_points):
            selected = i == self.line_selected
            glLineWidth(3.0 if selected else 2.0)
            if selected:
                glColor4f(1.0, 0.95, 0.1, 1.0)
            else:
                glColor4f(0.35, 0.8, 1.0, 1.0)
            self._draw_unit_box(point, 0.06)
        # What a press would grab: a point (to move) or a spot on the line (to bend).
        hover = None if self.line_drag is not None else self.line_hover
        if hover is not None:
            glLineWidth(3.0)
            glColor4f(1.0, 1.0, 1.0, 0.95)
            if hover[0] == "point" and hover[1] < len(self.line_points):
                self._draw_unit_box(self.line_points[hover[1]], 0.16)
            elif hover[0] == "span":
                self._draw_unit_box(hover[2], 0.12)
        self._draw_line_axes()
        glLineWidth(1.0)
        glEnable(GL_DEPTH_TEST)

    @staticmethod
    def _draw_unit_box(point, pad):
        x0, y0, z0 = (v - pad for v in point)
        x1, y1, z1 = (v + 1 + pad for v in point)
        glBegin(GL_LINES)
        for a, b in (((x0, y0, z0), (x1, y0, z0)), ((x1, y0, z0), (x1, y0, z1)), ((x1, y0, z1), (x0, y0, z1)),
                     ((x0, y0, z1), (x0, y0, z0)), ((x0, y1, z0), (x1, y1, z0)), ((x1, y1, z0), (x1, y1, z1)),
                     ((x1, y1, z1), (x0, y1, z1)), ((x0, y1, z1), (x0, y1, z0)), ((x0, y0, z0), (x0, y1, z0)),
                     ((x1, y0, z0), (x1, y1, z0)), ((x1, y0, z1), (x1, y1, z1)), ((x0, y0, z1), (x0, y1, z1))):
            glVertex3f(*a)
            glVertex3f(*b)
        glEnd()

    def _draw_mirror_plane(self, blocks):
        arr = np.asarray(blocks)
        low, high = arr.min(axis=0) - 2, arr.max(axis=0) + 3
        c = self.line_mirror_centre + 0.5
        glColor4f(0.55, 0.75, 1.0, 0.8)
        glLineWidth(1.5)
        glBegin(GL_LINE_LOOP)
        if self.line_mirror == "x":
            for y, z in ((low[1], low[2]), (high[1], low[2]), (high[1], high[2]), (low[1], high[2])):
                glVertex3f(c, y, z)
        else:
            for x, y in ((low[0], low[1]), (high[0], low[1]), (high[0], high[1]), (low[0], high[1])):
                glVertex3f(x, y, c)
        glEnd()
