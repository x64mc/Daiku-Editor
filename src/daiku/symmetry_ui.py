"""Symmetry mode: what the Brush (shapes and stamps) and the Line tool put
in the world is mirrored across a plane through X, Z or both (four ways), so
both halves of a hull or a wing are built at once. A mixin of PygameEditor.

The planes run between or through blocks like the Line tool's Mirror: a
block at x goes to 2 * centre - x, and its state (stairs, logs...) is
mirrored too."""
from __future__ import annotations

import math

from OpenGL.GL import (GL_BLEND, GL_DEPTH_TEST, GL_LINES, GL_ONE_MINUS_SRC_ALPHA, GL_QUADS, GL_SRC_ALPHA,
                       GL_TEXTURE_2D, glBegin, glBlendFunc, glColor4f, glDepthMask, glDisable, glEnable, glEnd,
                       glLineWidth, glVertex3f, GL_FALSE, GL_TRUE)

from daiku.editing.schematic import transform_state
from daiku.i18n import tr

WHITE = (237, 237, 237)
MUTED = (155, 155, 155)
YELLOW = (244, 239, 0)
PINK = (255, 120, 220)
SYMMETRY_MODES = (None, "x", "z", "xz")
SYMMETRY_LABELS = {None: "Off", "x": "X", "z": "Z", "xz": "X+Z"}


