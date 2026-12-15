"""The editor's world tools: block info and Pick Block, Analyze, Edit NBT,
world info (level.dat), the Biome and Chunk tools, whole-dimension Replace,
and crash recovery. A mixin of PygameEditor, like the schematic library.

Dialogs here are in-window (drawn over the editor) and modal: _run_dialog
keeps the window drawing while one is open and returns its result.
"""
from __future__ import annotations

import copy
import math
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog

import nbtlib
import pygame

from daiku.editing import world_ops
from daiku.i18n import Raw, tr
from daiku.editing.bulk import BulkChanges
from daiku.editing.session import WORLD_HEIGHT
from daiku.storage import recovery
from daiku.world.chunk import BlockState

YELLOW = (244, 239, 0)
WHITE = (237, 237, 237)
MUTED = (155, 155, 155)
LINK = (177, 177, 255)
ERROR = (255, 140, 100)
PANEL = (20, 22, 20, 248)

FALLBACK_BIOMES = (
    "minecraft:plains", "minecraft:sunflower_plains", "minecraft:forest", "minecraft:flower_forest",
    "minecraft:birch_forest", "minecraft:dark_forest", "minecraft:taiga", "minecraft:snowy_plains",
    "minecraft:desert", "minecraft:savanna", "minecraft:jungle", "minecraft:swamp", "minecraft:mangrove_swamp",
    "minecraft:badlands", "minecraft:mushroom_fields", "minecraft:cherry_grove", "minecraft:meadow",
    "minecraft:ocean", "minecraft:deep_ocean", "minecraft:warm_ocean", "minecraft:frozen_ocean",
    "minecraft:river", "minecraft:beach", "minecraft:the_void", "minecraft:nether_wastes",
    "minecraft:crimson_forest", "minecraft:warped_forest", "minecraft:soul_sand_valley",
    "minecraft:basalt_deltas", "minecraft:the_end", "minecraft:end_highlands", "minecraft:pale_garden")


# ---------------------------------------------------------------- text box

class TextBox:
    """One line of editable text: typing, Backspace, Ctrl+Backspace clears,
    Ctrl+V pastes, Ctrl+C copies the whole text."""

    def __init__(self, text="", placeholder=""):
        self.text, self.placeholder = text, placeholder

    def key(self, event) -> bool:
        if event.key == pygame.K_BACKSPACE:
            self.text = "" if event.mod & pygame.KMOD_CTRL else self.text[:-1]
            return True
        if event.key == pygame.K_v and event.mod & pygame.KMOD_CTRL:
            pasted = _clipboard_text()
            if pasted:
                self.text += pasted.replace("\r", "").replace("\n", " ")
            return True
        if event.key == pygame.K_c and event.mod & pygame.KMOD_CTRL:
            _set_clipboard_text(self.text)
            return True
        return False

    def type(self, text):
        self.text += text


def _biome_label(biome_id):
    """The game's name of a biome in the UI language, else its bare id."""
    from daiku import game_names
    return game_names.biome(biome_id) or biome_id.replace("minecraft:", "")


def _clipboard_text():
    try:
        root = tk.Tk()
        root.withdraw()
        try:
            return root.clipboard_get()
        finally:
            root.destroy()
    except Exception:
        return ""


def _set_clipboard_text(text):
    try:
        root = tk.Tk()
        root.withdraw()
        root.clipboard_clear()
        root.clipboard_append(text)
        root.update()
        root.destroy()
    except Exception:
        pass


# ---------------------------------------------------------------- NBT helpers

_TYPE_NAMES = ((nbtlib.ByteArray, "byte[]"), (nbtlib.IntArray, "int[]"), (nbtlib.LongArray, "long[]"),
               (nbtlib.Compound, "compound"), (nbtlib.List, "list"), (nbtlib.String, "string"),
               (nbtlib.Byte, "byte"), (nbtlib.Short, "short"), (nbtlib.Int, "int"), (nbtlib.Long, "long"),
               (nbtlib.Float, "float"), (nbtlib.Double, "double"))


def tag_type(tag) -> str:
    for cls, name in _TYPE_NAMES:
        if isinstance(tag, cls):
            return name
    return type(tag).__name__


def is_container(tag) -> bool:
    return isinstance(tag, (nbtlib.Compound, nbtlib.List, nbtlib.ByteArray, nbtlib.IntArray, nbtlib.LongArray))


def children(tag):
    if isinstance(tag, nbtlib.Compound):
        return list(tag.items())
    if isinstance(tag, (nbtlib.List, nbtlib.ByteArray, nbtlib.IntArray, nbtlib.LongArray)):
        return list(enumerate(tag))
    return []


def preview(tag) -> str:
    if isinstance(tag, nbtlib.Compound):
        return f"{len(tag)} entries"
    if isinstance(tag, (nbtlib.List, nbtlib.ByteArray, nbtlib.IntArray, nbtlib.LongArray)):
        return f"{len(tag)} items"
    if isinstance(tag, nbtlib.String):
        return '"' + str(tag) + '"'
    return str(tag.unpack() if hasattr(tag, "unpack") else tag)


def edit_text(tag) -> str:
    """What the value box shows: plain text for strings and numbers, SNBT
    for compounds, lists and arrays."""
    if isinstance(tag, nbtlib.String):
        return str(tag)
    if is_container(tag):
        return nbtlib.serialize_tag(tag, compact=True)
    return str(tag.unpack())


def parse_value(text, like):
    """The text as a tag of the same type as ``like`` (numbers keep their
    type; strings take the text as it is); containers are SNBT."""
    text = text.strip() if not isinstance(like, nbtlib.String) else text
    if isinstance(like, nbtlib.String):
        return nbtlib.String(text)
    if isinstance(like, (nbtlib.Byte, nbtlib.Short, nbtlib.Int, nbtlib.Long)):
        stripped = text.rstrip("bBsSlL")
        if stripped.lower() in ("true", "false"):
            return type(like)(1 if stripped.lower() == "true" else 0)
        return type(like)(int(stripped))
    if isinstance(like, (nbtlib.Float, nbtlib.Double)):
        return type(like)(float(text.rstrip("fFdD")))
    value = nbtlib.parse_nbt(text)
    if type(value) is not type(like) and not (isinstance(like, nbtlib.List) and isinstance(value, nbtlib.List)):
        raise ValueError(f"expected a {tag_type(like)} (SNBT), got a {tag_type(value)}")
    return value


def get_path(root, path):
    tag = root
    for key in path:
        tag = tag[key]
    return tag


# ---------------------------------------------------------------- dialogs

class Dialog:
    """Base: a box in the middle of the window. ``result`` set to a tuple
    ends the dialog: (value,)."""
    title = ""
    width, height = 720, 560
    result = None

    def rect(self, app):
        w, h = app.size
        bw, bh = min(self.width, w - 40), min(self.height, h - 60)
        return (int((w - bw) / 2), int((h - bh) / 2), int(bw), int(bh))

    def finish(self, value=None):
        self.result = (value,)

    def draw_frame(self, app):
        x, y, w, h = self.rect(app)
        app._rect(0, 0, app.size[0], app.size[1], (0, 0, 0, 120))
        app._rect(x, y, w, h, PANEL, border=(110, 110, 110))
        app._text(self.title, x + 16, y + 12, YELLOW, 17, True)
        return x, y, w, h

    def buttons(self, app):
        """[(label, rect, action, accent)]"""
        return []

    def draw_buttons(self, app):
        for label, rect, _action, accent in self.buttons(app):
            app._button(label, rect, accent)

    def click_buttons(self, app, pos) -> bool:
        for _label, rect, action, _accent in self.buttons(app):
            if app._inside(rect, pos):
                action()
                return True
        return False

    def draw(self, app):
        self.draw_frame(app)
        self.draw_buttons(app)

    def event(self, app, event):
        if event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
            self.finish(None)
        elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            self.click_buttons(app, event.pos)


