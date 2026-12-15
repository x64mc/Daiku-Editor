"""The Brush tool's panel (mode, shape, radius, hollow, block, a turnable
3D view) and its Advanced dialog: a big view of the brush in the middle of
the screen with a slider and a typed number for each radius, the shell,
the half and the turn. A mixin of PygameEditor, like the other *_ui modules.

Sliders and number boxes are shared by both: a slider is dragged (or the
wheel turns it while the mouse is over its row) and the box takes a typed
number (Enter or a click elsewhere applies it)."""
from __future__ import annotations

import math

import pygame

from daiku.editing import brush as brushes
from daiku.i18n import tr
from daiku.world.chunk import BlockState

WHITE = (237, 237, 237)
MUTED = (155, 155, 155)
YELLOW = (244, 239, 0)
LINK = (110, 200, 255)
PANEL_BACK = (18, 22, 28, 245)

MODE_LABELS = {"fill": "Fill", "paint": "Paint", "replace": "Replace", "erase": "Erase", "smooth": "Smooth",
               "topsoil": "Topsoil", "flood": "Flood Fill", "raise": "Raise ↑", "lower": "Lower ↓",
               "erode": "Erode", "grow": "Grow", "scatter": "Scatter"}
CUT_LABELS = {"none": "Whole", "+y": "+Y", "-y": "−Y", "+x": "+X", "-x": "−X", "+z": "+Z", "-z": "−Z"}
# Modes whose blocks come from the pattern (the block button).
PATTERN_MODES = ("fill", "paint", "replace", "topsoil", "flood")
MIX_MAX = 5  # blocks in the brush's mix
STONE = BlockState("minecraft:stone")


def _spread(weights, total):
    """Whole shares (each at least 1) in proportion to ``weights``, adding up to ``total``."""
    n = len(weights)
    if n == 0:
        return []
    whole = sum(weights)
    raw = [w * total / whole if whole else total / n for w in weights]
    shares = [max(1, int(r)) for r in raw]
    order = sorted(range(n), key=lambda i: raw[i] - int(raw[i]), reverse=True)
    k = 0
    while sum(shares) < total:
        shares[order[k % n]] += 1
        k += 1
    while sum(shares) > total:
        j = max(range(n), key=lambda i: shares[i])
        if shares[j] <= 1:
            break
        shares[j] -= 1
    return shares


def _state_text(state: BlockState) -> str:
    name = state.name.removeprefix("minecraft:")
    if state.properties:
        return name + "[" + ",".join(f"{k}={v}" for k, v in state.properties) + "]"
    return name


