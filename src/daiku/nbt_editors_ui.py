"""Friendly editors for the block data people edit most: a sign's text (typed
as in the game, with its colour and glow) and a container's items (a slot
grid; item, count, name and enchantments chosen from lists). Both end in
the same Apply / Undo as the NBT editor, and both offer "Advanced (NBT)…"
for anything else. A mixin of PygameEditor draws the item icons.
"""
from __future__ import annotations

import pygame
from OpenGL.GL import (GL_ALPHA_TEST, GL_GREATER, GL_NEAREST, GL_QUADS, GL_RGBA, GL_TEXTURE_2D,
                       GL_TEXTURE_MAG_FILTER, GL_TEXTURE_MIN_FILTER, GL_UNSIGNED_BYTE, glAlphaFunc,
                       glBegin, glBindTexture, glColor4f, glDisable, glEnable, glEnd, glGenTextures,
                       glTexCoord2f, glTexImage2D, glTexParameteri, glVertex2f)

from daiku import items
from daiku.i18n import Raw
from daiku.world_tools_ui import ERROR, LINK, MUTED, WHITE, YELLOW, Dialog, TextBox

SIGN_WOOD = (196, 160, 104)
SIGN_LINE_LIMIT = 15  # about what fits on a sign line in the game


def _draw_box(app, box, rect, focused, align="left", color=WHITE, size=13, background=(28, 28, 28)):
    if background is not None:
        app._rect(*rect, background, border=YELLOW if focused else (110, 110, 110))
    elif focused:
        app._rect(rect[0], rect[1], rect[2], rect[3], (0, 0, 0, 0), border=YELLOW)
    caret = "|" if focused and pygame.time.get_ticks() // 500 % 2 == 0 else ""
    text = box.text
    if not text and not focused and box.placeholder:
        app._text(app._fit_text(box.placeholder, rect[2] - 12, size), rect[0] + 6, rect[1] + (rect[3] - size) / 2 - 3,
                  MUTED, size)
        return
    shown = text
    while shown and app._text_width(shown + caret, size) > rect[2] - 12:
        shown = shown[1:]
    if align == "center":
        app._text(shown + caret, rect[0] + rect[2] / 2, rect[1] + (rect[3] - size) / 2 - 3, color, size, False,
                  "center")
    else:
        app._text(shown + caret, rect[0] + 6, rect[1] + (rect[3] - size) / 2 - 3, color, size)


# ---------------------------------------------------------------- signs