class SymmetryMixin:
    def _init_symmetry(self):
        self.symmetry = None  # None, "x", "z" or "xz"
        self.symmetry_centre = [0.0, 0.0]  # (x, z) of the planes, in blocks (.5 = between two)
        self.sym_menu_open = False

    # ---- geometry ----

    def _symmetry_images(self, pos):
        """[(position, transforms)] of the block's mirror images."""
        if not self.symmetry:
            return []
        x, y, z = pos
        cx, cz = self.symmetry_centre
        mx, mz = int(round(2 * cx - x)), int(round(2 * cz - z))
        images = []
        if "x" in self.symmetry:
            images.append(((mx, y, z), ("mirror_x",)))
        if "z" in self.symmetry:
            images.append(((x, y, mz), ("mirror_z",)))
        if self.symmetry == "xz":
            images.append(((mx, y, mz), ("mirror_x", "mirror_z")))
        return [(image, kinds) for image, kinds in images if image != tuple(pos)]

    @staticmethod
    def _mirrored_state(state, kinds):
        for kind in kinds:
            state = transform_state(state, kind)
        return state

    def _symmetry_positions(self, positions):
        """The positions with every mirror image added (for previews)."""
        if not self.symmetry:
            return positions
        out = set(map(tuple, positions))
        for pos in list(out):
            out.update(image for image, _kinds in self._symmetry_images(pos))
        return sorted(out)

    def _symmetry_session_snapshot(self, session):
        return dict(session.current) if self.symmetry else None

    def _symmetry_apply(self, session, before):
        """Mirror what ``session`` changed since ``before`` (a snapshot of
        session.current): each changed block's images take its mirrored state."""
        if not self.symmetry or before is None:
            return
        changed = [(pos, state) for pos, state in session.current.items() if before.get(pos) != state]
        mirrored = {}
        for pos, state in changed:
            for image, kinds in self._symmetry_images(pos):
                mirrored.setdefault(image, self._mirrored_state(state, kinds))
        for (x, y, z), state in mirrored.items():
            session.set(x, y, z, state)

    # ---- the menu under the top bar's Symmetry button ----

    def _sym_menu_rect(self):
        return (self._top_bar_rects()["sym"][0], 46, 300, 186)

    def _sym_controls(self):
        x, y, _w, _h = self._sym_menu_rect()
        controls = []
        for i, mode in enumerate(SYMMETRY_MODES):
            controls.append(((x + 12 + i * 70, y + 32, 66, 26), (lambda m=mode: self._set_symmetry(m)),
                             SYMMETRY_LABELS[mode], self.symmetry == mode))
        for row, axis in enumerate(("X", "Z")):
            ty = y + 66 + row * 28
            controls.append(((x + 196, ty, 44, 24), (lambda a=row: self._shift_symmetry(a, -0.5)), "−½", False))
            controls.append(((x + 244, ty, 44, 24), (lambda a=row: self._shift_symmetry(a, 0.5)), "+½", False))
        controls.append(((x + 12, y + 136, 134, 26), self._centre_symmetry_on_aim, "Crosshair", False))
        controls.append(((x + 154, y + 136, 134, 26), self._centre_symmetry_on_selection, "Selection Centre",
                         False))
        return controls

    def _click_sym_menu(self, pos) -> bool:
        if not self._inside(self._sym_menu_rect(), pos):
            self.sym_menu_open = False
            return True
        for rect, action, _label, _active in self._sym_controls():
            if self._inside(rect, pos):
                action()
        return True

    def _draw_sym_menu(self):
        x, y, w, h = self._sym_menu_rect()
        self._rect(x, y, w, h, (24, 24, 24, 240), border=(90, 90, 90))
        self._text("Symmetry", x + 12, y + 8, YELLOW, 13, True)
        for rect, _action, label, active in self._sym_controls():
            self._small_button(label, rect, active)
        cx, cz = self.symmetry_centre
        self._text(tr("Centre X = {}").format(f"{cx:g}"), x + 12, y + 70, WHITE, 12)
        self._text(tr("Centre Z = {}").format(f"{cz:g}"), x + 12, y + 98, WHITE, 12)
        self._text("Set the centre to:", x + 12, y + 121, MUTED, 10)
        self._text("Mirrors the Brush, stamps and the Line tool", x + 12, y + h - 20, MUTED, 11)

    def _set_symmetry(self, mode):
        was = self.symmetry
        self.symmetry = mode
        if mode and not was:
            if self.selection_world:
                self._centre_symmetry_on_selection(quiet=True)
            else:
                self._centre_symmetry_on_aim(quiet=True)
        cx, cz = self.symmetry_centre
        self.status = ("Symmetry off" if mode is None else
                       f"Symmetry {SYMMETRY_LABELS[mode]} · centre X = {cx:g}, Z = {cz:g}")

    def _shift_symmetry(self, axis, step):
        self.symmetry_centre[axis] += step
        cx, cz = self.symmetry_centre
        self.status = f"Symmetry centre: X = {cx:g}, Z = {cz:g}"

    def _centre_symmetry_on_aim(self, quiet=False):
        centre = (self.size[0] // 2, self.size[1] // 2)
        block = self._aim_point(centre) if self.world else None
        if block is None:
            block = tuple(math.floor(v) for v in self.camera_pos)
        self.symmetry_centre = [float(block[0]), float(block[2])]
        if not quiet:
            self.status = f"Symmetry centre: X = {block[0]}, Z = {block[2]} (the block at the crosshair)"

    def _centre_symmetry_on_selection(self, quiet=False):
        if not self.selection_world:
            if not quiet:
                self.status = "Select a region first"
            return
        low, high = self.selection_world
        self.symmetry_centre = [(low[0] + high[0]) / 2.0, (low[2] + high[2]) / 2.0]
        if not quiet:
            cx, cz = self.symmetry_centre
            self.status = f"Symmetry centre: X = {cx:g}, Z = {cz:g} (the selection's middle)"

    # ---- the planes in 3D ----

    def _draw_symmetry_planes(self):
        if not self.symmetry or not self.world or self.top_view:
            return
        cam = self.camera_pos
        around = self.brush_hover if (self.active_tool == "brush" and self.brush_hover) else cam
        y0, y1 = around[1] - 24, around[1] + 24
        reach = 48
        cx, cz = (value + 0.5 for value in self.symmetry_centre)
        quads = []
        if "x" in self.symmetry:
            z0, z1 = around[2] - reach, around[2] + reach
            quads.append(((cx, y0, z0), (cx, y0, z1), (cx, y1, z1), (cx, y1, z0)))
        if "z" in self.symmetry:
            x0, x1 = around[0] - reach, around[0] + reach
            quads.append(((x0, y0, cz), (x1, y0, cz), (x1, y1, cz), (x0, y1, cz)))
        glDisable(GL_TEXTURE_2D)
        glEnable(GL_BLEND)
        glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)
        glDepthMask(GL_FALSE)
        glColor4f(1.0, 0.45, 0.85, 0.10)
        glBegin(GL_QUADS)
        for quad in quads:
            for corner in quad:
                glVertex3f(*corner)
        glEnd()
        glDepthMask(GL_TRUE)
        glDisable(GL_DEPTH_TEST)
        glLineWidth(1.5)
        glColor4f(1.0, 0.45, 0.85, 0.7)
        glBegin(GL_LINES)
        for a, b, c, d in quads:
            for p, q in ((a, b), (b, c), (c, d), (d, a)):
                glVertex3f(*p); glVertex3f(*q)
            # the centre line at the brush's height
            mid = around[1] + 0.5
            glVertex3f(a[0], mid, a[2]); glVertex3f(b[0], mid, b[2])
        glEnd()
        glLineWidth(1.0)
        glEnable(GL_DEPTH_TEST)
        glDisable(GL_BLEND)