class BrushPanelMixin:
    def _init_brush_ui(self):
        self.brush_adv_open = False
        self.brush_adv_tab = "shape"  # the dialog's right side: "shape" or "blocks"
        self.slider_drag = None  # (track rect, low, high, setter) while a slider is dragged
        self.num_fields = {}  # field name -> (getter, setter) of the typed numbers
        self.brush_view_box = None  # where the panel's 3D view is (for the wheel)
        self.panel_wheel_rows = []  # [(rect, step(direction))] wheel targets in the panel
        self.adv_wheel_rows = []  # ... and in the Advanced dialog

    # ---- sliders and number boxes ----

    def _slider_fraction(self, value, low, high):
        return 0.0 if high == low else max(0.0, min(1.0, (value - low) / (high - low)))

    def _draw_slider(self, rect, value, low, high, active=True, centre=None):
        x, y, w, h = rect
        mid = y + h / 2
        t = self._slider_fraction(value, low, high)
        self._rect(x, mid - 3, w, 6, (22, 22, 22), border=(110, 110, 110))
        start = x + w * self._slider_fraction(centre, low, high) if centre is not None else x
        knob = x + w * t
        self._rect(min(start, knob), mid - 3, abs(knob - start), 6, LINK if active else (90, 90, 90))
        dragging = self.slider_drag is not None and self.slider_drag[0] == rect
        self._rect(knob - 5, y + 1, 10, h - 2, YELLOW if dragging else (215, 215, 215), border=(50, 50, 50))

    def _begin_slider(self, rect, low, high, setter):
        self._unfocus_field()
        self.slider_drag = (rect, low, high, setter)
        self._drag_slider(self.last_click_pos[0])

    def _drag_slider(self, mouse_x):
        rect, low, high, setter = self.slider_drag
        t = max(0.0, min(1.0, (mouse_x - rect[0]) / rect[2]))
        setter(int(round(low + t * (high - low))))

    def _number_row(self, controls, wheel_rows, field, name, rect, value, low, high, setter, step=1,
                    centre=None, unit=""):
        """A slider over ``rect`` and a number box after it (the box is 64 wide)."""
        x, y, w, h = rect
        track = (x, y + 2, w - 72, h - 4)
        box = (x + w - 64, y, 64, h)
        self.num_fields[name] = (lambda: value, lambda v: setter(max(low, min(high, int(round(v))))))
        if self.block_field_focus != name:
            setattr(self, name, f"{value:g}")
        elif not hasattr(self, name):
            setattr(self, name, "")
        controls.append(((track[0] - 6, track[1], track[2] + 12, track[3]),
                         (lambda: self._begin_slider(track, low, high, setter)),
                         (lambda: self._draw_slider(track, value, low, high, centre=centre))))
        field(name, box, f"{value:g}")
        if unit:
            controls.append(((0, 0, 0, 0), None, lambda: self._text(unit, box[0] + box[2] - 4, box[1] + 5,
                                                                    MUTED, 11, False, "right")))
        wheel_rows.append(((x - 80, y - 2, w + 80, h + 4),
                           lambda d: setter(max(low, min(high, value + d * step)))))

    def _commit_number_field(self, field):
        getter, setter = self.num_fields.get(field, (None, None))
        text = getattr(self, field, "").strip()
        if setter is None:
            return
        try:
            setter(float(text))
        except ValueError:
            setattr(self, field, f"{getter():g}")  # not a number: the value stays

    # ---- the panel ----

    def _brush_panel(self, x, y, button, label, field, controls, with_view=True):
        """Builds the Brush panel's controls; -> the y below the last one."""
        mode = self.brush_mode
        self.panel_wheel_rows = []
        for i, m in enumerate(brushes.BRUSH_MODES):
            row, col = divmod(i, 4)
            button(MODE_LABELS[m], (x + 12 + col * 69, y + 34 + row * 28, 67, 25),
                   (lambda m=m: self._set_brush_mode(m)), self.brush_mode == m)
        ty = y + 34 + 3 * 28 + 6
        columns = mode in brushes.COLUMN_MODES
        for i, shape in enumerate(brushes.BRUSH_SHAPES + ("stamp",)):
            button(shape.title(), (x + 12 + i * 69, ty, 67, 24), (lambda s=shape: self._set_brush_shape(s)),
                   self.brush_shape == shape and not columns)
        ty += 32
        if self._brush_stamping():
            stamp = self._brush_stamp()
            if stamp is None:
                label("No stamp yet: take one below", ty + 2)
            else:
                width, height, length = stamp.size
                label(f"Stamp: {width}×{height}×{length} · {len(stamp.states):,} blocks", ty + 2)
            ty += 24
            self._brush_stamp_controls(controls, button, x, ty)
            ty += 108
        else:
            rx, ry, rz = self.brush_radii
            label("Size (radius)", ty + 2)
            if not (rx == ry == rz) and not columns:
                controls.append(((0, 0, 0, 0), None, lambda t=ty: self._text(
                    f"X {rx} · Y {ry} · Z {rz}", x + 288, t + 3, MUTED, 11, False, "right")))
            ty += 22
            self._number_row(controls, self.panel_wheel_rows, field, "num_brush_size", (x + 12, ty, 276, 26),
                             self.brush_size, 0, brushes.MAX_RADIUS, self._set_brush_size)
            ty += 34
            if not columns:
                hollow = (x + 12, ty + 3, 136, 22)
                controls.append((hollow, lambda: self._set_brush_hollow(0 if self.brush_hollow else 1),
                                 lambda: self._draw_checkbox(
                                     "Hollow" if self.brush_hollow <= 1 else tr("Hollow ({})").format(
                                         self.brush_hollow), hollow, bool(self.brush_hollow))))
                button("Advanced…", (x + 154, ty, 134, 28), self._open_brush_adv, active=self.brush_adv_open)
                ty += 36
        if mode in self.BRUSH_STRENGTH:
            what, low, high, step = self.BRUSH_STRENGTH[mode]
            label(what, ty + 5)
            self._number_row(controls, self.panel_wheel_rows, field, "num_brush_strength", (x + 92, ty, 196, 26),
                             self.brush_strength, low, high, self._set_brush_strength, step,
                             unit="%" if mode == "scatter" else "")
            ty += 34
        if mode == "scatter":
            for i, kind in enumerate(brushes.SCATTER_KINDS):
                button(kind.title(), (x + 12 + i * 93, ty, 89, 25),
                       (lambda k=kind: self._set_scatter_kind(k)), self.brush_scatter_kind == kind)
            ty += 32
            if self.brush_scatter_kind == "trees":
                for i, tree in enumerate(brushes.TREE_KINDS):
                    row, col = divmod(i, 3)
                    button(tree.title(), (x + 12 + col * 93, ty + row * 28, 89, 25),
                           (lambda t=tree: self._set_scatter_tree(t)), self.brush_scatter_tree == tree)
                ty += 60
            elif self.brush_scatter_kind == "ores":
                ty = self._brush_block_rows(controls, button, label, x, ty, "Ore:")
        elif mode in PATTERN_MODES or (self._brush_stamping() and not (mode == "fill" and self.brush_stamp_own)
                                         and mode not in ("erase",)):
            ty = self._brush_block_rows(controls, button, label, x, ty, "Block:")
        elif mode == "grow":
            label("Block(s)", ty + 5)
            field("pattern_text", (x + 82, ty, 206, 26), "empty = the blocks around")
            ty += 34
        pattern, _mask, error = self._read_pattern_and_mask(quiet=True)
        notes = []
        if error:
            notes.append((error[:46], (255, 140, 100)))
        elif self.mask_text.strip():
            notes.append((tr("Only on: {}").format(self.mask_text.strip())[:46], (150, 215, 150)))
        notes.append(("Left-drag to brush · wheel = turn" if self._brush_stamping()
                      else "Left-drag to brush · wheel = size", MUTED))
        for i, (text, colour) in enumerate(notes):
            controls.append(((0, 0, 0, 0), None, lambda t=text, c=colour, yy=ty + i * 16:
                             self._text(t, x + 12, yy, c, 11)))
        ty += 16 * len(notes) + 6
        self.brush_view_box = None
        if with_view:
            height = self._brush_view_height()
            if height:
                rect = (x + 12, ty, 276, height - 24)
                self.brush_view_box = rect
                controls.append((rect, self._begin_brush_view_drag, lambda: self._draw_brush_view(rect)))
                ty += height
        return ty

    def _brush_block_rows(self, controls, button, label, x, ty, title):
        """The block the brush paints with, chosen like Fill's (a mix is typed in Advanced)."""
        label(title, ty + 2)
        pattern, _mask, _error = self._read_pattern_and_mask(quiet=True)
        if pattern is not None and len(pattern.states) > 1:
            controls.append(((0, 0, 0, 0), None, lambda: self._text(
                tr("Mix: {}").format(pattern.describe())[:40], x + 288, ty + 3, (150, 215, 150), 11,
                False, "right")))
        rect = (x + 12, ty + 20, 276, 64)
        controls.append((rect, lambda: self._click_block_button("brush", rect),
                         lambda: self._draw_block_button("brush", rect)))
        ty += 90
        button("Pick from World", (x + 12, ty, 134, 26), lambda: self._arm_click("pick"),
               active=self.pick_armed == "pick")
        button("Mix & Mask…", (x + 154, ty, 134, 26), lambda: self._open_brush_adv("blocks"))
        return ty + 34

    def _brush_panel_fixed_height(self):
        dummy = lambda *a, **k: None  # noqa: E731
        return self._brush_panel(0, 0, dummy, dummy, dummy, [], with_view=False) + 4

    BRUSH_VIEW = 196  # the 3D view's height when the window has room

    def _brush_view_height(self):
        """Height of the panel's 3D view of the brush (0 in a short window)."""
        room = (self.size[1] - 92 - 50) - self._brush_panel_fixed_height() - self.AIR_ROW
        height = min(self.BRUSH_VIEW, room)
        return height if height >= 110 else 0

    def _brush_panel_height(self):
        return self._brush_panel_fixed_height() + self._brush_view_height()

    def _brush_view_rect(self):
        if self.active_tool != "brush":
            return None
        self._tool_panel_controls()  # lays the panel out (and finds the view)
        return self.brush_view_box

    # The block button's "brush" slot: the mix's first block (the others stay).
    def _brush_slot_block(self):
        return self._brush_mix()[0][0]

    def _set_brush_slot_block(self, state):
        self._set_brush_mix_block(0, state)
        self.status = f"Brush block: {self._block_label(state)}"

    # ---- the block mix: up to MIX_MAX blocks, whole percents adding up to 100 ----

    def _brush_mix(self):
        """[(state, percent)] read from the pattern (stone when it is empty or wrong)."""
        pattern, _mask, _error = self._read_pattern_and_mask(quiet=True)
        if pattern is None or not pattern.states:
            return [(STONE, 100)]
        states = list(pattern.states[:MIX_MAX])
        return list(zip(states, _spread(list(pattern.weights[:MIX_MAX]), 100)))

    def _write_brush_mix(self, mix):
        if len(mix) == 1:
            self.pattern_text = _state_text(mix[0][0])
        else:
            self.pattern_text = ",".join(f"{share}%{_state_text(state)}" for state, share in mix)

    def _mix_status(self, mix):
        if len(mix) == 1:
            return f"Brush block: {self._block_label(mix[0][0])}"
        return "Brush mix: " + ", ".join(f"{share}% {self._block_display_name(state.name)}"
                                         for state, share in mix)

    def _brush_mix_block(self, index):
        mix = self._brush_mix()
        return mix[index][0] if index < len(mix) else STONE

    def _set_brush_mix_block(self, index, state):
        """Block ``index`` of the mix becomes ``state``; one past the end adds it."""
        mix = self._brush_mix()
        if index < len(mix):
            mix[index] = (state, mix[index][1])
        elif len(mix) < MIX_MAX:
            new = 100 // (len(mix) + 1)
            rest = _spread([share for _state, share in mix], 100 - new)
            mix = [(old, share) for (old, _share), share in zip(mix, rest)] + [(state, new)]
        self._write_brush_mix(mix)
        self.status = self._mix_status(mix)

    def _set_mix_share(self, index, value):
        """Block ``index`` gets ``value`` percent; the others keep their proportions."""
        mix = self._brush_mix()
        if len(mix) < 2 or index >= len(mix):
            return
        value = max(1, min(100 - (len(mix) - 1), int(round(value))))
        others = [i for i in range(len(mix)) if i != index]
        shares = dict(zip(others, _spread([mix[i][1] for i in others], 100 - value)))
        shares[index] = value
        mix = [(state, shares[i]) for i, (state, _share) in enumerate(mix)]
        self._write_brush_mix(mix)
        self.status = self._mix_status(mix)

    def _remove_mix_block(self, index):
        self._unfocus_field()
        mix = self._brush_mix()
        if len(mix) < 2:
            return
        del mix[index]
        mix = [(state, share) for (state, _old), share in zip(mix, _spread([s for _st, s in mix], 100))]
        self._write_brush_mix(mix)
        self.status = self._mix_status(mix)

    def _draw_mix_block(self, rect, state, number):
        x, y, w, h = rect
        hovered = self._inside(rect, pygame.mouse.get_pos())
        self._rect(x, y, w, h, (30, 30, 30), border=YELLOW if hovered else (120, 120, 120))
        self._text(str(number), x + 6, y + 4, MUTED, 10)
        self._draw_block_cube(state.name, x + 30, y + h / 2, 28, state.properties)
        name = self._block_display_name(state.name)
        room = int((w - 54) / 7.5)
        self._text(name if len(name) <= room else name[:room - 1] + "…", x + 50, y + h / 2 - 8, WHITE, 12, True)

    # ---- the Advanced dialog ----

    def _open_brush_adv(self, tab="shape"):
        self._unfocus_field()
        self.brush_adv_open = True
        self.brush_adv_tab = tab
        self.status = ("Brush blocks: choose up to 5 · the sliders share 100%" if tab == "blocks" else
                       "Brush shape: drag the view to turn it · sliders or typed numbers change it")

    def _set_brush_adv_tab(self, tab):
        self._unfocus_field()
        self.slider_drag = None
        self.brush_adv_tab = tab

    def _close_brush_adv(self):
        self._unfocus_field()
        self.brush_adv_open = False
        self.slider_drag = None
        self.status = "Brush settings applied"

    def _brush_adv_rect(self):
        w, h = self.size
        dw, dh = min(1040, w - 60), min(660, h - 110)
        return (int((w - dw) / 2), int(max(48, (h - dh) / 2)), int(dw), int(dh))

    def _brush_adv_view_rect(self):
        x, y, w, h = self._brush_adv_rect()
        return (x + 16, y + 48, w - 16 - 400, h - 48 - 44)

    def _brush_adv_controls(self):
        x, y, w, h = self._brush_adv_rect()
        controls = []
        self.adv_wheel_rows = []

        def field(name, rect, placeholder):
            controls.append((rect, name, lambda: self._text_field(name, rect, placeholder)))

        def button(text, rect, action, active=False, big=False, color=None):
            draw = ((lambda: self._button(text, rect, True, color=color)) if big
                    else (lambda: self._small_button(text, rect, active)))
            controls.append((rect, action, draw))

        def text(value, tx, ty, color=WHITE, size=12, bold=False, align="left"):
            controls.append(((0, 0, 0, 0), None, lambda: self._text(value, tx, ty, color, size, bold, align)))

        view = self._brush_adv_view_rect()
        controls.append((view, self._begin_brush_view_drag, lambda: self._draw_brush_view(view)))
        button("Reset View", (view[0] + view[2] - 110, y + h - 40, 110, 26), self._reset_brush_view)
        button("Done", (x + w - 116, y + h - 40, 100, 30), self._close_brush_adv, big=True)
        cx, cw = x + w - 384, 368
        ty = y + 48
        for i, (tab, name) in enumerate((("shape", "Shape"), ("blocks", "Blocks"))):
            button(name, (cx + i * 124, ty, 120, 28), lambda t=tab: self._set_brush_adv_tab(t),
                   self.brush_adv_tab == tab)
        controls.append(((0, 0, 0, 0), None, lambda: self._rect(cx, ty + 33, cw, 1, (90, 90, 90))))
        ty += 44
        if self.brush_adv_tab == "blocks":
            self._brush_adv_blocks(controls, field, button, text, cx, cw, ty)
            return controls
        stamping = self._brush_stamping()
        columns = self.brush_mode in brushes.COLUMN_MODES
        text("Shape", cx, ty + 4, YELLOW, 13, True)
        for i, shape in enumerate(brushes.BRUSH_SHAPES + ("stamp",)):
            button(shape.title(), (cx + 70 + i * 74, ty, 70, 24), (lambda s=shape: self._set_brush_shape(s)),
                   self.brush_shape == shape and not columns)
        ty += 34
        if stamping or columns:
            note = ("A stamp keeps its own size: turn it with the wheel or Turn 90°" if stamping
                    else "This mode works on the ground in a circle: only its size counts")
            text(note, cx, ty + 4, MUTED, 11)
            ty += 24
            if columns:
                text("Size (radius)", cx, ty + 6)
                self._number_row(controls, self.adv_wheel_rows, field, "num_adv_size", (cx + 110, ty, cw - 110, 26),
                                 self.brush_size, 0, brushes.MAX_RADIUS, self._set_brush_size)
                ty += 36
        else:
            text("Radius (blocks from the middle)", cx, ty + 4, YELLOW, 13, True)
            text("wheel over a row: that one only", cx + cw, ty + 6, MUTED, 10, align="right")
            ty += 26
            for axis, name in enumerate("XYZ"):
                text(name, cx + 4, ty + 6, (255, 120, 120) if axis == 0 else
                     ((130, 230, 130) if axis == 1 else (120, 170, 255)), 14, True)
                self._number_row(controls, self.adv_wheel_rows, field, f"num_adv_r{axis}", (cx + 30, ty, cw - 30, 26),
                                 self.brush_radii[axis], 0, brushes.MAX_RADIUS,
                                 lambda v, a=axis: self._set_brush_radius(a, v))
                ty += 32
            button("Same on all axes (X)", (cx + 30, ty, 170, 24),
                   lambda: self._set_brush_size(self.brush_radii[0]))
            ty += 34
            text("Hollow (shell thickness, 0 = solid)", cx, ty + 4, YELLOW, 13, True)
            ty += 24
            self._number_row(controls, self.adv_wheel_rows, field, "num_adv_hollow", (cx + 30, ty, cw - 30, 26),
                             self.brush_hollow, 0, 16, self._set_brush_hollow)
            ty += 36
            text("Half", cx, ty + 4, YELLOW, 13, True)
            for i, cut in enumerate(brushes.CUTS):
                rect = (cx + 48, ty, 56, 24) if i == 0 else (cx + 108 + (i - 1) * 43, ty, 40, 24)
                button(CUT_LABELS[cut], rect, lambda c=cut: self._set_brush_cut(c), self.brush_cut == cut)
            ty += 34
            text("Turn", cx, ty + 4, YELLOW, 13, True)
            ty += 24
            text("Yaw", cx, ty + 6)
            self._number_row(controls, self.adv_wheel_rows, field, "num_adv_yaw", (cx + 50, ty, cw - 50, 26),
                             self._signed_yaw(), -180, 180, self._set_brush_yaw, 5, centre=0, unit="°")
            ty += 32
            text("Pitch", cx, ty + 6)
            self._number_row(controls, self.adv_wheel_rows, field, "num_adv_pitch", (cx + 50, ty, cw - 50, 26),
                             self.brush_pitch, -90, 90, self._set_brush_pitch, 5, centre=0, unit="°")
            ty += 32
            button("Reset Shape", (cx + 50, ty, 120, 24), self._reset_brush_shape)
        return controls

    def _brush_adv_blocks(self, controls, field, button, text, cx, cw, ty):
        """The Blocks tab: one block, or a mix of up to MIX_MAX with a percent slider each."""
        mix = self._brush_mix()
        count = len(mix)
        text("Blocks", cx, ty + 4, YELLOW, 13, True)
        text(tr("{} of {}").format(count, MIX_MAX), cx + cw, ty + 6, MUTED, 10, align="right")
        ty += 26
        for i, (state, share) in enumerate(mix):
            rect = (cx, ty, cw if count == 1 else 168, 40)
            controls.append((rect, lambda s=f"brush:{i}": self._open_block_picker(s),
                             lambda r=rect, st=state, n=i + 1: self._draw_mix_block(r, st, n)))
            if count > 1:
                self._number_row(controls, self.adv_wheel_rows, field, f"num_mix_{i}",
                                 (cx + 176, ty + 7, cw - 176 - 30, 26), share, 1, 100 - (count - 1),
                                 lambda v, i=i: self._set_mix_share(i, v), 5, unit="%")
                button("×", (cx + cw - 24, ty + 8, 24, 24), lambda i=i: self._remove_mix_block(i))
            ty += 46
        if count < MIX_MAX:
            button("+ Add a block", (cx, ty, 168, 28), lambda: self._open_block_picker(f"brush:{count}"))
            ty += 36
        text("Add a second block to mix them: the sliders always add up to 100%" if count == 1 else
             "Click a block to change it · × takes it out", cx, ty + 2, MUTED, 11)
        ty += 30
        text("Only on", cx, ty + 4, YELLOW, 13, True)
        ty += 24
        field("mask_text", (cx, ty, cw, 26), "empty = all blocks")
        ty += 30
        text("The brush changes only these blocks (e.g. stone,dirt)", cx, ty + 2, MUTED, 11)

    def _signed_yaw(self):
        yaw = int(round(self.brush_yaw)) % 360
        return yaw - 360 if yaw > 180 else yaw

    def _set_brush_yaw(self, value):
        self.brush_yaw = int(round(value)) % 360
        self.status = f"Brush rotation: yaw {self._signed_yaw()}° · pitch {self.brush_pitch}°"

    def _set_brush_pitch(self, value):
        self.brush_pitch = max(-90, min(90, int(round(value))))
        self.status = f"Brush rotation: yaw {self._signed_yaw()}° · pitch {self.brush_pitch}°"

    def _reset_brush_shape(self):
        self._set_brush_size(max(self.brush_radii))
        self.brush_hollow, self.brush_cut, self.brush_yaw, self.brush_pitch = 0, "none", 0, 0
        self.status = "Brush shape reset: round, solid, whole, not turned"

    def _reset_brush_view(self):
        self.brush_view_angles = [35.0, 28.0]
        self.brush_view_zoom = 1.2

    def _draw_brush_adv(self):
        w, h = self.size
        self._rect(0, 0, w, h, (0, 0, 0, 110))
        x, y, dw, dh = self._brush_adv_rect()
        self._rect(x, y, dw, dh, PANEL_BACK, border=(110, 110, 110))
        self._text("Brush: Advanced", x + 16, y + 14, YELLOW, 16, True)
        mode = tr(MODE_LABELS[self.brush_mode])
        self._text(tr("Mode: {}").format(mode), x + 200, y + 17, MUTED, 12)
        for _rect, _action, draw in self._brush_adv_controls():
            draw()

    def _click_brush_adv(self, pos):
        for rect, action, _draw in self._brush_adv_controls():
            if rect[2] and self._inside(rect, pos):
                if not (isinstance(action, str) and action == self.block_field_focus):
                    self._unfocus_field()
                if isinstance(action, str):
                    self._focus_field(action)
                elif action is not None:
                    action()
                return
        self._unfocus_field()

    def _wheel_rows_hit(self, rows, direction, pos):
        for rect, step in rows:
            if self._inside(rect, pos):
                self._unfocus_field()
                step(1 if direction > 0 else -1)
                return True
        return False

    def _wheel_brush_adv(self, direction, pos):
        if self._inside(self._brush_adv_view_rect(), pos):
            self.brush_view_zoom = max(0.5, min(4.0, self.brush_view_zoom * (1.15 if direction > 0 else 1 / 1.15)))
            return
        self._brush_adv_controls()
        self._wheel_rows_hit(self.adv_wheel_rows, direction, pos)