class ListDialog(Dialog):
    """Pick one line of a list (double-click, or select and OK)."""

    def __init__(self, title, lines, note=""):
        self.title, self.lines, self.note = title, list(lines), note
        self.selected, self.scroll, self.last_click = 0, 0, (0, -1)
        self.width, self.height = 640, 520

    def rows(self, app):
        x, y, w, h = self.rect(app)
        top, count = y + 48, max(1, (h - 120) // 24)
        return [((x + 16, top + i * 24, w - 44, 22), self.scroll + i)
                for i in range(min(count, len(self.lines) - self.scroll))], count

    def track(self, app):
        x, y, w, h = self.rect(app)
        count = max(1, (h - 120) // 24)
        return (x + w - 20, y + 48, 6, count * 24 - 2)

    def set_scroll(self, value):
        self.scroll = value

    ok_label = "Open"

    def buttons(self, app):
        x, y, w, h = self.rect(app)
        return [("Cancel", (x + w - 236, y + h - 46, 104, 34), lambda: self.finish(None), False),
                (self.ok_label, (x + w - 120, y + h - 46, 104, 34), lambda: self.finish(self.selected), True)]

    def draw(self, app):
        x, y, w, h = self.draw_frame(app)
        rows, _count = self.rows(app)
        for rect, index in rows:
            if index == self.selected:
                app._rect(*rect, (60, 60, 30), border=YELLOW)
            app._text(app._fit_text(self.lines[index], rect[2] - 12, 13), rect[0] + 6, rect[1] + 2, WHITE, 13)
        app._draw_scrollbar(self.track(app), len(self.lines), _count, self.scroll)
        if self.note:
            app._text(self.note, x + 16, y + h - 38, MUTED, 12)
        self.draw_buttons(app)

    def event(self, app, event):
        if event.type == pygame.KEYDOWN:
            if event.key == pygame.K_ESCAPE:
                self.finish(None)
            elif event.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
                self.finish(self.selected)
            elif event.key in (pygame.K_UP, pygame.K_DOWN):
                self.selected = max(0, min(len(self.lines) - 1, self.selected + (1 if event.key == pygame.K_DOWN else -1)))
                _rows, count = self.rows(app)
                self.scroll = min(max(self.scroll, self.selected - count + 1), self.selected)
        elif event.type == pygame.MOUSEBUTTONDOWN and event.button in (4, 5):
            _rows, count = self.rows(app)
            self.scroll = max(0, min(len(self.lines) - count, self.scroll + (3 if event.button == 5 else -3)))
        elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            if self.click_buttons(app, event.pos):
                return
            if app._scrollbar_press(event.pos, self.track(app), len(self.lines), self.rows(app)[1],
                                    self.scroll, self.set_scroll):
                return
            for rect, index in self.rows(app)[0]:
                if app._inside(rect, event.pos):
                    now = pygame.time.get_ticks()
                    if self.last_click[1] == index and now - self.last_click[0] < 400:
                        self.finish(index)
                    self.selected, self.last_click = index, (now, index)


class NbtEditorDialog(Dialog):
    """MCEdit-style NBT editor: a tree of the tag; the selected value is
    edited in the box below (numbers and text as they are, compounds and
    lists as SNBT). Nothing reaches the world until Apply."""

    def __init__(self, title, root, note=""):
        self.title, self.note = title, note
        self.root = copy.deepcopy(root)
        self.expanded = {()}
        self.selected = ()
        self.scroll = 0
        self.value = TextBox()
        self.add_name = TextBox(placeholder="name")
        self.add_value = TextBox(placeholder='value as SNBT: 1b  5  2.5f  "text"  {a:1}  [1,2]')
        self.adding = False
        self.focus = self.value
        self.error = ""
        self.changed = False
        self.width, self.height = 980, 760
        self._load_value()

    # tree
    def flat(self):
        rows = []

        def walk(tag, path, depth):
            for key, child in children(tag):
                child_path = path + (key,)
                rows.append((child_path, key, child, depth))
                if is_container(child) and child_path in self.expanded:
                    walk(child, child_path, depth + 1)
        rows.append(((), "(root)", self.root, 0))
        if () in self.expanded:
            walk(self.root, (), 1)
        return rows

    def tree_rect(self, app):
        x, y, w, h = self.rect(app)
        bottom = y + h - (190 if self.adding else 150)
        return (x + 16, y + 44, w - 32, bottom - (y + 44))

    def visible(self, app):
        return max(1, self.tree_rect(app)[3] // 22)

    def _load_value(self):
        try:
            self.value.text = edit_text(get_path(self.root, self.selected))
        except (KeyError, IndexError):
            self.selected = ()
            self.value.text = edit_text(self.root)

    def select(self, path):
        self.selected = path
        self.error = ""
        self._load_value()

    # actions
    def set_value(self):
        tag = get_path(self.root, self.selected)
        try:
            new = parse_value(self.value.text, tag)
        except Exception as problem:
            self.error = f"Not set: {problem}"
            return False
        if not self.selected:
            if not isinstance(new, nbtlib.Compound):
                self.error = "The root must stay a compound"
                return False
            self.root = new
        else:
            parent = get_path(self.root, self.selected[:-1])
            try:
                parent[self.selected[-1]] = new
            except Exception as problem:
                self.error = f"Not set: {problem}"
                return False
        self.changed, self.error = True, ""
        self._load_value()
        return True

    def delete(self):
        if not self.selected:
            self.error = "The root cannot be deleted"
            return
        parent = get_path(self.root, self.selected[:-1])
        del parent[self.selected[-1]]
        self.changed = True
        rows = [row[0] for row in self.flat()]
        self.select(self.selected[:-1] if self.selected[:-1] in rows else ())

    def target_container(self):
        tag = get_path(self.root, self.selected)
        if isinstance(tag, (nbtlib.Compound, nbtlib.List)):
            return self.selected, tag
        return self.selected[:-1], get_path(self.root, self.selected[:-1])

    def add(self):
        path, container = self.target_container()
        try:
            value = nbtlib.parse_nbt(self.add_value.text)
            if isinstance(container, nbtlib.Compound):
                name = self.add_name.text.strip()
                if not name:
                    raise ValueError("give the new entry a name")
                if name in container:
                    raise ValueError(f"{name} is already there")
                container[name] = value
                new_path = path + (name,)
            else:
                container.append(value)
                new_path = path + (len(container) - 1,)
        except Exception as problem:
            self.error = f"Not added: {problem}"
            return
        self.changed, self.adding = True, False
        self.expanded.add(path)
        self.add_name.text = self.add_value.text = ""
        self.focus = self.value
        self.select(new_path)

    def apply(self):
        if self.focus is self.value and self.value.text != edit_text(get_path(self.root, self.selected)):
            if not self.set_value():
                return
        self.finish(self.root if self.changed else None)

    def toggle(self, path):
        if path in self.expanded:
            self.expanded.discard(path)
        else:
            self.expanded.add(path)

    # drawing
    def buttons(self, app):
        x, y, w, h = self.rect(app)
        by = y + h - 46
        out = [("Set (Enter)", (x + 16, by, 120, 34), self.set_value, False),
               ("Delete", (x + 144, by, 90, 34), self.delete, False),
               ("Add…" if not self.adding else "Add it", (x + 242, by, 100, 34),
                (lambda: self.add()) if self.adding else self._start_add, self.adding),
               ("Cancel", (x + w - 236, by, 104, 34), lambda: self.finish(None), False),
               ("Apply", (x + w - 120, by, 104, 34), self.apply, True)]
        return out

    def _start_add(self):
        self.adding = True
        _path, container = self.target_container()
        self.focus = self.add_name if isinstance(container, nbtlib.Compound) else self.add_value

    def field_rects(self, app):
        x, y, w, h = self.rect(app)
        rects = {"value": (x + 16, y + h - (138 if self.adding else 98), w - 32, 28)}
        if self.adding:
            rects["add_name"] = (x + 16, y + h - 86, 200, 28)
            rects["add_value"] = (x + 224, y + h - 86, w - 240, 28)
        return rects

    def draw(self, app):
        x, y, w, h = self.draw_frame(app)
        if self.note:
            app._text(self.note, x + w - 16, y + 16, MUTED, 12, False, "right")
        tx, ty, tw, th = self.tree_rect(app)
        app._rect(tx, ty, tw, th, (12, 14, 12, 255), border=(70, 70, 70))
        rows = self.flat()
        count = self.visible(app)
        self.scroll = max(0, min(self.scroll, len(rows) - count))
        for i, (path, key, tag, depth) in enumerate(rows[self.scroll:self.scroll + count]):
            ry = ty + 2 + i * 22
            if path == self.selected:
                app._rect(tx + 2, ry, tw - 4, 21, (60, 60, 30), border=YELLOW)
            ix = tx + 8 + depth * 18
            if is_container(tag) and children(tag):
                app._text("▼" if path in self.expanded else "▶", ix, ry + 2, MUTED, 11)
            # Keys, types and values are the game's data: never translated.
            name = Raw(str(key) if not isinstance(key, int) else f"[{key}]")
            app._text(name, ix + 16, ry + 2, WHITE, 13, True)
            kind = Raw(tag_type(tag))
            name_w = app._text_width(name, 13, True)
            app._text(kind, ix + 24 + name_w, ry + 3, LINK, 11)
            vx = ix + 34 + name_w + app._text_width(kind, 11)
            app._text(Raw(app._fit_text(Raw(preview(tag)), tx + tw - 12 - vx, 13)), vx, ry + 2, (200, 200, 200), 13)
        app._draw_scrollbar(self.track(app), len(rows), count, self.scroll)
        fields = self.field_rects(app)
        label = f"Value of {self._path_label()}  ({tag_type(get_path(self.root, self.selected))})"
        app._text(label, fields["value"][0], fields["value"][1] - 18, MUTED, 12)
        self._draw_box(app, self.value, fields["value"])
        if self.adding:
            _path, container = self.target_container()
            where = "new entry" if isinstance(container, nbtlib.Compound) else "new item (appended)"
            app._text(f"Add a {where} to {self._path_label(_path)}", fields["add_name"][0],
                      fields["add_name"][1] - 18, MUTED, 12)
            if isinstance(container, nbtlib.Compound):
                self._draw_box(app, self.add_name, fields["add_name"])
            self._draw_box(app, self.add_value, fields["add_value"])
        if self.error:  # between the edit buttons and Cancel / Apply
            app._text(app._fit_text(self.error, w - 600, 12), x + 352, y + h - 38, ERROR, 12)
        self.draw_buttons(app)

    def track(self, app):
        tx, ty, tw, th = self.tree_rect(app)
        return (tx + tw - 7, ty + 1, 5, th - 2)

    def set_scroll(self, value):
        self.scroll = value

    def _path_label(self, path=None):
        path = self.selected if path is None else path
        return "root" if not path else "".join(f"[{p}]" if isinstance(p, int) else f".{p}" for p in path).lstrip(".")

    def _draw_box(self, app, box, rect):
        focused = box is self.focus
        app._rect(*rect, (28, 28, 28), border=YELLOW if focused else (110, 110, 110))
        caret = "|" if focused and pygame.time.get_ticks() // 500 % 2 == 0 else ""
        if box.text or focused:
            shown = box.text
            while shown and app._text_width(shown + caret, 13) > rect[2] - 12:
                shown = shown[1:]  # keep the end, where typing happens, in view
            app._text(shown + caret, rect[0] + 6, rect[1] + 5, WHITE, 13)
        else:
            app._text(box.placeholder, rect[0] + 6, rect[1] + 5, MUTED, 13)

    # input
    def event(self, app, event):
        if event.type == pygame.KEYDOWN:
            if event.key == pygame.K_ESCAPE:
                if self.adding:
                    self.adding, self.focus = False, self.value
                else:
                    self.finish(None)
            elif event.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
                if self.focus in (self.add_name, self.add_value):
                    self.add()
                else:
                    self.set_value()
            elif event.key in (pygame.K_UP, pygame.K_DOWN, pygame.K_PAGEUP, pygame.K_PAGEDOWN):
                rows = [row[0] for row in self.flat()]
                step = {pygame.K_UP: -1, pygame.K_DOWN: 1, pygame.K_PAGEUP: -10, pygame.K_PAGEDOWN: 10}[event.key]
                index = max(0, min(len(rows) - 1, rows.index(self.selected) + step))
                self.select(rows[index])
                count = self.visible(app)
                self.scroll = min(max(self.scroll, index - count + 1), index)
            elif event.key in (pygame.K_LEFT, pygame.K_RIGHT) and not (event.mod & pygame.KMOD_CTRL):
                if event.key == pygame.K_RIGHT:
                    self.expanded.add(self.selected)
                else:
                    self.expanded.discard(self.selected)
            else:
                self.focus.key(event)
        elif event.type == pygame.TEXTINPUT:
            self.focus.type(event.text)
        elif event.type == pygame.MOUSEBUTTONDOWN and event.button in (4, 5):
            self.scroll = max(0, self.scroll + (3 if event.button == 5 else -3))
        elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            if self.click_buttons(app, event.pos):
                return
            if app._scrollbar_press(event.pos, self.track(app), len(self.flat()), self.visible(app),
                                    self.scroll, self.set_scroll):
                return
            for name, rect in self.field_rects(app).items():
                if app._inside(rect, event.pos):
                    self.focus = getattr(self, name)
                    return
            tx, ty, tw, th = self.tree_rect(app)
            if app._inside((tx, ty, tw, th), event.pos):
                rows = self.flat()
                index = self.scroll + int((event.pos[1] - ty - 2) // 22)
                if 0 <= index < len(rows):
                    path, _key, tag, depth = rows[index]
                    arrow_x = tx + 8 + depth * 18
                    if is_container(tag) and arrow_x - 4 <= event.pos[0] <= arrow_x + 14:
                        self.toggle(path)
                    elif path == self.selected and is_container(tag):
                        self.toggle(path)
                    self.select(path)
                    self.focus = self.value


class AnalyzeDialog(Dialog):
    """MCEdit's Analyze: the blocks (and block entities, entities) of the
    selection with counts, sortable by count; Save CSV writes the list."""

    def __init__(self, title, blocks, block_entities, entities, label_of, on_save, on_pick):
        self.title = title
        total = sum(blocks.values()) or 1
        self.tabs = {
            "Blocks": [(label_of(state), count, f"{count * 100 / total:.2f}%", state)
                       for state, count in sorted(blocks.items(), key=lambda item: (-item[1], item[0].name))],
            "Block entities": [(name, count, "", None) for name, count in
                               sorted(block_entities.items(), key=lambda item: -item[1])],
            "Entities": [(name, count, "", None) for name, count in sorted(entities.items(), key=lambda item: -item[1])],
        }
        self.tab = "Blocks"
        self.scroll = 0
        self.on_save, self.on_pick = on_save, on_pick
        self.summary = (f"{sum(blocks.values()):,} blocks · {len(blocks):,} kinds · "
                        f"{sum(block_entities.values()):,} block entities · {sum(entities.values()):,} entities")
        self.width, self.height = 760, 680

    def rows_rect(self, app):
        x, y, w, h = self.rect(app)
        return (x + 16, y + 100, w - 32, h - 160)

    def buttons(self, app):
        x, y, w, h = self.rect(app)
        out = [("Save CSV…", (x + 16, y + h - 46, 130, 34), self.on_save, False),
               ("Close", (x + w - 120, y + h - 46, 104, 34), lambda: self.finish(None), True)]
        for i, name in enumerate(self.tabs):
            out.append((f"{name} ({len(self.tabs[name])})", (x + 16 + i * 200, y + 60, 192, 30),
                        lambda n=name: self._set_tab(n), name == self.tab))
        return out

    def _set_tab(self, name):
        self.tab, self.scroll = name, 0

    def draw(self, app):
        x, y, w, h = self.draw_frame(app)
        app._text(self.summary, x + 16, y + 38, MUTED, 12)
        rx, ry, rw, rh = self.rows_rect(app)
        app._rect(rx, ry, rw, rh, (12, 14, 12, 255), border=(70, 70, 70))
        rows = self.tabs[self.tab]
        count = max(1, rh // 22)
        self.scroll = max(0, min(self.scroll, len(rows) - count))
        for i, (name, number, share, _state) in enumerate(rows[self.scroll:self.scroll + count]):
            ty = ry + 3 + i * 22
            app._text(app._fit_text(name, rw - 220, 13), rx + 8, ty, WHITE, 13)
            app._text(f"{number:,}", rx + rw - 90, ty, YELLOW, 13, True, "right")
            app._text(share, rx + rw - 10, ty, MUTED, 12, False, "right")
        app._draw_scrollbar(self.track(app), len(rows), count, self.scroll)
        if not rows:
            app._text("None", rx + 8, ry + 6, MUTED, 13)
        if self.tab == "Blocks":
            app._text("Double-click a block: it becomes the Fill tool's block", x + 160, y + h - 36, MUTED, 12)
        self.draw_buttons(app)

    def track(self, app):
        rx, ry, rw, rh = self.rows_rect(app)
        return (rx + rw - 7, ry + 1, 5, rh - 2)

    def set_scroll(self, value):
        self.scroll = value

    def event(self, app, event):
        if event.type == pygame.MOUSEBUTTONDOWN and event.button in (4, 5):
            self.scroll = max(0, self.scroll + (3 if event.button == 5 else -3))
        elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            if self.click_buttons(app, event.pos):
                return
            rx, ry, rw, rh = self.rows_rect(app)
            if app._scrollbar_press(event.pos, self.track(app), len(self.tabs[self.tab]), max(1, rh // 22),
                                    self.scroll, self.set_scroll):
                return
            index = self.scroll + int((event.pos[1] - ry - 3) // 22)
            rows = self.tabs[self.tab]
            if app._inside((rx, ry, rw, rh), event.pos) and 0 <= index < len(rows) and rows[index][3] is not None:
                now = pygame.time.get_ticks()
                if getattr(self, "_last", (0, -1))[1] == index and now - self._last[0] < 400:
                    self.on_pick(rows[index][3])
                    self.finish(None)
                self._last = (now, index)
        else:
            super().event(app, event)


class WorldInfoDialog(Dialog):
    """World settings kept in level.dat: name, game mode, difficulty, time,
    weather, cheats, hardcore and the game rules."""

    TIMES = (("Sunrise", 0), ("Noon", 6000), ("Sunset", 12000), ("Midnight", 18000))

    def __init__(self, data):
        self.title = "World Info"
        self.data = copy.deepcopy(data)
        self.name = TextBox(str(self.data.get("LevelName", "")))
        day_time = int(self.data.get("DayTime", 0))
        self.time = TextBox(str(day_time % 24000))
        self.day = day_time // 24000
        self.focus = None
        self.error = ""
        self.scroll = 0
        self.rules, self.modern = world_ops.game_rules(self.data)
        self.rule_boxes = {}
        self.width, self.height = 820, 740
        self.advanced = False

    def _flag(self, key):
        return bool(int(self.data.get(key, 0)))

    def _toggle(self, key):
        self.data[key] = nbtlib.Byte(0 if self._flag(key) else 1)

    def _cycle(self, key, names, offset=0):
        value = (int(self.data.get(key, 0)) - offset + 1) % len(names) + offset
        self.data[key] = type(self.data.get(key, nbtlib.Int(0)))(value)

    def _cycle_weather(self):
        names = world_ops.WEATHER
        world_ops.set_weather(self.data, names[(names.index(world_ops.weather_of(self.data)) + 1) % len(names)])

    def _rule_value(self, name):
        value = self.rules[name]
        if self.modern:
            return value
        return nbtlib.String(str(value))

    def _toggle_rule(self, name):
        value = self.rules[name]
        if isinstance(value, nbtlib.String):
            self.rules[name] = nbtlib.String("false" if str(value) == "true" else "true")
        else:
            self.rules[name] = type(value)(0 if int(value) else 1)

    def _rule_text(self, name):
        value = self.rules[name]
        return str(value) if isinstance(value, nbtlib.String) else str(int(value))

    def _is_bool_rule(self, name):
        value = self.rules[name]
        if isinstance(value, nbtlib.String):
            return str(value) in ("true", "false")
        return isinstance(value, nbtlib.Byte)

    def rows(self, app):
        """[(label, kind, payload)] of the settings, in order."""
        modes = world_ops.GAME_MODES
        out = [("World name", "text", self.name),
               ("Game mode", "cycle", (lambda: self._cycle("GameType", modes), modes[int(self.data.get("GameType", 0)) % 4])),
               ("Difficulty", "cycle", (lambda: self._cycle("Difficulty", world_ops.DIFFICULTIES),
                                        world_ops.DIFFICULTIES[int(self.data.get("Difficulty", 2)) % 4])),
               ("Difficulty locked", "flag", "DifficultyLocked"),
               ("Hardcore", "flag", "hardcore"),
               ("Allow cheats (commands)", "flag", "allowCommands"),
               ("Time of day (0-23999)", "time", self.time),
               ("Weather", "cycle", (self._cycle_weather, world_ops.weather_of(self.data)))]
        return out

    def layout(self, app):
        x, y, w, h = self.rect(app)
        items = []
        for i, (label, kind, payload) in enumerate(self.rows(app)):
            items.append((label, kind, payload, (x + 250, y + 50 + i * 36, 300, 28)))
        rules_top = y + 50 + len(items) * 36 + 30
        return items, (x + 16, rules_top, w - 32, y + h - 60 - rules_top)

    def buttons(self, app):
        x, y, w, h = self.rect(app)
        items, _rules = self.layout(app)
        out = [("Advanced (NBT)…", (x + 16, y + h - 46, 170, 34), self._advanced, False),
               ("Cancel", (x + w - 236, y + h - 46, 104, 34), lambda: self.finish(None), False),
               ("Apply", (x + w - 120, y + h - 46, 104, 34), self.apply, True)]
        for label, kind, payload, rect in items:
            if kind == "cycle":
                out.append((payload[1], rect, payload[0], False))
            elif kind == "flag":
                out.append(("On" if self._flag(payload) else "Off", (rect[0], rect[1], 90, rect[3]),
                            (lambda k=payload: self._toggle(k)), self._flag(payload)))
            elif kind == "time":
                for i, (name, ticks) in enumerate(self.TIMES):
                    out.append((name, (rect[0] + 130 + i * 92, rect[1], 86, rect[3]),
                                (lambda t=ticks: setattr(self.time, "text", str(t))), False))
        return out

    def _advanced(self):
        self.advanced = True
        self.finish("advanced")

    def apply(self):
        try:
            day_time = int(self.time.text.strip() or "0")
            if not 0 <= day_time < 24000:
                raise ValueError
        except ValueError:
            self.error = "Time of day must be a whole number from 0 to 23999"
            return
        for name, box in self.rule_boxes.items():
            value = self.rules[name]
            try:
                number = int(box.text.strip())
            except ValueError:
                self.error = f"{name} must be a whole number"
                return
            self.rules[name] = type(value)(str(number)) if isinstance(value, nbtlib.String) else type(value)(number)
        name = self.name.text.strip()
        if not name:
            self.error = "The world needs a name"
            return
        self.data["LevelName"] = nbtlib.String(name)
        self.data["DayTime"] = nbtlib.Long(self.day * 24000 + day_time)
        self.finish(self.data)

    def rule_rows(self, app):
        _items, (rx, ry, rw, rh) = self.layout(app)
        names = sorted(self.rules.keys(), key=lambda n: n.split(":")[-1])
        per_column, columns = max(1, (rh - 26) // 26), 2
        visible = per_column * columns
        self.scroll = max(0, min(self.scroll, max(0, len(names) - visible)))
        rows = []
        for i, name in enumerate(names[self.scroll:self.scroll + visible]):
            column, row = divmod(i, per_column)
            cx = rx + column * (rw // 2)
            rows.append((name, (cx, ry + 24 + row * 26, rw // 2 - 10, 24)))
        return rows, len(names) > visible

    def draw(self, app):
        x, y, w, h = self.draw_frame(app)
        items, (rx, ry, rw, rh) = self.layout(app)
        for label, kind, payload, rect in items:
            app._text(label, x + 24, rect[1] + 5, WHITE, 14)
            if kind in ("text", "time"):
                box_rect = rect if kind == "text" else (rect[0], rect[1], 120, rect[3])
                focused = payload is self.focus
                app._rect(*box_rect, (28, 28, 28), border=YELLOW if focused else (110, 110, 110))
                caret = "|" if focused and pygame.time.get_ticks() // 500 % 2 == 0 else ""
                app._text(app._fit_text(payload.text, box_rect[2] - 14, 13) + caret, box_rect[0] + 6, box_rect[1] + 5,
                          WHITE, 13)
        app._text(tr("Game rules") + (tr("  (scroll for more)") if self.rule_rows(app)[1] else ""), rx, ry, YELLOW, 14, True)
        for name, rect in self.rule_rows(app)[0]:
            label = name.split(":")[-1]
            app._text(app._fit_text(label, rect[2] - 110, 12), rect[0], rect[1] + 4, WHITE, 12)
            value_rect = (rect[0] + rect[2] - 100, rect[1], 96, rect[3])
            if self._is_bool_rule(name):
                on = (str(self.rules[name]) == "true") if isinstance(self.rules[name], nbtlib.String) \
                    else bool(int(self.rules[name]))
                app._small_button("On" if on else "Off", value_rect, on)
            else:
                box = self.rule_boxes.setdefault(name, TextBox(self._rule_text(name)))
                focused = box is self.focus
                app._rect(*value_rect, (28, 28, 28), border=YELLOW if focused else (110, 110, 110))
                caret = "|" if focused and pygame.time.get_ticks() // 500 % 2 == 0 else ""
                app._text(box.text + caret, value_rect[0] + 6, value_rect[1] + 4, WHITE, 12)
        if self.error:
            app._text(self.error, x + 200, y + h - 38, ERROR, 12)
        self.draw_buttons(app)

    def event(self, app, event):
        if event.type == pygame.KEYDOWN:
            if event.key == pygame.K_ESCAPE:
                self.finish(None)
            elif event.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
                self.apply()
            elif event.key == pygame.K_TAB:
                self.focus = None
            elif self.focus is not None:
                self.focus.key(event)
        elif event.type == pygame.TEXTINPUT and self.focus is not None:
            self.focus.type(event.text)
        elif event.type == pygame.MOUSEBUTTONDOWN and event.button in (4, 5):
            self.scroll = max(0, self.scroll + (4 if event.button == 5 else -4))
        elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            self.focus = None
            if self.click_buttons(app, event.pos):
                return
            items, _rules = self.layout(app)
            for _label, kind, payload, rect in items:
                box_rect = rect if kind == "text" else (rect[0], rect[1], 120, rect[3])
                if kind in ("text", "time") and app._inside(box_rect, event.pos):
                    self.focus = payload
                    return
            for name, rect in self.rule_rows(app)[0]:
                value_rect = (rect[0] + rect[2] - 100, rect[1], 96, rect[3])
                if app._inside(value_rect, event.pos):
                    if self._is_bool_rule(name):
                        self._toggle_rule(name)
                    else:
                        self.focus = self.rule_boxes.setdefault(name, TextBox(self._rule_text(name)))
                    return


# ---------------------------------------------------------------- the mixin

class WorldToolsMixin:
    """Editor methods for the world tools (see the module docstring)."""

    def _init_world_tools(self):
        self.dialog = None
        self.show_block_info = True
        self.block_info = None  # (lines, time) for the block under the cursor
        self.block_info_key = None
        self.block_info_time = 0.0
        self.block_info_stale = False
        self.biome_query = ""
        self.biome_choice = "minecraft:plains"
        self.biome_scroll = 0
        self.world_replace_all = False
        self.chunk_info_key = None
        self.chunk_info = None
        self.autosaver = recovery.Autosaver()

    # ---- dialogs ----

    def _run_dialog(self, dialog):
        """Show a dialog over the editor until it finishes; returns its value."""
        self._release_camera_capture()
        self._unfocus_field()
        self.dialog = dialog
        pygame.key.start_text_input()
        try:
            while dialog.result is None:
                for event in pygame.event.get():
                    if event.type == pygame.QUIT:
                        dialog.finish(None)
                    elif event.type == pygame.VIDEORESIZE:
                        self._event(event)
                    elif event.type == pygame.KEYDOWN and self._global_key(event):
                        pass  # F2 screenshot of the dialog, F3 hide UI
                    elif self._scrollbar_event(event):
                        pass  # dragging a list's scroll bar
                    else:
                        dialog.event(self, event)
                    if dialog.result is not None:
                        break
                self._draw()
                self.clock.tick(60)
        finally:
            self.dialog = None
            pygame.key.stop_text_input()
        return dialog.result[0]

    def _draw_dialog(self):
        if self.dialog is not None:
            self.dialog.draw(self)

    # ---- block info and Pick Block ----

    def _hover_block(self):
        """The block under the mouse (or the reticle while looking around)."""
        if not self.world or self.screen != "editor":
            return None
        pos = (self.size[0] // 2, self.size[1] // 2) if self.camera_locked else pygame.mouse.get_pos()
        if not self.camera_locked and not self._is_scene_point(pos):
            return None
        return self._pick_block(pos)

    def _update_block_info(self):
        now = time.perf_counter()
        if now - self.block_info_time < 0.08:
            return
        self.block_info_time = now
        target = self._hover_block()
        key = (target, self.edit_revision, self.dimension)
        if key == self.block_info_key:
            return
        self.block_info_key = key
        # Over the sky or the UI the last block stays, dimmed: the box does
        # not blink on and off as the cursor crosses gaps.
        self.block_info_stale = target is None
        if target is None:
            if getattr(self, "block_info_where", None) != (self.world.path, self.dimension):
                self.block_info = None  # from another world or dimension
            return
        self.block_info_where = (self.world.path, self.dimension)
        x, y, z = target
        chunk = self._edit_chunk(x >> 4, z >> 4)
        if chunk is None:
            self.block_info_stale = True
            return
        state = chunk.get_block(x & 15, y, z & 15)
        biome = chunk.get_biome(x & 15, y, z & 15)
        data = ""
        for entity in chunk.chunk_tag.get("block_entities") or ():
            try:
                if (int(entity.get("x")), int(entity.get("y")), int(entity.get("z"))) == (x, y, z):
                    data = str(entity.get("id", "data")).replace("minecraft:", "")
                    break
            except (TypeError, ValueError):
                continue
        props = ", ".join(f"{k}={v}" for k, v in state.properties)
        self.block_info = (f"XYZ: {x} / {y} / {z}", self._block_display_name(state.name), props, biome, data)

    BLOCK_INFO_WIDTH = 460

    def _draw_block_info(self):
        if not self.show_block_info or not self.world:
            return
        if self.mesh_cache or not self.mesh_jobs:
            # (Not while the first chunks of a world just opened are on their
            # way: nothing is drawn yet to point at, and looking for the block
            # under the cursor reads chunks here, ahead of the ones to show.)
            self._update_block_info()
        info = self.block_info
        width = max(240, min(self.BLOCK_INFO_WIDTH, self.size[0] - 760))
        bx = self._info_bar_x()  # beside a tall tool panel
        # A fixed box: its size never follows the text, so it does not jump.
        self._rect(bx, 86, width, 42, (0, 0, 0, 170))
        if info is None:
            self._text("Point at a block (world coordinates, as F3 shows)", bx + 10, 97, MUTED, 12)
            return
        where, name, props, biome, data = info
        stale = getattr(self, "block_info_stale", False)
        second = f"Biome: {_biome_label(biome)}" + (f"   ·   {data}: E to edit" if data else "")
        if props:
            second = props + "   ·   " + second
        where_w = self._text_width(where, 13, True)
        self._text(where, bx + 10, 89, (170, 165, 90) if stale else YELLOW, 13, True)
        self._text(self._fit_text(name, width - where_w - 44, 13, True), bx + 10 + where_w + 14, 89,
                   (175, 175, 175) if stale else WHITE, 13, True)
        self._text(self._fit_text(second, width - 20, 12), bx + 10, 108,
                   (145, 145, 145) if stale else (190, 190, 190), 12)

    def _pick_block_under(self, pos, replace=False):
        """MCEdit's Pick Block, for every tool (Alt+click or middle click):
        the block under the cursor becomes the Fill block (Shift: Replace
        with), the brush pattern, or with the Biome tool, the biome."""
        target = self._pick_block(pos)
        if target is None:
            self.status = "No block under the cursor"
            return
        x, y, z = target
        chunk = self._edit_chunk(x >> 4, z >> 4)
        if chunk is None:
            return
        if self.active_tool == "biome":
            self.biome_choice = chunk.get_biome(x & 15, y, z & 15)
            self.status = f"Biome: {self.biome_choice}"
            return
        state = chunk.get_block(x & 15, y, z & 15)
        if self.active_tool == "brush":
            spec = state.name.replace("minecraft:", "")
            if state.properties:
                spec += "[" + ",".join(f"{k}={v}" for k, v in state.properties) + "]"
            self.pattern_text = spec
            self.status = f"Brush pattern: {spec}"
            return
        if self.active_tool == "line":
            self._set_slot_block("line", state)
            return
        slot = "replace" if replace else "fill"
        self._set_slot_block(slot, state)
        self.status = f"Picked {self._block_label(state)} for {'Replace with' if replace else 'Fill / Find'}"

    # ---- Analyze ----

    def _analyze_selection(self):
        if not self.world or not self.selection_world:
            self.status = "Select a region first"
            return
        low, high = self.selection_world
        operation = world_ops.analyze_iter(self._edit_chunk, low, high, WORLD_HEIGHT.get(self.dimension, (-64, 319)))
        blocks = self._run_with_progress("Analyzing...", operation, cancel=True)
        if blocks is None:
            return
        block_entities = world_ops.count_block_entities(self._edit_chunk, low, high)
        try:
            entities = world_ops.count_entities(self.world, self.dimension, low, high)
        except Exception:
            entities = {}

        def save():
            root = tk.Tk()
            root.withdraw()
            try:
                path = filedialog.asksaveasfilename(title=tr("Save the analysis"), defaultextension=".csv",
                                                    filetypes=(("CSV", "*.csv"),), initialfile="analysis.csv",
                                                    parent=root)
            finally:
                root.destroy()
            if path:
                try:
                    world_ops.write_analysis_csv(path, blocks, block_entities, entities, low, high)
                    self.status = f"Analysis saved to {Path(path).name}"
                except OSError as error:
                    self._show_error("Cannot save", str(error))

        def pick(state):
            self._set_slot_block("fill", state)
            self._set_tool("fill")
        size = self.selection_size
        dialog = AnalyzeDialog(f"Analyze · {size}", blocks, block_entities, entities, self._block_label, save, pick)
        self.analyze_dialog = dialog
        self._run_dialog(dialog)

    # ---- Edit NBT (block entities and entities in the selection) ----

    def _edit_nbt_in_selection(self):
        if not self.world or not self.selection_world:
            self.status = "Select a region first (around a chest, sign, mob...)"
            return
        low, high = self.selection_world
        found = []
        for chunk, entity in world_ops.block_entities_in_box(self._edit_chunk, low, high):
            where = f"{int(entity.get('x'))}, {int(entity.get('y'))}, {int(entity.get('z'))}"
            found.append((f"Block · {str(entity.get('id', '?')).replace('minecraft:', '')}  at {where}",
                          ("block", chunk, entity)))
        try:
            entity_list = world_ops.entities_in_box(self.world, self.dimension, low, high)
        except Exception:
            entity_list = []
        for chunk_key, index, entity in entity_list:
            pos = entity.get("Pos", (0, 0, 0))
            name = str(entity.get("id", "?")).replace("minecraft:", "")
            custom = entity.get("CustomName")
            label = f"Entity · {name}" + (f" \"{custom}\"" if custom else "")
            found.append((f"{label}  at {float(pos[0]):.1f}, {float(pos[1]):.1f}, {float(pos[2]):.1f}",
                          ("entity", chunk_key, index, entity)))
        if not found:
            self.status = "No block entities (chests, signs...) or entities in the selection"
            return
        if len(found) == 1:
            choice = 0
        else:
            choice = self._run_dialog(ListDialog(f"Edit NBT · {len(found)} found in the selection",
                                                 [label for label, _item in found],
                                                 "Double-click or Open to edit"))
            if choice is None:
                return
        label, item = found[choice]
        self._edit_nbt_item(label, item)

    # ---- Buttons for what Alt+click and E do: arm, then click a block ----

    PICK_HINTS = {"fill": "Click a block in the world to use it", "replace": "Click a block for Replace with",
                  "pick": "Click a block in the world to use it", "edit": "Click a chest, sign, barrel... to edit it"}

    def _arm_click(self, kind):
        """The next click in the world picks a block (as Alt+click) or opens
        a chest / sign (as E); the same button again or Esc cancels."""
        if getattr(self, "pick_armed", None) == kind:
            self.pick_armed = None
            self.status = "Cancelled"
            return
        self.pick_armed = kind
        self.status = self.PICK_HINTS[kind] + " · Esc cancels"

    def _armed_click(self, pos):
        kind, self.pick_armed = self.pick_armed, None
        if kind == "edit":
            target = self._pick_block(pos)
            if target is None:
                self.status = "No block there"
                return
            self._edit_block_under_cursor(tuple(target))
        else:
            self._pick_block_under(pos, replace=kind == "replace")

    def _edit_block_under_cursor(self, target=None):
        """E: the chest, sign... under the cursor (or the reticle) opens in
        its editor, without making a selection first."""
        target = target or self._hover_block()
        if target is None:
            self.status = "Point at a chest, sign, barrel... and press E to edit it"
            return
        x, y, z = target
        chunk = self._edit_chunk(x >> 4, z >> 4)
        for entity in (chunk.chunk_tag.get("block_entities") or ()) if chunk is not None else ():
            try:
                if (int(entity.get("x")), int(entity.get("y")), int(entity.get("z"))) == target:
                    name = str(entity.get("id", "?")).replace("minecraft:", "")
                    self._edit_nbt_item(f"Block · {name}  at {x}, {y}, {z}", ("block", chunk, entity))
                    return
            except (TypeError, ValueError):
                continue
        state = chunk.get_block(x & 15, y, z & 15) if chunk is not None else None
        self.status = (f"{self._block_label(state) if state else 'This block'} at {x}, {y}, {z} has no data to edit"
                       " (E edits chests, signs, barrels...)")

    def _edit_tag_dialog(self, label, tag, kind, data_version):
        """The friendly editor for a sign or a container, else the NBT tree;
        "Advanced (NBT)…" in a friendly one goes on to the tree."""
        from daiku import items
        from daiku.nbt_editors_ui import ContainerDialog, SignEditorDialog
        title = label.split("  at ")[0].split("· ")[-1].strip()
        where = label.split("  at ")[-1] if "  at " in label else ""
        dialog = None
        try:
            if kind == "block" and items.is_sign(tag):
                dialog = SignEditorDialog(f"{items._title(title)}  at {where}", tag, data_version)
            elif items.is_container(tag):
                dialog = ContainerDialog(f"{items._title(title)}  at {where}", tag, data_version,
                                         self._item_catalog())
        except Exception as problem:  # an odd tag: the tree still edits it
            self.status = f"Opened as NBT ({type(problem).__name__}: {problem})"
            dialog = None
        if dialog is not None:
            result = self._run_dialog(dialog)
            if result != "advanced":
                return result
        return self._run_dialog(NbtEditorDialog(f"Edit NBT · {label}", tag,
                                                "Ctrl+Z undoes it after Apply · Ctrl+S saves"))

    def _edit_nbt_item(self, label, item):
        if item[0] == "block":
            _kind, chunk, entity = item
            data_version = int(chunk.chunk_tag.get("DataVersion", self.world.data_version or 0))
            new = self._edit_tag_dialog(label, entity, "block", data_version)
            if new is None:
                self.status = "NBT not changed"
                return
            change = world_ops.edit_block_entity(chunk, self.dimension, entity, new)
            self._save_edited_chunks({chunk})
        else:
            _kind, chunk_key, index, entity = item
            try:
                data_version = int(self.world.read_entity_chunk(*chunk_key, self.dimension).get(
                    "DataVersion", self.world.data_version or 0))
            except Exception:
                data_version = int(self.world.data_version or 0)
            new = self._edit_tag_dialog(label, entity, "entity", data_version)
            if new is None:
                self.status = "NBT not changed"
                return
            change, positions = world_ops.edit_entity(self.world, self.dimension, chunk_key, index, new)
            if self.entity_index is not None:
                self.entity_index.set_chunk(*chunk_key, positions)
        self.undo_stack.append(change)
        self.redo_stack.clear()
        self.status = f"NBT changed · {label} · Ctrl+Z to undo · Ctrl+S to save"

    # ---- World info (level.dat) ----

    def _open_world_info(self):
        if not self.world:
            return
        data = self.world.level_data["Data"]
        dialog = WorldInfoDialog(data)
        result = self._run_dialog(dialog)
        if result == "advanced":
            result = self._run_dialog(NbtEditorDialog("level.dat · Data", data,
                                                      "Advanced: edit with care · Ctrl+Z undoes it"))
        if result is None:
            return
        self._change_level_data(result)

    def _change_level_data(self, new_data):
        before = copy.deepcopy(self.world.level_data["Data"])
        if before == new_data:
            self.status = "World info not changed"
            return
        change = world_ops.LevelDataChange(before, copy.deepcopy(new_data))
        change.apply(self.world, undo=False)
        self.undo_stack.append(change)
        self.redo_stack.clear()
        self._refresh_players()
        self._set_world_caption()
        self.status = "World info changed · Ctrl+Z to undo · Ctrl+S writes level.dat"

    # ---- Biome tool ----

    def _biome_names(self):
        if self.world is not None and self.world.legacy:
            from daiku.world.legacy_chunks import biome_names
            names = biome_names(int(self.world.data_version or 0), getattr(self.world.codec, "release", None))
        else:
            names = list(getattr(self.minecraft_textures, "biome_colors", {}) or ())
            names = sorted(set(names) | set(FALLBACK_BIOMES)) if names else sorted(FALLBACK_BIOMES)
        query = self.biome_query.strip().lower()
        return [n for n in names if query in n or query in _biome_label(n).lower()]

    BIOME_ROWS = 9

    def _set_biome_scroll(self, value):
        self.biome_scroll = value

    def _biome_tool_controls(self, x, y, button, label, field, controls):
        shown = _biome_label(self.biome_choice)
        label(f"Biome:  {shown if len(shown) <= 17 else shown[:16] + '…'}", y + 38)
        button("Pick from World", (x + 178, y + 34, 110, 22), lambda: self._arm_click("pick"),
               active=self.pick_armed == "pick")
        field("biome_query", (x + 12, y + 62, 276, 26), "search biomes")
        names = self._biome_names()
        self.biome_scroll = max(0, min(self.biome_scroll, len(names) - self.BIOME_ROWS))
        for i, name in enumerate(names[self.biome_scroll:self.biome_scroll + self.BIOME_ROWS]):
            button(_biome_label(name), (x + 12, y + 94 + i * 25, 264, 23),
                   (lambda n=name: setattr(self, "biome_choice", n)), active=name == self.biome_choice)
        if len(names) > self.BIOME_ROWS:
            track = (x + 280, y + 94, 6, self.BIOME_ROWS * 25 - 2)
            # The whole strip right of the list grabs the bar (it is thin).
            grab = (track[0] - 3, track[1], track[2] + 10, track[3])
            controls.append((grab, (lambda t=track, n=len(names): self._scrollbar_press(
                                self.panel_press_pos, t, n, self.BIOME_ROWS, self.biome_scroll,
                                self._set_biome_scroll)),
                             (lambda t=track, n=len(names): self._draw_scrollbar(
                                 t, n, self.BIOME_ROWS, self.biome_scroll))))
        top = y + 94 + self.BIOME_ROWS * 25 + 6
        button("Set Biome in Selection", (x + 12, top, 276, 32), self._set_biome_selection, big=True)
        for i, line in enumerate(("Alt+click / middle click: pick a biome",
                                  "Biomes are stored in 4×4×4 cells",
                                  "Ctrl+Z undoes it · Ctrl+S saves")):
            controls.append(((0, 0, 0, 0), None,
                             lambda t=line, ty=top + 40 + i * 18: self._text(t, x + 12, ty, MUTED, 11)))
        return controls

    def _biome_panel_height(self):
        return 94 + self.BIOME_ROWS * 25 + 6 + 40 + 3 * 18 + 8

    def _biome_list_rect(self):
        x, y, _w, _h = self._tool_panel_rect()
        return (x + 12, y + 94, 276, self.BIOME_ROWS * 25)

    def _set_biome_selection(self):
        if not self.world or not self.selection_world:
            self.status = "Select a region first"
            return
        low, high = self.selection_world
        biome = self.biome_choice
        changes = world_ops.BiomeChanges(self.dimension)
        touched = set()
        operation = world_ops.set_biome_iter(self._edit_chunk, low, high, biome, self.dimension,
                                             WORLD_HEIGHT.get(self.dimension, (-64, 319)), changes, touched)
        result = self._run_with_progress("Setting biome...", operation, cancel=True)
        self._save_edited_chunks(touched)
        if changes.sections:
            self.undo_stack.append(changes)
            self.redo_stack.clear()
        name = biome.replace("minecraft:", "")
        if result is None:
            self.status = f"Biome cancelled · {len(changes):,} cells set so far (Ctrl+Z undoes them)"
        elif len(changes):
            self.status = f"Biome {name}: {len(changes):,} cells (4×4×4) changed · Ctrl+Z to undo"
        else:
            self.status = f"The selection is already {name}"

    # ---- Chunk tool ----

    def _chunk_selection_info(self):
        if not self.world or not self.selection_world:
            return None
        key = (self.selection_world, self.edit_revision, self.dimension, len(self.undo_stack))
        if key != self.chunk_info_key:
            self.chunk_info_key = key
            low, high = self.selection_world
            self.chunk_info = world_ops.chunks_in_box(self.world, self.dimension, low, high)
        return self.chunk_info

    def _chunk_tool_controls(self, x, y, button, label, controls):
        info = self._chunk_selection_info()
        if info is None:
            label("Click two chunks to select them", y + 40)
        else:
            inside, total, outside = info
            label(f"Selection touches {total:,} chunks ({len(inside):,} generated)", y + 40)
        button("Delete Chunks", (x + 12, y + 66, 276, 30), self._delete_selected_chunks, big=True, color=WHITE)
        controls.append(((0, 0, 0, 0), None, lambda: self._text(
            "Removed; Minecraft generates them again", x + 14, y + 99, MUTED, 11)))
        button("Relight Chunks", (x + 12, y + 122, 276, 30), self._relight_selected_chunks, big=True, color=WHITE)
        controls.append(((0, 0, 0, 0), None, lambda: self._text(
            "Light and height maps are redone by the game", x + 14, y + 155, MUTED, 11)))
        button("Select Chunks", (x + 12, y + 178, 276, 30), self._select_chunks, big=True, color=LINK)
        # Prune removes the whole world but the selection: it is set apart
        # and only works with Alt held, then asks once more.
        controls.append(((0, 0, 0, 0), None, lambda: self._rect(x + 12, y + 222, 276, 1, (90, 90, 90))))
        alt = bool(pygame.key.get_mods() & pygame.KMOD_ALT)
        button("Prune: keep only these" if alt else "Prune  (hold Alt to enable)", (x + 12, y + 234, 276, 30),
               self._prune_chunks, big=True, color=ERROR if alt else (110, 110, 110))
        controls.append(((0, 0, 0, 0), None, lambda: self._text(
            "Deletes EVERY chunk outside the selection", x + 14, y + 267, MUTED, 11)))
        for i, line in enumerate(("Ctrl+Z undoes Delete and Prune",
                                  "Ctrl+S writes them (3 backups kept)")):
            controls.append(((0, 0, 0, 0), None,
                             lambda t=line, ty=y + 294 + i * 18: self._text(t, x + 12, ty, MUTED, 11)))
        return controls

    def _chunk_operation_done(self, keys):
        for key in keys:
            self._edit_chunks.pop((self.dimension, key[0], key[1]), None)
            self._invalidate_chunk_mesh(key)
        self.generated_marker_version += 1
        self.chunk_info_key = None
        if self.entity_index is not None:
            for key in keys:
                try:
                    tag = self.world.read_entity_chunk(key[0], key[1], self.dimension)
                except Exception:
                    tag = None
                from daiku.world.entities import _tag_bytes, positions_in_nbt
                import numpy as np
                self.entity_index.set_chunk(key[0], key[1], positions_in_nbt(_tag_bytes(tag)) if tag is not None
                                            else np.zeros((0, 3)))

    def _delete_chunk_list(self, positions, verb):
        changes = world_ops.ChunkDeletion(self.dimension)
        operation = world_ops.delete_chunks_iter(self.world, self.dimension, positions, changes)
        self._run_with_progress(f"{verb}...", operation)
        self._chunk_operation_done([(cx, cz) for cx, cz, _records in changes.chunks])
        if changes.chunks:
            self.undo_stack.append(changes)
            self.redo_stack.clear()
        return changes

    def _delete_selected_chunks(self):
        info = self._chunk_selection_info()
        if info is None or not info[0]:
            self.status = "No generated chunks in the selection"
            return
        inside = info[0]
        if self._ask(f"Delete {len(inside):,} chunks?",
                     ("Their blocks, chests and mobs are removed. Minecraft generates",
                      "new terrain there the next time a player comes near.",
                      "Ctrl+Z brings them back until you save."),
                     (("Cancel", False), ("Delete", True)), default=True, cancel=False) is not True:
            return
        changes = self._delete_chunk_list(inside, "Deleting chunks")
        self.status = f"Deleted {len(changes):,} chunks · Ctrl+Z to undo · Ctrl+S to save"

    def _prune_chunks(self, alt=None):
        alt = bool(pygame.key.get_mods() & pygame.KMOD_ALT) if alt is None else alt
        if not alt:
            self.status = "Prune is locked: hold Alt and click it (it deletes every chunk outside the selection)"
            return
        info = self._chunk_selection_info()
        if info is None:
            self.status = "Select the area to keep first"
            return
        inside, _total, outside = info
        if not outside:
            self.status = "Nothing to prune: every chunk is inside the selection"
            return
        if self._ask(f"Delete {len(outside):,} chunks outside the selection?",
                     (f"Only the {len(inside):,} chunks the selection touches are kept ({self.dimension}).",
                      "Everything built outside the selection is deleted with them;",
                      "Minecraft generates new terrain where chunks were removed.",
                      "Ctrl+Z brings them back until you save."),
                     (("Cancel", False), ("Prune", True)), default=False, cancel=False) is not True:
            return
        changes = self._delete_chunk_list(outside, "Pruning")
        self.status = f"Pruned {len(changes):,} chunks · Ctrl+Z to undo · Ctrl+S to save"

    def _relight_selected_chunks(self):
        info = self._chunk_selection_info()
        if info is None or not info[0]:
            self.status = "No generated chunks in the selection"
            return
        touched = self._run_with_progress("Marking chunks for relighting...",
                                          world_ops.relight_chunks_iter(self._edit_chunk, info[0]))
        self._save_edited_chunks(touched or ())
        self.status = (f"{len(touched or ()):,} chunks will be relit by Minecraft · "
                       f"Ctrl+S to save")

    # ---- Replace in the whole dimension ----

    def _world_replace(self, mapper, verb, chance, steps=None):
        """Replace over every chunk of the dimension. ``steps``, a list of
        (mapper, chance), runs several passes as one undo step."""
        positions = self.world.chunk_positions(self.dimension)
        if not len(positions):
            self.status = "This dimension has no chunks"
            return False
        if self._ask(f"{verb} in all {len(positions):,} chunks of the {self.dimension}?",
                     ("Every generated chunk is searched, top to bottom (not only the selection).",
                      "This can take a while; Esc stops it and keeps what was done.",
                      "Ctrl+Z undoes it until you save."),
                     (("Cancel", False), (verb.split(" ")[0], True)), default=True, cancel=False) is not True:
            return False
        changes, touched = BulkChanges(), set()
        flush = self._flush_chunks
        steps = steps or [(mapper, chance)]
        y_range = WORLD_HEIGHT.get(self.dimension, (-64, 319))

        def passes():
            skipped = 0
            for index, (step_mapper, step_chance) in enumerate(steps):
                step = world_ops.world_edit_iter(self._passing_chunk, positions.tolist(), step_mapper, y_range,
                                                 changes, touched, step_chance, self.rng, flush)
                try:
                    while True:
                        done, total = next(step)
                        yield index * total + done, len(steps) * total
                except StopIteration as finished:
                    skipped += finished.value[2]
            return changes, touched, skipped
        operation = passes()
        error, result = None, None
        try:
            result = self._run_with_progress(f"{verb} in the whole {self.dimension}...", operation, cancel=True)
        except Exception as problem:
            error = problem
        flush(touched)
        if changes:
            self.undo_stack.append(changes)
            self.redo_stack.clear()
        if error is not None:
            self.status = f"{verb} stopped: {type(error).__name__}: {error} · Ctrl+Z undoes what was done"
        elif result is None:
            self.status = f"{verb} cancelled · {len(changes):,} blocks changed so far (Ctrl+Z undoes them)"
        else:
            self.status = (f"{verb} (whole {self.dimension}): changed {len(changes):,} blocks · Ctrl+Z to undo"
                           if changes else f"{verb} (whole {self.dimension}): nothing to change")
        return bool(changes)

    def _passing_chunk(self, chunk_x, chunk_z):
        """A chunk for a one-pass operation over many chunks: the editor's own
        copy if it has one, else read without keeping it (the world's small
        cache only), so a whole dimension is never held in memory."""
        chunk = self._edit_chunks.get((self.dimension, chunk_x, chunk_z))
        return chunk if chunk is not None else self.world.open_chunk(chunk_x, chunk_z, self.dimension)

    def _flush_chunks(self, chunks):
        """Write edited chunks to their regions and let them go."""
        self._save_edited_chunks(chunks)
        for chunk in chunks:
            self._edit_chunks.pop((self.dimension, chunk.chunk_x, chunk.chunk_z), None)
            world_ops.forget_chunk(self.world, self.dimension, chunk.chunk_x, chunk.chunk_z)
        chunks.clear()

    def _apply_bulk_streaming(self, changes, undo):
        """Undo / redo of a very large BulkChanges (a whole-dimension
        Replace), flushing chunks as it goes."""
        touched = set()
        operation = changes.apply_iter(self._passing_chunk, undo, touched)

        def run():
            for progress in operation:
                if len(touched) >= 64:
                    self._flush_chunks(touched)
                yield progress
        self._run_with_progress("Undoing..." if undo else "Redoing...", run())
        self._flush_chunks(touched)

    # ---- Undo for the new records ----

    def _apply_world_change(self, change, undo) -> bool:
        """Undo / redo of the records made here; False if not one of them."""
        if isinstance(change, world_ops.BlockEntityEdit):
            chunk = change.apply(self._edit_chunk, undo)
            if chunk is not None:
                self._save_edited_chunks({chunk})
        elif isinstance(change, world_ops.BiomeChanges):
            touched = set()
            for _ in change.apply_iter(self._edit_chunk, undo, touched):
                pass
            self._save_edited_chunks(touched)
        elif isinstance(change, world_ops.ChunkDeletion):
            keys = change.apply(self.world, undo)
            self._chunk_operation_done(keys)
        elif isinstance(change, world_ops.LevelDataChange):
            change.apply(self.world, undo)
            self._refresh_players()
            self._set_world_caption()
        else:
            return False
        return True

    # ---- Crash recovery ----

    def _recovery_tick(self):
        if self.world is None or self.world.read_only:
            return
        mark = (self.edit_revision, len(self.undo_stack), len(self.redo_stack),
                id(self.undo_stack[-1]) if self.undo_stack else None, self.world.players.level_dirty,
                len(self.world.players.dirty))
        self.autosaver.maybe_save(self.world, mark)

    def _recovery_forget(self, world_path):
        try:
            self.autosaver.forget(world_path)
        except Exception:
            pass

    def _offer_recovery(self):
        """Right after a world opens: bring back edits a crash left behind."""
        manifest = recovery.find(self.world.path)
        if manifest is None:
            return
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(manifest.get("saved_at", 0)))
        details = [f"Daiku Editor did not close normally. Edits from {when} were kept",
                   f"({len(manifest['files'])} file(s)). Restored edits are unsaved until Ctrl+S."]
        newer = recovery.newer_world_files(self.world.path, manifest)
        if newer:
            details.append(f"Warning: {len(newer)} of these files changed later (Minecraft?);")
            details.append("restoring puts the older edited version back over them.")
        choice = self._ask("Restore unsaved edits?", details,
                           (("Discard them", False), ("Restore", True)), default=True, cancel=None)
        if choice is True:
            try:
                count = recovery.restore(self.world, manifest)
            except Exception as error:
                self._show_error("Cannot restore", f"{type(error).__name__}: {error}")
                return
            self._refresh_players()
            self._set_world_caption()
            self.generated_marker_version += 1
            self.status = f"Restored {count} file(s) of unsaved edits · Ctrl+S to write them"
        elif choice is False:
            recovery.clear(self.world.path)
            self.status = "Recovered edits discarded"