class SignEditorDialog(Dialog):
    """A sign's two sides as the game shows them: four lines each, typed in
    place, with the dye colour and glowing text; and the wax."""

    def __init__(self, title, tag, data_version):
        self.title, self.tag, self.data_version = title, tag, data_version
        self.front, self.back, self.waxed = items.read_sign(tag, data_version)
        self.boxes = {"front": [TextBox(t) for t in self.front.lines]}
        if self.back is not None:
            self.boxes["back"] = [TextBox(t) for t in self.back.lines]
        self.focus = ("front", 0)
        self.width, self.height = (880 if self.back is not None else 480), 470

    def side(self, name):
        return self.front if name == "front" else self.back

    def side_rect(self, app, index):
        x, y, w, h = self.rect(app)
        return (x + 20 + index * 430, y + 54, 410, 280)

    def line_rect(self, app, index, line):
        sx, sy, _sw, _sh = self.side_rect(app, index)
        return (sx + 30, sy + 34 + line * 34, 350, 30)

    def color_rect(self, app, index, i):
        sx, sy, _sw, _sh = self.side_rect(app, index)
        return (sx + 52 + (i % 8) * 26, sy + 188 + (i // 8) * 26, 22, 22)

    def glow_rect(self, app, index):
        sx, sy, _sw, _sh = self.side_rect(app, index)
        return (sx + 8, sy + 246, 200, 22)

    def sides(self):
        return [name for name in ("front", "back") if name in self.boxes]

    def buttons(self, app):
        x, y, w, h = self.rect(app)
        return [("Advanced (NBT)…", (x + 16, y + h - 46, 170, 34), lambda: self.finish("advanced"), False),
                ("Cancel", (x + w - 236, y + h - 46, 104, 34), lambda: self.finish(None), False),
                ("Apply", (x + w - 120, y + h - 46, 104, 34), self.apply, True)]

    def waxed_rect(self, app):
        x, y, w, h = self.rect(app)
        return (x + 200, y + h - 40, 250, 22)

    def apply(self):
        for name in self.sides():
            self.side(name).lines = [box.text for box in self.boxes[name]]
        new = items.write_sign(self.tag, self.data_version, self.front, self.back, self.waxed)
        self.finish(None if new == self.tag else new)

    def draw(self, app):
        x, y, w, h = self.draw_frame(app)
        for index, name in enumerate(self.sides()):
            side = self.side(name)
            sx, sy, sw, sh = self.side_rect(app, index)
            app._text("Front" if name == "front" else "Back", sx, sy, YELLOW, 14, True)
            app._rect(sx + 20, sy + 26, 370, 146, SIGN_WOOD, border=(90, 66, 34), width=2)
            # As the game draws it: the dye's colour darkened, or full and
            # bright on a dark plate when the text glows.
            dye = items.DYE_RGB.get(side.color, (0, 0, 0))
            if side.glowing:
                app._rect(sx + 26, sy + 30, 358, 138, (40, 32, 22, 200))
                color = (240, 240, 225) if side.color == "black" else dye
            else:
                color = (0, 0, 0) if side.color == "black" else tuple(int(c * 0.55) for c in dye)
            for line, box in enumerate(self.boxes[name]):
                rect = self.line_rect(app, line=line, index=index)
                focused = self.focus == (name, line)
                _draw_box(app, box, rect, focused, "center", color, 17, background=None)
                if len(box.text) > SIGN_LINE_LIMIT:
                    app._text("!", rect[0] + rect[2] + 4, rect[1] + 6, ERROR, 13, True)
            app._text("Color", sx + 8, sy + 192, WHITE, 12)
            for i, dye in enumerate(items.DYE_COLORS):
                rect = self.color_rect(app, index, i)
                app._rect(*rect, items.DYE_RGB[dye], border=YELLOW if dye == side.color else (60, 60, 60),
                          width=3 if dye == side.color else 1)
            app._text(side.color.replace("_", " "), sx + 270, sy + 192, MUTED, 12)
            app._draw_checkbox("Glowing text (as with a glow ink sac)", self.glow_rect(app, index), side.glowing)
        if any(len(b.text) > SIGN_LINE_LIMIT for boxes in self.boxes.values() for b in boxes):
            app._text(f"!  a line over {SIGN_LINE_LIMIT} letters may be cut off in the game", x + 20, y + h - 78,
                      ERROR, 12)
        else:
            app._text("Click a line and type · ↑ ↓ Tab move between lines · Ctrl+V pastes", x + 20, y + h - 78,
                      MUTED, 12)
        if self.back is not None:
            app._draw_checkbox("Waxed (players cannot edit it)", self.waxed_rect(app), self.waxed)
        self.draw_buttons(app)

    def _move(self, step):
        order = [(name, line) for name in self.sides() for line in range(4)]
        index = (order.index(self.focus) + step) % len(order)
        self.focus = order[index]

    def event(self, app, event):
        if event.type == pygame.KEYDOWN:
            if event.key == pygame.K_ESCAPE:
                self.finish(None)
            elif event.key in (pygame.K_DOWN, pygame.K_TAB, pygame.K_RETURN, pygame.K_KP_ENTER):
                self._move(-1 if event.mod & pygame.KMOD_SHIFT and event.key == pygame.K_TAB else 1)
            elif event.key == pygame.K_UP:
                self._move(-1)
            else:
                name, line = self.focus
                self.boxes[name][line].key(event)
        elif event.type == pygame.TEXTINPUT:
            name, line = self.focus
            self.boxes[name][line].type(event.text)
        elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            if self.click_buttons(app, event.pos):
                return
            if self.back is not None and app._inside(self.waxed_rect(app), event.pos):
                self.waxed = not self.waxed
                return
            for index, name in enumerate(self.sides()):
                side = self.side(name)
                for line in range(4):
                    if app._inside(self.line_rect(app, index, line), event.pos):
                        self.focus = (name, line)
                        return
                for i, dye in enumerate(items.DYE_COLORS):
                    if app._inside(self.color_rect(app, index, i), event.pos):
                        side.color = dye
                        return
                if app._inside(self.glow_rect(app, index), event.pos):
                    side.glowing = not side.glowing
                    return


# ---------------------------------------------------------------- containers

class ContainerDialog(Dialog):
    """A container's slots as a grid; the selected slot's item, count, name
    and enchantments are set on the right, from searchable lists."""

    SLOT = 50

    def __init__(self, title, tag, data_version, catalog):
        self.title, self.tag, self.data_version = title, tag, data_version
        self.catalog = catalog.load()
        self.slots = items.read_container(tag, data_version)
        self.count_slots, self.columns, self.labels = items.container_layout(tag)
        self.count_slots = max(self.count_slots, max(self.slots, default=-1) + 1)
        self.selected = min(self.slots) if self.slots else 0
        self.count = TextBox(placeholder="1")
        self.name = TextBox(placeholder="(no custom name)")
        self.search = TextBox(placeholder="search in English or Japanese: sword, ダイヤ, つるはし")
        self.focus = None
        self.choosing = None  # None, "item" or "enchant"
        self.results, self.scroll, self.list_selected = [], 0, 0
        self.drag_from = None
        self.error = ""
        self.width, self.height = 1000, 640
        self._load_slot()

    # ---- slots ----

    def stack(self):
        return self.slots.get(self.selected)

    def _load_slot(self):
        stack = self.stack()
        self.count.text = str(stack.count) if stack else ""
        self.name.text = stack.name if stack else ""
        self.error = ""

    def _store_fields(self):
        """The count and name boxes, into the selected stack."""
        stack = self.stack()
        if stack is None:
            return True
        try:
            count = int(self.count.text.strip() or "1")
        except ValueError:
            self.error = "The count must be a whole number"
            return False
        limit = items.max_stack(stack.id, stack.raw)
        if not 1 <= count <= limit:
            self.error = f"{self.catalog.name(stack.id)} stacks to {limit}: the count must be 1-{limit}"
            count = max(1, min(limit, count))
            self.count.text = str(count)
        stack.count = count
        stack.name = self.name.text
        return True

    def select_slot(self, slot):
        if not self._store_fields():
            return
        self.selected = slot
        self.choosing = None
        self.focus = None
        self._load_slot()

    def set_item(self, item_id):
        stack = self.stack()
        if stack is None:
            self.slots[self.selected] = items.ItemStack(item_id, 1)
        elif stack.id != item_id:
            # A different item starts clean (no damage or data of the old one);
            # its count, name and enchantments stay.
            stack.id, stack.raw = item_id, None
            stack.count = min(stack.count, items.max_stack(item_id))
        self.choosing = None
        self.focus = None
        self._load_slot()

    def clear_slot(self):
        self.slots.pop(self.selected, None)
        self.choosing = None
        self._load_slot()

    def set_count(self, value):
        stack = self.stack()
        if stack is None:
            return
        stack.count = max(1, min(items.max_stack(stack.id, stack.raw), value))
        self.count.text = str(stack.count)

    def add_enchantment(self, enchant):
        stack = self.stack()
        if stack is None:
            return
        if enchant not in [e for e, _l in stack.enchantments]:
            stack.enchantments.append((enchant, self.catalog.enchantments.get(enchant, 1)))
        self.choosing = None
        self.focus = None

    def set_level(self, index, level):
        stack = self.stack()
        enchant, _old = stack.enchantments[index]
        stack.enchantments[index] = (enchant, max(1, min(255, level)))

    def remove_enchantment(self, index):
        del self.stack().enchantments[index]

    def move_slot(self, source, target):
        if source == target or source not in self.slots:
            return
        moving = self.slots.pop(source)
        if target in self.slots:
            self.slots[source] = self.slots[target]
        self.slots[target] = moving
        self.selected = target
        self._load_slot()

    def apply(self):
        if not self._store_fields():
            return
        new = items.write_container(self.tag, self.slots, self.data_version)
        self.finish(None if new == self.tag else new)

    # ---- choosing from a list ----

    def start_choosing(self, kind):
        if kind == "enchant" and self.stack() is None:
            return
        if not self._store_fields():
            return
        self.choosing = kind
        self.search.text = ""
        self.focus = self.search
        self.scroll = 0
        self._refresh_results()

    def _refresh_results(self):
        pool = sorted(self.catalog.enchantments) if self.choosing == "enchant" else None
        self.results = self.catalog.search(self.search.text, pool)
        self.scroll, self.list_selected = 0, 0

    def choose(self, index):
        if not 0 <= index < len(self.results):
            return
        if self.choosing == "item":
            self.set_item(self.results[index])
        else:
            self.add_enchantment(self.results[index])

    # ---- layout ----

    def slot_rect(self, app, slot):
        x, y, _w, _h = self.rect(app)
        row, column = divmod(slot, self.columns)
        gap = 4 if not self.labels else 30
        return (x + 20 + column * (self.SLOT + gap), y + 60 + row * (self.SLOT + 4 + (16 if self.labels else 0)),
                self.SLOT, self.SLOT)

    def side(self, app):
        x, y, w, h = self.rect(app)
        return (x + 540, y + 50, w - 560, h - 110)

    def list_rows(self, app):
        sx, sy, sw, sh = self.side(app)
        top = sy + 70
        count = max(1, (sh - 80) // 26)
        return [((sx, top + i * 26, sw, 24), self.scroll + i)
                for i in range(min(count, len(self.results) - self.scroll))], count

    def controls(self, app):
        """[(rect, action)] of the right-hand side (slot editing)."""
        sx, sy, sw, sh = self.side(app)
        out = []
        if self.choosing:
            out.append(((sx + sw - 90, sy, 90, 26), lambda: self._stop_choosing()))
            return out
        stack = self.stack()
        out.append(((sx, sy + 28, sw, 56), lambda: self.start_choosing("item")))
        if stack is None:
            return out
        out.append(((sx + sw - 110, sy, 110, 24), self.clear_slot))
        out.append(((sx + 70, sy + 100, 70, 28), "count"))
        out.append(((sx + 146, sy + 100, 30, 28), lambda: self.set_count(stack.count - 1)))
        out.append(((sx + 180, sy + 100, 30, 28), lambda: self.set_count(stack.count + 1)))
        out.append(((sx + 216, sy + 100, 50, 28), lambda: self.set_count(items.max_stack(stack.id, stack.raw))))
        out.append(((sx + 70, sy + 140, sw - 70, 28), "name"))
        for i, (_enchant, level) in enumerate(stack.enchantments[:10]):
            ry = sy + 214 + i * 30
            out.append(((sx + sw - 130, ry, 30, 26), lambda i=i, l=level: self.set_level(i, l - 1)))
            out.append(((sx + sw - 64, ry, 30, 26), lambda i=i, l=level: self.set_level(i, l + 1)))
            out.append(((sx + sw - 30, ry, 30, 26), lambda i=i: self.remove_enchantment(i)))
        if len(stack.enchantments) < 10:
            ry = sy + 214 + len(stack.enchantments) * 30
            out.append(((sx, ry, 200, 28), lambda: self.start_choosing("enchant")))
        return out

    def _stop_choosing(self):
        self.choosing = None
        self.focus = None

    def buttons(self, app):
        x, y, w, h = self.rect(app)
        return [("Advanced (NBT)…", (x + 16, y + h - 46, 170, 34), self._advanced, False),
                ("Cancel", (x + w - 236, y + h - 46, 104, 34), lambda: self.finish(None), False),
                ("Apply", (x + w - 120, y + h - 46, 104, 34), self.apply, True)]

    def _advanced(self):
        if self._store_fields():
            self.finish("advanced")

    # ---- drawing ----

    def draw(self, app):
        x, y, w, h = self.draw_frame(app)
        app._text(f"{len(self.slots)} of {self.count_slots} slots used", x + 20, y + 38, MUTED, 12)
        for slot in range(self.count_slots):
            rect = self.slot_rect(app, slot)
            selected = slot == self.selected
            app._rect(*rect, (52, 52, 52) if selected else (36, 36, 36),
                      border=YELLOW if selected else (90, 90, 90), width=2 if selected else 1)
            stack = self.slots.get(slot)
            if stack is not None:
                app._draw_item_icon(stack.id, rect[0] + 7, rect[1] + 7, rect[2] - 14)
                if stack.count != 1:
                    app._text(str(stack.count), rect[0] + rect[2] - 3, rect[1] + rect[3] - 18, WHITE, 13, True,
                              "right")
                if stack.enchantments:
                    app._rect(rect[0] + 3, rect[1] + 3, 7, 7, (190, 110, 255))
            if self.labels and slot < len(self.labels):
                app._text(self.labels[slot], rect[0] + rect[2] / 2, rect[1] + rect[3] + 1, MUTED, 10, False, "center")
        rows = (self.count_slots + self.columns - 1) // self.columns
        hint_y = self.slot_rect(app, (rows - 1) * self.columns)[1] + self.SLOT + (24 if self.labels else 12)
        for i, line in enumerate(("Click a slot to edit it · drag an item to another slot",
                                  "Delete empties the slot · a purple corner = enchanted")):
            app._text(line, x + 20, hint_y + i * 18, MUTED, 12)
        sx, sy, sw, sh = self.side(app)
        app._rect(sx - 14, sy - 6, 1, sh + 6, (80, 80, 80))
        if self.choosing:
            self._draw_chooser(app)
        else:
            self._draw_slot_editor(app)
        if self.error:
            app._text(app._fit_text(self.error, w - 600, 12), x + 200, y + h - 36, ERROR, 12)
        self.draw_buttons(app)

    def _draw_slot_editor(self, app):
        sx, sy, sw, sh = self.side(app)
        stack = self.stack()
        app._text(f"Slot {self.selected}" + (f"  ({self.labels[self.selected]})"
                                              if self.labels and self.selected < len(self.labels) else ""),
                  sx, sy + 2, YELLOW, 14, True)
        item_rect = (sx, sy + 28, sw, 56)
        app._rect(*item_rect, (30, 30, 30), border=(120, 120, 120))
        if stack is None:
            app._text("Empty · click to choose an item", sx + 14, sy + 46, MUTED, 13)
            return
        app._button("Empty Slot", (sx + sw - 110, sy, 110, 24), False, color=WHITE)
        app._draw_item_icon(stack.id, sx + 10, sy + 36, 40)
        # The game's own item names: never through the UI's dictionary ("Diamond" is a brush
        # shape there); the Japanese name is on the line below.
        app._text(Raw(app._fit_text(Raw(self.catalog.name(stack.id)), sw - 80, 15, True)), sx + 62, sy + 34,
                  WHITE, 15, True)
        japanese = self.catalog.japanese(stack.id)
        app._text(app._fit_text((japanese + "  ·  " if japanese else "") + stack.id + "  ·  click to change",
                                sw - 72, 11), sx + 62, sy + 58, MUTED, 11)
        app._text("Count", sx, sy + 106, WHITE, 13)
        _draw_box(app, self.count, (sx + 70, sy + 100, 70, 28), self.focus is self.count)
        app._small_button("−", (sx + 146, sy + 100, 30, 28))
        app._small_button("+", (sx + 180, sy + 100, 30, 28))
        limit = items.max_stack(stack.id, stack.raw)
        app._small_button(f"{limit}", (sx + 216, sy + 100, 50, 28))
        app._text(f"stacks to {limit}", sx + 276, sy + 106, MUTED, 12)
        app._text("Name", sx, sy + 146, WHITE, 13)
        _draw_box(app, self.name, (sx + 70, sy + 140, sw - 70, 28), self.focus is self.name)
        book = stack.enchant_key() == "stored_enchantments"
        app._text("Stored enchantments (book)" if book else "Enchantments", sx, sy + 188, YELLOW, 13, True)
        for i, (enchant, level) in enumerate(stack.enchantments[:10]):
            ry = sy + 214 + i * 30
            maximum = self.catalog.enchantments.get(enchant)
            app._text(Raw(app._fit_text(Raw(self.catalog.name(enchant)), sw - 150, 13)), sx + 4, ry + 5, WHITE, 13)
            over = maximum is not None and level > maximum
            app._small_button("−", (sx + sw - 130, ry, 30, 26))
            app._text(_roman(level), sx + sw - 82, ry + 5, ERROR if over else YELLOW, 13, True, "center")
            app._small_button("+", (sx + sw - 64, ry, 30, 26))
            app._small_button("✕", (sx + sw - 30, ry, 30, 26))
        if len(stack.enchantments) < 10:
            ry = sy + 214 + len(stack.enchantments) * 30
            app._small_button("+ Add enchantment…", (sx, ry, 200, 28))
        if any(self.catalog.enchantments.get(e, 255) < l for e, l in stack.enchantments):
            app._text("Red levels are above the game's normal maximum", sx, sy + sh - 22, ERROR, 11)

    def _draw_chooser(self, app):
        sx, sy, sw, sh = self.side(app)
        app._text("Choose an item" if self.choosing == "item" else "Add an enchantment", sx, sy + 4, YELLOW, 14, True)
        app._button("Back", (sx + sw - 90, sy, 90, 26), False, color=WHITE)
        _draw_box(app, self.search, (sx, sy + 34, sw, 28), self.focus is self.search)
        rows, count = self.list_rows(app)
        for rect, index in rows:
            entry = self.results[index]
            if index == self.list_selected:
                app._rect(*rect, (60, 60, 30), border=YELLOW)
            if self.choosing == "item":
                app._draw_item_icon(entry, rect[0] + 4, rect[1] + 2, 20)
                label = self.catalog.name(entry)
            else:
                label = f"{self.catalog.name(entry)}  (max {_roman(self.catalog.enchantments.get(entry, 1))})"
            app._text(Raw(app._fit_text(Raw(label), rect[2] * 0.55, 13)), rect[0] + 30, rect[1] + 3, WHITE, 13)
            app._text(app._fit_text(self.catalog.japanese(entry), rect[2] * 0.4 - 10, 12),
                      rect[0] + rect[2] - 6, rect[1] + 4, MUTED, 12, False, "right")
        if not self.results:
            app._text("Nothing matches", sx + 4, sy + 74, MUTED, 13)
        elif len(self.results) > count:
            app._text(f"{len(self.results):,} found · wheel scrolls", sx, sy + sh - 18, MUTED, 11)

    # ---- input ----

    def event(self, app, event):
        if event.type == pygame.KEYDOWN:
            if event.key == pygame.K_ESCAPE:
                if self.choosing:
                    self._stop_choosing()
                elif self.focus is not None:
                    self._store_fields()
                    self.focus = None
                else:
                    self.finish(None)
            elif self.choosing and event.key in (pygame.K_UP, pygame.K_DOWN, pygame.K_PAGEUP, pygame.K_PAGEDOWN):
                _rows, count = self.list_rows(app)
                step = {pygame.K_UP: -1, pygame.K_DOWN: 1, pygame.K_PAGEUP: -count, pygame.K_PAGEDOWN: count}[event.key]
                self.list_selected = max(0, min(len(self.results) - 1, self.list_selected + step))
                self.scroll = min(max(self.scroll, self.list_selected - count + 1), self.list_selected)
            elif event.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
                if self.choosing:
                    self.choose(self.list_selected)
                else:
                    self._store_fields()
                    self.focus = None
            elif self.focus is not None:
                before = self.focus.text
                self.focus.key(event)
                if self.focus is self.search and self.search.text != before:
                    self._refresh_results()
            elif event.key in (pygame.K_DELETE, pygame.K_BACKSPACE):
                self.clear_slot()
            elif event.key in (pygame.K_LEFT, pygame.K_RIGHT, pygame.K_UP, pygame.K_DOWN):
                step = {pygame.K_LEFT: -1, pygame.K_RIGHT: 1, pygame.K_UP: -self.columns,
                        pygame.K_DOWN: self.columns}[event.key]
                target = self.selected + step
                if 0 <= target < self.count_slots:
                    self.select_slot(target)
        elif event.type == pygame.TEXTINPUT and self.focus is not None:
            if self.focus is self.count and not event.text.isdigit():
                return
            self.focus.type(event.text)
            if self.focus is self.search:
                self._refresh_results()
        elif event.type == pygame.MOUSEBUTTONDOWN and event.button in (4, 5):
            if self.choosing:
                _rows, count = self.list_rows(app)
                self.scroll = max(0, min(max(0, len(self.results) - count), self.scroll + (3 if event.button == 5 else -3)))
        elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            if self.click_buttons(app, event.pos):
                return
            for slot in range(self.count_slots):
                if app._inside(self.slot_rect(app, slot), event.pos):
                    self.select_slot(slot)
                    self.drag_from = slot if slot in self.slots else None
                    return
            if self.choosing:
                for rect, index in self.list_rows(app)[0]:
                    if app._inside(rect, event.pos):
                        now = pygame.time.get_ticks()
                        if index == self.list_selected and now - getattr(self, "_last_click", -9999) < 450:
                            self.choose(index)
                        else:
                            self.list_selected = index
                            self.choose(index)  # one click is enough here
                        self._last_click = now
                        return
            for rect, action in self.controls(app):
                if app._inside(rect, event.pos):
                    if isinstance(action, str):
                        self.focus = getattr(self, action)
                    else:
                        if self.focus in (self.count, self.name):
                            self._store_fields()
                        self.focus = self.search if self.choosing else None
                        action()
                    return
            if self.focus in (self.count, self.name):
                self._store_fields()
            if not self.choosing:
                self.focus = None
        elif event.type == pygame.MOUSEBUTTONUP and event.button == 1 and self.drag_from is not None:
            source, self.drag_from = self.drag_from, None
            for slot in range(self.count_slots):
                if slot != source and app._inside(self.slot_rect(app, slot), event.pos):
                    self.move_slot(source, slot)
                    return


def _roman(level):
    numerals = ((10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I"))
    if not 1 <= level <= 10:
        return str(level)
    out = ""
    for value, mark in numerals:
        while level >= value:
            out += mark
            level -= value
    return out


# ---------------------------------------------------------------- icons

class ItemIconsMixin:
    """Item icons for the container editor: the item's own texture from the
    game, the block's icon for block items, else a lettered tile."""

    def _item_catalog(self):
        catalog = getattr(self, "_items_catalog", None)
        if catalog is None:
            from daiku.pygame_app import BLOCK_CATALOG
            catalog = self._items_catalog = items.ItemCatalog(self.minecraft_textures.jar_path, BLOCK_CATALOG)
        return catalog

    def _draw_item_icon(self, item_id, x, y, size):
        cache = self.__dict__.setdefault("_item_icons", {})
        if item_id not in cache:
            cache[item_id] = None
            try:
                source = self._item_catalog().icon_source(item_id)
            except Exception:
                source = None
            if source is not None and source[0] == "texture":
                try:
                    surface = items.png_surface(source[1])
                    texture = glGenTextures(1)
                    glBindTexture(GL_TEXTURE_2D, texture)
                    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_NEAREST)
                    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_NEAREST)
                    data = pygame.image.tostring(surface, "RGBA", True)
                    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, surface.get_width(), surface.get_height(), 0,
                                 GL_RGBA, GL_UNSIGNED_BYTE, data)
                    cache[item_id] = ("texture", texture)
                except Exception:
                    cache[item_id] = None
            elif source is not None:
                cache[item_id] = source
        icon = cache[item_id]
        if icon is None:
            name = item_id.partition(":")[2] or item_id
            self._rect(x, y, size, size, (70, 60, 90), border=(120, 110, 140))
            self._text(name[:2].upper(), x + size / 2, y + size / 2 - 8, WHITE, 12, True, "center")
        elif icon[0] == "block":
            self._draw_block_cube(icon[1], x + size / 2, y + size / 2, size * 0.9)
        else:
            glEnable(GL_TEXTURE_2D)
            glBindTexture(GL_TEXTURE_2D, icon[1])
            glEnable(GL_ALPHA_TEST)
            glAlphaFunc(GL_GREATER, 0.1)
            glColor4f(1, 1, 1, 1)
            glBegin(GL_QUADS)
            glTexCoord2f(0, 1); glVertex2f(x, y)
            glTexCoord2f(1, 1); glVertex2f(x + size, y)
            glTexCoord2f(1, 0); glVertex2f(x + size, y + size)
            glTexCoord2f(0, 0); glVertex2f(x, y + size)
            glEnd()
            glDisable(GL_ALPHA_TEST)
            glDisable(GL_TEXTURE_2D)
