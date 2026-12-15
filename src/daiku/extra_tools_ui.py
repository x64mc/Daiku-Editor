"""The Filter tool's panel (filters in groups, each with its own settings),
Clone (Ctrl+D) with Repeat, Waypoints, Options and the Help overlay (F1).
A mixin of PygameEditor, like the other *_ui modules."""
from __future__ import annotations

import math
import random
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog

import pygame
from OpenGL.GL import (GL_BLEND, GL_CONSTANT_ALPHA, GL_DEPTH_TEST, GL_LINE_STRIP, GL_LINES,
                       GL_ONE_MINUS_CONSTANT_ALPHA, GL_ONE_MINUS_SRC_ALPHA, GL_QUADS, GL_SRC_ALPHA,
                       GL_TEXTURE_2D, glBegin, glBlendColor, glBlendFunc, glColor4f, glDisable, glEnable,
                       glEnd, glLineWidth, glPopMatrix, glPushMatrix, glTranslatef, glVertex3f)

from daiku import i18n, preferences
from daiku.i18n import tr
from daiku.editing import brush as brushes, create, filters, mobs, regions, scatter, terrain
from daiku.editing.bulk import BulkChanges
from daiku.editing.schematic import paste_iter
from daiku.editing.session import WORLD_HEIGHT
from daiku.world.entities import paste_entities
from daiku.editing.session import EditSession
from daiku.world.chunk import BlockState
from daiku.world.players import PlayerPlace
from daiku.world_tools_ui import ERROR, LINK, MUTED, WHITE, YELLOW, Dialog, ListDialog, TextBox

GREEN = (150, 215, 150)
FILTER_GROUPS = ("Clean up", "Terrain", "Plants", "Objects", "Mobs", "Find", "Create")
SCATTER = "Scatter Objects"
EXPRESSION_EXAMPLES = {"Ball": "x^2 + y^2 + z^2 < 1", "Diamond": "abs(x) + abs(y) + abs(z) < 1",
                       "Ring": "(sqrt(x^2 + z^2) - 0.65)^2 + y^2 < 0.08",
                       "Waves": "y < sin(x * pi * 2) * cos(z * pi * 2) * 0.5",
                       "Cone": "sqrt(x^2 + z^2) < (1 - y) / 2", "Torus": "(sqrt(x^2 + y^2) - 0.6)^2 + z^2 < 0.12"}
# The kinds whose button makes a copy to place: no selection needed.
MAKE_KINDS = ("make",)


def _spec(group, name, text, kind, options=(), factory=None):
    return {"group": group, "name": name, "text": text, "kind": kind, "options": options, "factory": factory}


# Option kinds: ("block", key, label, default id) · ("number", key, label, default, low, high, step, unit)
# ("choice", key, label, values, default) · ("mob", key, label, default, allow_any)
# ("effect", key, label, default) · ("check", key, label, default)
# ("text", attribute, label, default) — a typed text, kept in the editor attribute (create_*)
# ("file", key, label) — a picture file chosen with Choose…
FILTER_SPECS = (
    _spec("Clean up", "Drain Water", "Removes water, kelp and seagrass; blocks that were under water dry out.",
          "map", factory=filters.drain_water),
    _spec("Clean up", "Drain Lava", "Removes all lava.", "map", factory=filters.drain_lava),
    _spec("Clean up", "Remove Plants", "Removes grass, flowers, saplings, crops, vines and other small plants.",
          "map", factory=filters.remove_plants),
    _spec("Clean up", "Remove Leaves", "Removes the leaves of every kind of tree.", "map",
          factory=filters.remove_leaves),
    _spec("Clean up", "Remove Snow", "Removes snow layers and powder snow; snowy grass turns green again.",
          "map", factory=filters.remove_snow),
    _spec("Clean up", "Extinguish Fire", "Puts out fire and unlit campfires.", "map",
          factory=filters.extinguish_fire),
    _spec("Terrain", "Topsoil", "The top of the ground becomes another block: grass on a dirt hill, "
          "sand for a beach, snow on a mountain. Plants and trees are left alone.", "terrain",
          (("block", "block", "Block", "minecraft:grass_block"),
           ("number", "depth", "Depth", 1, 1, 16, 1, " blocks"))),
    _spec("Terrain", "Smooth Terrain", "Evens out bumps and spikes in the ground of the selection "
          "(the top layer stays on top).", "terrain",
          (("number", "strength", "Strength", 3, 1, 10, 1, ""),)),
    _spec("Terrain", "Fill Lakes", "Fills the air with water (or lava) from the height you choose down "
          "to the ground, in every column: ponds and seas, not caves.", "terrain",
          (("choice", "fluid", "Fluid", ("Water", "Lava"), "Water"),
           ("number", "level", "Up to Y", 62, -64, 319, 1, ""))),
    _spec("Terrain", "Snow Cover", "Puts a layer of snow on top of the ground and the trees; grass "
          "turns snowy.", "terrain"),
    _spec("Plants", "Plant Trees", "Grows trees on grass and dirt in the selection. Leaves work like "
          "natural ones (they fall when the tree is cut).", "terrain",
          (("choice", "kind", "Tree", ("Oak", "Birch", "Spruce", "Jungle", "Cherry", "Mixed"), "Mixed"),
           ("number", "density", "Density", 5, 1, 30, 1, "%"))),
    _spec("Plants", "Grass & Flowers", "Scatters grass and flowers on the grass blocks of the selection.",
          "terrain", (("choice", "kind", "Plants", ("Grass", "Flowers", "Mixed"), "Mixed"),
                      ("number", "density", "Density", 30, 1, 100, 5, "%"))),
    _spec("Objects", SCATTER, "Places your own schematics (trees, ruins, rocks...) at random spots on the "
          "ground of the selection, each turned its own way. Add files, press Preview to see where they "
          "go (Shuffle for another layout), then Place.", "scatter",
          (("objects", "objects", "Objects"),
           ("number", "count", "How many", 10, 1, 500, 1, ""),
           ("number", "spacing", "Space between", 3, 0, 64, 1, " blocks"),
           ("number", "sink", "Sink into ground", 0, 0, 16, 1, " blocks"),
           ("check", "turn", "Turn each one at random (90° steps)", True),
           ("check", "mirror", "Mirror some of them", False),
           ("check", "avoid_water", "Not on water", True),
           ("check", "air", "Copy air too (clears what is around them)", False))),
    _spec("Mobs", "Change Mob Type", "The mobs in the selection become another kind of mob.", "mob",
          (("mob", "from", "Mobs", "any", True), ("mob", "to", "Become", "minecraft:pig", False))),
    _spec("Mobs", "Make Invincible", "The mobs cannot be hurt (or can again, with the box off).", "mob",
          (("mob", "mob", "Mobs", "any", True), ("check", "on", "Invincible", True))),
    _spec("Mobs", "Stop Despawning", "The mobs stay even when no player is near.", "mob",
          (("mob", "mob", "Mobs", "any", True), ("check", "on", "Never despawn", True))),
    _spec("Mobs", "Freeze (No AI)", "The mobs stand still and do nothing, like statues.", "mob",
          (("mob", "mob", "Mobs", "any", True), ("check", "on", "Frozen", True))),
    _spec("Mobs", "Add Potion Effect", "Gives the mobs a potion effect.", "mob",
          (("mob", "mob", "Mobs", "any", True), ("effect", "effect", "Effect", "speed"),
           ("number", "level", "Level", 1, 1, 10, 1, ""), ("number", "seconds", "Seconds", 60, 10, 3600, 10, " s"),
           ("check", "forever", "Forever", False))),
    _spec("Mobs", "Remove Mobs", "Removes the mobs of one kind (or all mobs) from the selection.", "mob",
          (("mob", "mob", "Mobs", "minecraft:slime", True),)),
    _spec("Find", "Find Blocks", "Lists where a block is in the selection, nearest first. Choose one "
          "to fly there.", "find", (("block", "block", "Block", "minecraft:diamond_ore"),)),
    _spec("Create", "Shape from Expression", "Fills the blocks of the selection where a formula is true "
          "(like WorldEdit's //generate). x, y and z run from -1 to 1 across the selection; ^ is power; "
          "sqrt sin cos abs min max and pi work.", "expression",
          (("text", "create_expression", "Formula", "x^2 + y^2 + z^2 < 1"),
           ("choice", "example", "Examples", tuple(EXPRESSION_EXAMPLES), ""),
           ("block", "block", "Block", "minecraft:stone"),
           ("check", "hollow", "Hollow (a shell one block thick)", False))),
    _spec("Create", "3D Text", "Makes letters out of blocks, ready to place like a copy (Japanese too).",
          "make", (("text", "create_text", "Text", "Hello"),
                   ("block", "block", "Block", "minecraft:quartz_block"),
                   ("number", "height", "Height", 12, 5, 64, 1, " blocks"),
                   ("number", "depth", "Depth", 1, 1, 16, 1, " blocks"),
                   ("choice", "stand", "Lay", ("Standing", "Flat"), "Standing"),
                   ("check", "bold", "Bold", False))),
    _spec("Create", "Pixel Art", "Turns a picture into a wall (or floor) of coloured blocks, ready to "
          "place like a copy. Flat and 128 wide makes map art.", "make",
          (("file", "image", "Picture"),
           ("number", "width", "Width", 64, 8, 512, 8, " blocks"),
           ("choice", "stand", "Lay", ("Standing", "Flat"), "Standing"),
           ("choice", "palette", "Blocks", ("Wool", "Wool & Concrete", "Many Blocks"), "Wool & Concrete"),
           ("check", "dither", "Dither (blends colours with dots)", False))),
    _spec("Create", "Heightmap", "Shapes the ground of the selection from a greyscale picture: black is "
          "the bottom of the selection, white its top (like WorldPainter).", "heightmap",
          (("file", "image", "Picture"),
           ("choice", "mode", "Mode", ("Set", "Raise only", "Lower only"), "Set"),
           ("block", "top", "Top", "minecraft:grass_block"),
           ("block", "fill", "Below it", "minecraft:dirt"))),
)


def _short(name):
    """A mob's or potion effect's name in the UI language (from the game)."""
    from daiku import game_names
    if ":" not in name or name.startswith("minecraft:"):
        from daiku.world.entities import _current_id  # older worlds' ids ("Cow")
        current = _current_id(name)
        if current != name:
            return game_names.entity(current) or name
    if ":" not in name:
        return name
    return (game_names.entity(name) or game_names.effect(name)
            or name.partition(":")[2].replace("_", " ").title())


class WaypointsDialog(Dialog):
    """MCEdit's Waypoints, plus Go to coordinates."""

    def __init__(self, waypoints, dimension, camera):
        self.title = "Waypoints"
        self.waypoints = [dict(w) for w in waypoints]
        self.dimension = dimension
        self.selected = 0 if self.waypoints else -1
        self.scroll = 0
        self.name = TextBox("", "name for the current view")
        x, y, z = camera
        self.coords = [TextBox(str(math.floor(v))) for v in (x, y, z)]
        self.focus = self.name
        self.error = ""
        self.changed = False
        self.width, self.height = 640, 560

    def rows(self, app):
        x, y, w, h = self.rect(app)
        top, count = y + 50, 11
        return [((x + 16, top + i * 26, w - 32, 24), self.scroll + i)
                for i in range(min(count, len(self.waypoints) - self.scroll))], count

    def fields(self, app):
        x, y, w, h = self.rect(app)
        out = {"name": (x + 16, y + h - 128, 300, 30)}
        for i in range(3):
            out[f"c{i}"] = (x + 16 + i * 104, y + h - 46, 96, 30)
        return out

    def buttons(self, app):
        x, y, w, h = self.rect(app)
        has = 0 <= self.selected < len(self.waypoints)
        return [("Add Current View", (x + 326, y + h - 128, 160, 30), self.add, True),
                ("Go To", (x + w - 236, y + 352, 104, 30), self.go, has),
                ("Delete", (x + w - 120, y + 352, 104, 30), self.delete, False),
                ("Go to X Y Z", (x + 330, y + h - 46, 140, 30), self.go_coords, False),
                ("Close", (x + w - 120, y + h - 46, 104, 30), lambda: self.finish(("close", None)), False)]

    def add(self):
        name = self.name.text.strip() or f"Waypoint {len(self.waypoints) + 1}"
        self.finish(("add", name))

    def go(self):
        if 0 <= self.selected < len(self.waypoints):
            self.finish(("go", self.waypoints[self.selected]))

    def delete(self):
        if 0 <= self.selected < len(self.waypoints):
            del self.waypoints[self.selected]
            self.changed = True
            self.selected = min(self.selected, len(self.waypoints) - 1)

    def go_coords(self):
        try:
            values = [int(float(box.text.strip())) for box in self.coords]
        except ValueError:
            self.error = "Type whole numbers for X, Y and Z"
            return
        self.finish(("coords", values))

    def draw(self, app):
        x, y, w, h = self.draw_frame(app)
        rows, _count = self.rows(app)
        app._rect(x + 14, y + 46, w - 28, 296, (12, 14, 12, 255), border=(70, 70, 70))
        for rect, index in rows:
            point = self.waypoints[index]
            if index == self.selected:
                app._rect(*rect, (60, 60, 30), border=YELLOW)
            px, py, pz = (math.floor(v) for v in point["pos"])
            app._text(app._fit_text(point["name"], 260, 13), rect[0] + 8, rect[1] + 4, WHITE, 13, True)
            app._text(f"{px}, {py}, {pz}  ·  {point['dimension']}", rect[0] + 280, rect[1] + 5,
                      MUTED if point["dimension"] != self.dimension else WHITE, 12)
        if not self.waypoints:
            app._text("No waypoints yet. Fly somewhere, type a name below and press Add Current View.",
                      x + 24, y + 56, MUTED, 12)
        app._text("Save the current camera position:", x + 16, y + h - 150, YELLOW, 13, True)
        app._text("Go to coordinates (X, Y, Z):", x + 16, y + h - 68, YELLOW, 13, True)
        for key, rect in self.fields(app).items():
            box = self.name if key == "name" else self.coords[int(key[1])]
            focused = box is self.focus
            app._rect(*rect, (28, 28, 28), border=YELLOW if focused else (110, 110, 110))
            caret = "|" if focused and pygame.time.get_ticks() // 500 % 2 == 0 else ""
            text = box.text or ("" if focused else box.placeholder)
            app._text(app._fit_text(text, rect[2] - 14, 13) + caret, rect[0] + 6, rect[1] + 7,
                      WHITE if box.text else MUTED, 13)
        if self.error:
            app._text(self.error, x + 16, y + h - 88, ERROR, 12)
        app._text("Double-click a waypoint to go there", x + 16, y + 358, MUTED, 12)
        self.draw_buttons(app)

    def event(self, app, event):
        if event.type == pygame.KEYDOWN:
            if event.key == pygame.K_ESCAPE:
                self.finish(("close", None))
            elif event.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
                if self.focus is self.name:
                    self.add()
                else:
                    self.go_coords()
            elif event.key == pygame.K_TAB:
                order = [self.name] + self.coords
                self.focus = order[(order.index(self.focus) + 1) % len(order)] if self.focus in order else self.name
            elif event.key == pygame.K_DELETE and self.focus is None:
                self.delete()
            elif self.focus is not None:
                self.focus.key(event)
        elif event.type == pygame.TEXTINPUT and self.focus is not None:
            self.focus.type(event.text)
        elif event.type == pygame.MOUSEBUTTONDOWN and event.button in (4, 5):
            self.scroll = max(0, min(max(0, len(self.waypoints) - 11), self.scroll + (2 if event.button == 5 else -2)))
        elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            if self.click_buttons(app, event.pos):
                return
            for key, rect in self.fields(app).items():
                if app._inside(rect, event.pos):
                    self.focus = self.name if key == "name" else self.coords[int(key[1])]
                    return
            for rect, index in self.rows(app)[0]:
                if app._inside(rect, event.pos):
                    now = pygame.time.get_ticks()
                    if getattr(self, "_last", (0, -1))[1] == index and now - self._last[0] < 400:
                        self.selected = index
                        self.go()
                        return
                    self.selected, self._last = index, (now, index)
                    self.focus = None


class OptionsDialog(Dialog):
    """Camera and display options (MCEdit's Options panel)."""

    # step: a number (−/+ buttons), None (On/Off) or "choice" (click to cycle)
    ROWS = (("language", "Language", "choice", ""),
            ("mouse_sensitivity", "Mouse sensitivity", 0.1, "×"), ("move_speed", "Flying speed", 0.25, "×"),
            ("fov", "Field of view", 5, "°"), ("invert_mouse", "Invert mouse (up/down)", None, ""),
            ("show_hints", "Show key hints at the top right", None, ""),
            ("fps_limit", "Frame rate limit", "fps", ""), ("vsync", "Vertical sync (no tearing)", None, ""),
            ("idle_slowdown", "Slow down while idle (less heat)", None, ""))
    ROW_STEP = 40

    # Folders: (option, label, the default folder for app)
    FOLDERS = (("schematic_folder", "Schematics folder (Import / Export / library)",
                lambda app: app._default_schematic_folder()),
               ("screenshot_folder", "Screenshots folder (F2)",
                lambda app: __import__("daiku.reports", fromlist=["x"]).default_screenshot_directory()))

    def __init__(self, options):
        self.title = "Options"
        self.options = dict(options)
        self.width, self.height = 640, 718

    @staticmethod
    def _language_choices():
        return [i18n.AUTO] + list(i18n.available())

    def _language_label(self):
        setting = self.options.get("language", i18n.AUTO)
        names = i18n.available()
        if setting == i18n.AUTO:
            return f"Auto ({names.get(i18n.system_language(), 'English')})"
        return names.get(setting, setting)

    def _next_language(self):
        choices = self._language_choices()
        setting = self.options.get("language", i18n.AUTO)
        index = choices.index(setting) if setting in choices else 0
        self.options["language"] = choices[(index + 1) % len(choices)]

    def _row_rect(self, app, i):
        x, y, w, h = self.rect(app)
        return (x + 380, y + 56 + i * self.ROW_STEP, 220, 32)

    def _folder_rect(self, app, i):
        x, y, w, h = self.rect(app)
        return (x + 24, y + 56 + len(self.ROWS) * self.ROW_STEP + 22 + i * 58, w - 48, 50)

    def _fps_label(self):
        limit = self.options.get("fps_limit", 60)
        return f"{limit} fps" if limit else tr("No limit")

    def _next_fps(self):
        choices = preferences.FPS_CHOICES
        limit = self.options.get("fps_limit", 60)
        index = choices.index(limit) if limit in choices else 0
        self.options["fps_limit"] = choices[(index + 1) % len(choices)]

    def _choose_folder(self, app, key, label):
        """Windows' folder picker, starting at the folder used now."""
        current = self.options[key] or str(dict((k, f) for k, _l, f in self.FOLDERS)[key](app))
        app._release_camera_capture()
        root = tk.Tk()
        root.withdraw()
        try:
            folder = filedialog.askdirectory(parent=root, title=tr(label),
                                             initialdir=current if Path(current).is_dir() else str(Path.home()))
        finally:
            root.destroy()
        if folder:
            self.options[key] = str(Path(folder))

    @staticmethod
    def _resource_pack_folder():
        """The game's resourcepacks folder, where the picker starts."""
        import os
        folder = Path(os.environ.get("APPDATA", str(Path.home()))) / ".minecraft" / "resourcepacks"
        return folder if folder.is_dir() else Path.home()

    def _choose_resource_pack(self, app, folder):
        """A resource pack .zip (or its unpacked folder) from the file picker."""
        current = self.options.get("resource_pack", "")
        start = Path(current).parent if current else self._resource_pack_folder()
        app._release_camera_capture()
        root = tk.Tk()
        root.withdraw()
        try:
            if folder:
                chosen = filedialog.askdirectory(parent=root, title=tr("Resource pack folder"),
                                                 initialdir=str(start))
            else:
                chosen = filedialog.askopenfilename(parent=root, title=tr("Resource pack (.zip)"),
                                                    initialdir=str(start),
                                                    filetypes=[(tr("Resource pack"), "*.zip")])
        finally:
            root.destroy()
        if chosen:
            from daiku.render.minecraft_textures import open_resource_packs
            _packs, problems = open_resource_packs([chosen])
            for pack in _packs:
                pack.close()
            if problems:
                app._show_error("Not a resource pack", problems[0])
                return
            self.options["resource_pack"] = str(Path(chosen))

    def _pack_rect(self, app):
        return self._folder_rect(app, len(self.FOLDERS))

    def _step(self, key, step, sign):
        value = self.options[key] + sign * step
        self.options[key] = preferences.clamp_option(key, round(value, 2))

    def buttons(self, app):
        x, y, w, h = self.rect(app)
        out = [("Defaults", (x + 16, y + h - 50, 120, 34), self.reset, False),
               ("Cancel", (x + w - 236, y + h - 50, 104, 34), lambda: self.finish(None), False),
               ("OK", (x + w - 120, y + h - 50, 104, 34), lambda: self.finish(self.options), True)]
        for i, (key, _label, step, _unit) in enumerate(self.ROWS):
            rx, ry, rw, rh = self._row_rect(app, i)
            if step == "choice":
                out.append((self._language_label() + "  ▸", (rx, ry, 190, rh), self._next_language, False))
            elif step == "fps":
                out.append((self._fps_label() + "  ▸", (rx, ry, 190, rh), self._next_fps, False))
            elif step is None:
                out.append(("On" if self.options[key] else "Off", (rx, ry, 90, rh),
                            (lambda k=key: self.options.__setitem__(k, not self.options[k])), self.options[key]))
            else:
                out.append(("−", (rx, ry, 40, rh), (lambda k=key, s=step: self._step(k, s, -1)), False))
                out.append(("+", (rx + 150, ry, 40, rh), (lambda k=key, s=step: self._step(k, s, 1)), False))
        for i, (key, label, _default) in enumerate(self.FOLDERS):
            fx, fy, fw, fh = self._folder_rect(app, i)
            out.append(("Change…", (fx + fw - 200, fy + 2, 104, 30),
                        (lambda k=key, l=label: self._choose_folder(app, k, l)), False))
            out.append(("Default", (fx + fw - 88, fy + 2, 88, 30),
                        (lambda k=key: self.options.__setitem__(k, "")), False))
        px, py, pw, _ph = self._pack_rect(app)
        out.append(("ZIP…", (px + pw - 272, py + 2, 84, 30), lambda: self._choose_resource_pack(app, False), False))
        out.append(("Folder…", (px + pw - 182, py + 2, 88, 30), lambda: self._choose_resource_pack(app, True), False))
        out.append(("None", (px + pw - 88, py + 2, 88, 30),
                    lambda: self.options.__setitem__("resource_pack", ""), False))
        return out

    def reset(self):
        self.options = dict(preferences.DEFAULT_OPTIONS)

    def draw(self, app):
        x, y, w, h = self.draw_frame(app)
        for i, (key, label, step, unit) in enumerate(self.ROWS):
            rx, ry, rw, rh = self._row_rect(app, i)
            app._text(label, x + 24, ry + 8, WHITE, 14)
            if step not in (None, "choice", "fps"):
                value = self.options[key]
                text = f"{value:g}{unit}" if unit != "×" else f"{value:.2f}×"
                app._text(text, rx + 95, ry + 8, YELLOW, 14, True, "center")
        for i, (key, label, default) in enumerate(self.FOLDERS):
            fx, fy, fw, fh = self._folder_rect(app, i)
            app._text(label, fx, fy + 8, WHITE, 14)
            chosen = self.options[key]
            missing = bool(chosen) and not Path(chosen).is_dir()
            shown = chosen or f"Default: {default(app)}"
            shown = app._fit_text(shown + ("  (not found)" if missing else ""), fw - 8, 12)
            app._text(shown, fx, fy + 32, ERROR if missing else (YELLOW if chosen else MUTED), 12)
        px, py, pw, _ph = self._pack_rect(app)
        app._text("Resource pack", px, py + 8, WHITE, 14)
        pack = self.options.get("resource_pack", "")
        missing = bool(pack) and not Path(pack).exists()
        shown = pack or tr("None: the game's own textures")
        shown = app._fit_text(shown + (tr("  (not found)") if missing else ""), pw - 8, 12)
        app._text(shown, px, py + 32, ERROR if missing else (YELLOW if pack else MUTED), 12)
        app._text("Packs for Minecraft 1.13 or later (pack_format 4+)", px, py + 50, MUTED, 11)
        app._text("Saved for next time. Hold C while flying to slow down.", x + 24, y + h - 84, MUTED, 12)
        self.draw_buttons(app)


HELP_SECTIONS = (
    ("Camera", (("Right mouse (hold)", "look around"), ("W A S D", "fly (where you look)"),
                ("Space / Shift", "up / down"), ("C (hold)", "slow down"), ("Tab", "map view from above"),
                ("Ctrl+F", "change view distance"), ("Ctrl+Shift+F", "view distance back"))),
    ("Selecting", (("Left click, left click", "select a box (start, end)"),
                   ("Drag a face of the box", "make it bigger or smaller"),
                   ("Mouse wheel", "switch between overlapping faces"), ("±X ±Y ±Z (bottom)", "move the box"))),
    ("Editing", (("Ctrl+Z / Ctrl+Y", "undo / redo"), ("Ctrl+C / X / V", "copy / cut / paste"),
                 ("Ctrl+D", "clone the selection"), ("Ctrl+I", "import (schematics library)"),
                 ("Ctrl+E", "export the selection"), ("Alt+click / middle", "pick the block under the cursor"),
                 ("E", "edit the chest / sign under the cursor"), ("Ctrl+S", "save the world"))),
    ("Tools", (("1 … 8", "choose a tool from the bar at the bottom"), ("Enter", "confirm (Fill, Paste, Line)"),
               ("Esc", "cancel / pick up / back"), ("F1", "this help"),
               ("Q", "Air aim: tools aim in the air in front"), ("Ctrl+wheel", "Air aim distance"),
               ("F2", "screenshot (saved for bug reports)"), ("F3", "hide / show the UI"))),
    ("While pasting", (("E / R / F / G", "rotate / roll / flip / mirror"), ("Drag a face", "move it"),
                       ("Nudge + W A S D", "move it one block at a time"))),
)


class HelpDialog(Dialog):
    def __init__(self):
        self.title = "Keys and mouse  (F1)"
        self.width, self.height = 900, 640

    def buttons(self, app):
        x, y, w, h = self.rect(app)
        return [("Close", (x + w - 120, y + h - 46, 104, 34), lambda: self.finish(None), True)]

    def draw(self, app):
        x, y, w, h = self.draw_frame(app)
        column_x = (x + 20, x + w // 2 + 10)
        cy = [y + 48, y + 48]
        for i, (title, rows) in enumerate(HELP_SECTIONS):
            col = 0 if i in (0, 1, 3) else 1
            ty = cy[col]
            app._text(title, column_x[col], ty, YELLOW, 15, True)
            ty += 24
            for key, what in rows:
                app._text(key, column_x[col], ty, WHITE, 13, True)
                app._text(what, column_x[col] + 175, ty, (205, 205, 205), 13)
                ty += 21
            cy[col] = ty + 14
        self.draw_buttons(app)

    def event(self, app, event):
        if event.type == pygame.KEYDOWN and event.key in (pygame.K_ESCAPE, pygame.K_F1, pygame.K_RETURN):
            self.finish(None)
        else:
            super().event(app, event)


class ExtraToolsMixin:
    """Editor methods for the Filter panel, Clone, Waypoints, Options, Help."""

    def _init_extra_tools(self):
        self.options = preferences.load_options()
        self._apply_language()
        self.filter_group = "Clean up"
        self.filter_selected = {group: next(s["name"] for s in FILTER_SPECS if s["group"] == group)
                                for group in FILTER_GROUPS}
        self.filter_values = {}
        for spec in FILTER_SPECS:
            values = {}
            for option in spec["options"]:
                kind, key = option[0], option[1]
                if kind == "block":
                    values[key] = BlockState(option[3])
                elif kind == "number":
                    values[key] = option[3]
                elif kind in ("choice", "mob", "effect", "check"):
                    values[key] = option[4] if kind == "choice" else option[3]
                elif kind == "objects":
                    values[key] = []  # [{"name", "schematic"}]
                elif kind == "text":
                    setattr(self, key, option[3])
                elif kind == "file":
                    values[key] = None  # a Path
            self.filter_values[spec["name"]] = values
        self.paste_clone_origin = None  # the selection's low corner while cloning
        self.paste_repeat = 1
        self.paste_axis_rects = {}
        self.paste_axis_flash = (None, 0.0)
        self.paste_free_on = False
        self.paste_free_angle = 0
        self.paste_free_base = None  # the copy before the angle, while one is set
        self.paste_free_x = self.paste_free_z = 0  # tilts
        self.paste_free_axis = "y"  # which angle the −/+ and quick buttons change
        self.paste_align = None  # points clicked while aligning to a road
        self.paste_align_hover = None
        self.paste_align_slope = False
        self.pick_armed = None  # a "Pick from World" / "Edit Block…" button waiting for a click
        self.paste_aim = None  # the copy's corner at the reticle while right mouse is held
        self.scatter_seed = random.randrange(1 << 30)
        self.scatter_plan = None  # (key, [Placement])
        self.scatter_variants = {}  # (id(schematic), turns, mirror) -> turned copy

    def _fov(self):
        return float(self.options.get("fov", 65))

    # ---- the Filter panel ----

    def _filter_spec(self):
        name = self.filter_selected[self.filter_group]
        return next(spec for spec in FILTER_SPECS if spec["name"] == name)

    def _wrap(self, text, width, size=12):
        """Lines of at most width pixels: translated first; Japanese text
        (no spaces between words) is broken between any two characters."""
        text = tr(text)
        cjk = any("　" <= ch <= "鿿" for ch in text)
        words, lines, line = (list(text) if cjk else text.split()), [], ""
        for word in words:
            trial = (line + word) if cjk else f"{line} {word}".strip()
            if line and self._text_width(trial, size) > width:
                lines.append(line)
                line = word
            else:
                line = trial
        if line:
            lines.append(line)
        return lines

    def _filter_panel_height(self):
        controls = []
        self._filter_tool_controls(0, 0, lambda *a, **k: None, lambda *a: None, controls)
        return self._filter_bottom + 10

    def _filter_block_slot(self, key):
        return f"filter:{self._filter_spec()['name']}:{key}"

    def _filter_tool_controls(self, x, y, button, label, controls):
        spec = self._filter_spec()
        values = self.filter_values[spec["name"]]

        def text(t, tx, ty, color=WHITE, size=12, bold=False):
            controls.append(((0, 0, 0, 0), None, lambda: self._text(t, tx, ty, color, size, bold)))

        for i, group in enumerate(FILTER_GROUPS):
            row, col = divmod(i, 3)
            button(group, (x + 12 + col * 93, y + 34 + row * 28, 89, 24), (lambda g=group: self._set_filter_group(g)),
                   active=group == self.filter_group)
        top = y + 34 + 28 * math.ceil(len(FILTER_GROUPS) / 3) + 6
        names = [s["name"] for s in FILTER_SPECS if s["group"] == self.filter_group]
        for i, name in enumerate(names):
            rect = (x + 12, top + i * 27, 276, 25)
            chosen = name == spec["name"]

            def draw(r=rect, n=name, c=chosen):
                self._rect(*r, (70, 70, 40) if c else (36, 36, 36), border=YELLOW if c else (70, 70, 70))
                self._text(("▸ " if c else "   ") + tr(n), r[0] + 8, r[1] + 5, YELLOW if c else WHITE, 13, c)
            controls.append((rect, (lambda n=name: self._select_filter(n)), draw))
        ty = top + len(names) * 27 + 8
        controls.append(((0, 0, 0, 0), None, lambda yy=ty: self._rect(x + 12, yy, 276, 1, (80, 80, 80))))
        ty += 8
        for line in self._wrap(spec["text"], 270, 12):
            text(line, x + 14, ty, (205, 205, 205), 12)
            ty += 16
        ty += 8
        for option in spec["options"]:
            kind, key, title = option[0], option[1], option[2]
            if kind == "block":
                text(tr(title) + ":", x + 12, ty)
                slot = self._filter_block_slot(key)
                rect = (x + 12, ty + 18, 276, 64)
                controls.append((rect, (lambda s=slot, r=rect: self._click_block_button(s, r)),
                                 (lambda s=slot, r=rect: self._draw_block_button(s, r))))
                ty += 90
            elif kind == "number":
                _k, _key, _t, _default, low, high, step, unit = option
                value = values[key]
                text(title, x + 12, ty + 5)
                shown_unit = " block" if unit == " blocks" and value == 1 else unit
                controls.append(((0, 0, 0, 0), None, lambda v=value, u=shown_unit, yy=ty:
                                 self._text(f"{v}{tr(u)}", x + 206, yy + 4, YELLOW, 14, True, "right")))
                button("−", (x + 212, ty, 36, 26), (lambda k=key, s=-step, lo=low, hi=high:
                                                     self._step_filter_number(k, s, lo, hi)))
                button("+", (x + 252, ty, 36, 26), (lambda k=key, s=step, lo=low, hi=high:
                                                     self._step_filter_number(k, s, lo, hi)))
                ty += 32
            elif kind == "choice":
                choices = option[3]
                text(title, x + 12, ty + 5)
                per_row = 3 if len(choices) > 2 else 2
                width = (206 - (per_row - 1) * 4) // per_row
                # Fewer per row when a label (in the UI language) would not fit.
                while per_row > 1 and max(self._text_width(tr(c), 12) for c in choices) > width - 8:
                    per_row -= 1
                    width = (206 - (per_row - 1) * 4) // per_row
                for i, choice in enumerate(choices):
                    row, col = divmod(i, per_row)
                    button(choice, (x + 82 + col * (width + 4), ty + row * 28, width, 25),
                           (lambda k=key, c=choice: self._set_filter_value(k, c)), active=values[key] == choice)
                ty += 28 * math.ceil(len(choices) / per_row) + 4
            elif kind in ("mob", "effect"):
                text(title, x + 12, ty + 6)
                value = values[key]
                shown = tr("Any mob") if value == "any" else _short(value if ":" in value else f"minecraft:{value}")
                button(shown + "  ▾", (x + 82, ty, 206, 26), (lambda o=option: self._choose_filter_list(o)))
                ty += 32
            elif kind == "check":
                rect = (x + 12, ty, 276, 22)
                controls.append((rect, (lambda k=key: self._set_filter_value(k, not values[k])),
                                 (lambda r=rect, t=title, k=key: self._draw_checkbox(t, r, values[k]))))
                ty += 28
            elif kind == "text":
                text(tr(title) + ":", x + 12, ty)
                rect = (x + 12, ty + 18, 276, 26)
                controls.append((rect, key, (lambda r=rect, k=key: self._text_field(k, r, tr("type here")))))
                ty += 52
            elif kind == "file":
                text(tr(title), x + 12, ty + 6)
                path = values[key]
                name = path.name if path else tr("none chosen")
                shown = name if self._text_width(name, 12) < 120 else name[:16] + "…"
                controls.append(((0, 0, 0, 0), None, lambda s=shown, yy=ty, p=path:
                                 self._text(s, x + 82, yy + 6, WHITE if p else MUTED, 12)))
                button("Choose…", (x + 212, ty, 76, 26), (lambda k=key: self._choose_filter_file(k)))
                ty += 32
            elif kind == "objects":
                objects = values[key]
                text(f"{title}  ({len(objects)})", x + 12, ty)
                ty += 18
                if not objects:
                    text("None yet: add schematic files or a copy", x + 14, ty + 2, MUTED, 11)
                    ty += 20
                for i, item in enumerate(objects):
                    rect = (x + 12, ty, 240, 22)
                    w, h, l = item["schematic"].size

                    def draw(r=rect, n=item["name"], s=f"{w}×{l}×{h}"):
                        self._rect(*r, (36, 36, 36), border=(70, 70, 70))
                        shown = n if self._text_width(n, 12) < 160 else n[:22] + "…"
                        self._text(shown, r[0] + 6, r[1] + 4, WHITE, 12)
                        self._text(s, r[0] + r[2] - 6, r[1] + 5, MUTED, 11, False, "right")
                    controls.append((rect, None, draw))
                    button("✕", (x + 256, ty, 32, 22), (lambda i=i: self._remove_scatter_object(i)))
                    ty += 25
                button("Add Files…", (x + 12, ty + 2, 134, 26), self._add_scatter_files)
                button("Add a Copy…", (x + 154, ty + 2, 134, 26), self._add_scatter_copy)
                ty += 36
        ty += 4
        has_selection = bool(self.selection_world)
        if spec["kind"] == "scatter":
            ready = has_selection and bool(values["objects"])
            plan = self._scatter_current_plan()
            button("Preview", (x + 12, ty, 134, 28), self._preview_scatter, active=plan is not None)
            button("Shuffle", (x + 154, ty, 134, 28), self._shuffle_scatter)
            ty += 34
            place = (f"Place {len(plan)} Objects" if plan else "Place Objects") if ready else (
                "Select an area first" if not has_selection else "Add an object first")
            button(place, (x + 12, ty, 276, 34), self._run_filter, big=True, color=WHITE if ready else MUTED)
            ty += 40
            text("Ctrl+Z undoes it", x + 12, ty, MUTED, 11)
            self._filter_bottom = ty + 16 - y
            return controls
        if spec["kind"] in MAKE_KINDS:
            ready = self.world is not None
            button("Make and Place…", (x + 12, ty, 276, 34), self._run_filter, big=True,
                   color=WHITE if ready else MUTED)
            ty += 40
            text("It becomes the newest copy: click to place it", x + 12, ty, MUTED, 11)
            self._filter_bottom = ty + 16 - y
            return controls
        run_text = "Find" if spec["kind"] == "find" else "Run on Selection"
        button(run_text if has_selection else "Select an area first", (x + 12, ty, 276, 34),
               self._run_filter, big=True, color=WHITE if has_selection else MUTED)
        ty += 40
        text("Ctrl+Z undoes it" if spec["kind"] != "find" else "Nothing is changed", x + 12, ty, MUTED, 11)
        self._filter_bottom = ty + 16 - y
        return controls

    def _set_filter_group(self, group):
        self.filter_group = group
        self.status = f"Filters: {group}"

    def _select_filter(self, name):
        self.filter_selected[self.filter_group] = name
        self.status = f"{name} · set it up, then Run on Selection"

    def _set_filter_value(self, key, value):
        self.filter_values[self._filter_spec()["name"]][key] = value
        if key == "example" and value in EXPRESSION_EXAMPLES:
            self.create_expression = EXPRESSION_EXAMPLES[value]
            self.status = f"Formula: {self.create_expression}"

    def _choose_filter_file(self, key):
        """A picture for Pixel Art / Heightmap (a file dialog)."""
        root = tk.Tk()
        root.withdraw()
        try:
            name = filedialog.askopenfilename(
                title=tr("Choose a picture"),
                filetypes=[(tr("Pictures"), "*.png *.jpg *.jpeg *.bmp *.gif *.tga *.webp"), (tr("All files"), "*.*")])
        finally:
            root.destroy()
        if name:
            self._set_filter_value(key, Path(name))
            self.status = f"Picture: {Path(name).name}"

    def _step_filter_number(self, key, step, low, high):
        if pygame.key.get_mods() & pygame.KMOD_SHIFT:
            step *= 10
        values = self.filter_values[self._filter_spec()["name"]]
        values[key] = max(low, min(high, values[key] + step))

    def _filter_slot_block(self, slot):
        _prefix, name, key = slot.split(":", 2)
        return self.filter_values[name][key]

    def _set_filter_slot_block(self, slot, state):
        _prefix, name, key = slot.split(":", 2)
        self.filter_values[name][key] = state
        self.status = f"{key.title()}: {self._block_label(state)}"

    def _choose_filter_list(self, option):
        kind, key, title = option[0], option[1], option[2]
        if kind == "effect":
            values = list(mobs.EFFECTS)
            lines = [_short(f"minecraft:{v}") for v in values]
        else:
            allow_any = option[4]
            here = {}
            if self.world and self.selection_world:
                try:
                    here = mobs.entity_counts(self.world, self.dimension, *self.selection_world)
                except Exception:
                    here = {}
            version = mobs.version_key(self.world)
            # Older worlds: their own mobs, under the ids they write.
            everything = sorted(set(mobs.world_mob_id(m, version) for m in mobs.world_mobs(version)) | set(here))
            ordered = sorted(here, key=lambda n: -here[n]) + [n for n in everything if n not in here]
            values = (["any"] if allow_any else []) + ordered
            lines = (["Any mob"] if allow_any else []) + [
                _short(n) + (tr(f"   ({here[n]} in the selection)") if n in here else "") for n in ordered]
        dialog = ListDialog(f"{title}: choose one", lines, "Mobs in the selection are listed first")
        dialog.ok_label = "Choose"
        current = self.filter_values[self._filter_spec()["name"]][key]
        if current in values:
            dialog.selected = values.index(current)
            dialog.scroll = max(0, dialog.selected - 5)
        chosen = self._run_dialog(dialog)
        if chosen is not None:
            self._set_filter_value(key, values[chosen])

    def _run_filter(self):
        spec = self._filter_spec()
        values = self.filter_values[spec["name"]]
        name = spec["name"]
        self._unfocus_field()
        if spec["kind"] in MAKE_KINDS:
            if self.world:
                self._run_make(name, values)
            return
        if not self.world or not self.selection_world:
            self.status = "Select an area first (Select tool), then run the filter"
            return
        if spec["kind"] == "expression":
            self._run_expression(values)
        elif spec["kind"] == "heightmap":
            self._run_heightmap(values)
        elif spec["kind"] == "map":
            self._box_edit(spec["factory"](self.minecraft_textures.block_shapes), name)
        elif spec["kind"] == "terrain":
            self._run_terrain_filter(name, values)
        elif spec["kind"] == "mob":
            self._run_mob_filter(name, values)
        elif spec["kind"] == "scatter":
            self._run_scatter(values)
        else:
            self._find_blocks(values["block"])

    # ---- Create: expression, 3D text, pixel art, heightmap ----

    def _shape_or_box(self):
        """inside() of the selection's shape (a plain box too)."""
        low, high = self.selection_world
        return self._selection_inside() or regions.shape_inside("box", low, high)

    def _run_expression(self, values):
        low, high = self.selection_world
        try:
            formula = create.expression_inside(self.create_expression, low, high)
        except create.ExpressionError as error:
            self.status = f"Formula: {tr(str(error))}"
            return
        shape = self._shape_or_box()

        def inside(xs, ys, zs):
            return shape(xs, ys, zs) & formula(xs, ys, zs)
        if values["hollow"]:
            core = regions.core_inside(inside, 1)

            def shell(xs, ys, zs):
                return inside(xs, ys, zs) & ~core(xs, ys, zs)
            chosen = shell
        else:
            chosen = inside
        state = values["block"]
        self._box_edit(lambda _block: state, "Shape from Expression", inside=chosen)

    def _run_heightmap(self, values):
        path = values["image"]
        if path is None:
            self.status = "Choose a picture first"
            return
        low, high = self.selection_world
        try:
            grid = create.heightmap_grid(path, high[0] - low[0] + 1, high[2] - low[2] + 1)
        except Exception as error:
            self.status = f"Could not read the picture: {error}"
            return
        tops = create.heightmap_tops(grid, low[1], high[1])
        below, surface, above = create.heightmap_insides(tops, low, values["mode"])
        shape = self._shape_or_box()
        top, fill = values["top"], values["fill"]
        air = BlockState("minecraft:air")
        raising = values["mode"] == "Raise only"

        def open_space(state):
            return not brushes.is_terrain(state) and not state.name.endswith(("_log", "_wood", "_stem"))

        def within(test):
            return lambda xs, ys, zs: shape(xs, ys, zs) & test(xs, ys, zs)
        steps = []
        if below is not None:
            steps.append((lambda s: fill if open_space(s) else None, within(below)))
        if surface is not None:
            steps.append(((lambda s: top if open_space(s) else None) if raising else (lambda _s: top),
                          within(surface)))
        if above is not None:
            steps.append((lambda s: air, within(above)))
        self._box_edit(None, "Heightmap", steps=steps)

    def _run_make(self, name, values):
        """3D Text / Pixel Art: a new copy, picked up by the Paste tool."""
        try:
            if name == "3D Text":
                schematic = create.text_schematic(self.create_text, values["height"], values["depth"],
                                                  values["stand"] == "Standing", values["block"], values["bold"])
            else:
                if values["image"] is None:
                    self.status = "Choose a picture first"
                    return
                tex = self.minecraft_textures
                schematic = create.pixel_art_schematic(
                    values["image"], values["width"], values["stand"] == "Standing", values["palette"],
                    values["dither"], getattr(tex, "block_faces", None), getattr(tex, "texture_colors", None))
        except Exception as error:
            self.status = f"{name}: {tr(str(error))}"
            return
        schematic.name = name if name == "Pixel Art" or not self.create_text.strip() else self.create_text.strip()
        self._add_copied_schematic(schematic)
        self._start_paste(schematic)
        width, height, length = schematic.size
        self.status = f"{name}: {width}×{length}×{height} · click in the world to place it"

    def _run_terrain_filter(self, name, values):
        low, high = self.selection_world
        session = EditSession(self.world, self.dimension, self._edit_chunks)
        rng = self.rng
        jobs = {
            "Topsoil": lambda: terrain.topsoil(session, low, high, values["block"], values["depth"]),
            "Smooth Terrain": lambda: terrain.smooth(session, low, high, values["strength"]),
            "Fill Lakes": lambda: terrain.flood(session, low, high, values["fluid"].lower(), values["level"]),
            "Snow Cover": lambda: terrain.snow_cover(session, low, high, self.minecraft_textures.block_shapes),
            "Plant Trees": lambda: terrain.plant_trees(session, low, high, values["kind"].lower(),
                                                       values["density"], rng),
            "Grass & Flowers": lambda: terrain.scatter_plants(session, low, high, values["kind"].lower(),
                                                              values["density"], rng),
        }

        def job():
            yield 0, 1
            return jobs[name]()
        error = None
        try:
            self._run_with_progress(f"{name}...", job())
        except Exception as problem:  # what was changed stays undoable
            error = problem
        changes = session.changes()
        self._save_edited_chunks(session.take_touched())
        if changes:
            self.undo_stack.append(self._settled(changes))
            self.redo_stack.clear()
        if error is not None:
            self.status = f"{name} stopped: {error}" + (" · Ctrl+Z undoes the part done" if changes else "")
        elif changes:
            self.status = f"{name}: changed {len(changes):,} blocks · Ctrl+Z to undo"
        else:
            self.status = f"{name}: nothing to change in the selection"

    def _run_mob_filter(self, name, values):
        low, high = self.selection_world
        mob = values.get("mob", values.get("from"))
        try:
            edit = {
                "Change Mob Type": lambda: mobs.change_type(values["from"], values["to"]),
                "Make Invincible": lambda: mobs.set_flag(mob, "Invulnerable", values["on"]),
                "Stop Despawning": lambda: mobs.set_flag(mob, "PersistenceRequired", values["on"]),
                "Freeze (No AI)": lambda: mobs.set_flag(mob, "NoAI", values["on"]),
                "Add Potion Effect": lambda: mobs.add_effect(
                    mob, values["effect"], values["level"] - 1, -1 if values["forever"] else values["seconds"],
                    int(self.world.data_version)),
                "Remove Mobs": lambda: mobs.remove_type(mob),
            }[name]()
            changes, shown, count = mobs.edit_entities_in_box(self.world, self.dimension, low, high, edit)
        except Exception as error:
            self.status = f"{name} failed: {error}"
            return
        if not count:
            self.status = f"{name}: no matching mobs in the selection"
            return
        for (chunk_x, chunk_z), positions in shown.items():
            if self.entity_index is not None:
                self.entity_index.set_chunk(chunk_x, chunk_z, positions)
        self.undo_stack.append(changes)
        self.redo_stack.clear()
        self.status = f"{name}: {count:,} mobs · Ctrl+Z to undo · Ctrl+S to save"

    def _find_blocks(self, state):
        low, high = self.selection_world
        session = EditSession(self.world, self.dimension, self._edit_chunks)

        def job():
            yield 0, 1
            return terrain.find_blocks(session, low, high, state.name)
        found, total = self._run_with_progress(f"Finding {self._block_display_name(state.name)}...", job())
        if not found:
            self.status = f"No {self._block_display_name(state.name)} in the selection"
            return
        found = terrain.nearest_first(found, self.camera_pos)
        lines = [f"{x}, {y}, {z}    ({math.dist((x, y, z), self.camera_pos):.0f} blocks away)" for x, y, z in found]
        note = f"{total:,} found" + (f" · the nearest {len(found):,} are listed" if total > len(found) else "")
        dialog = ListDialog(f"{self._block_display_name(state.name)} in the selection", lines, note)
        dialog.ok_label = "Go There"
        chosen = self._run_dialog(dialog)
        self.status = f"{note}"
        if chosen is not None:
            x, y, z = found[chosen]
            self._goto_place(PlayerPlace((x + 0.5, y, z + 0.5), 0.0, 0.0, self.dimension), False)
            self.status = f"At {x}, {y}, {z} ({note})"

    # ---- Scatter Objects ----

    def _scatter_values(self):
        return self.filter_values[SCATTER]

    def _scatter_key(self):
        values = self._scatter_values()
        return (self.selection_world, self.dimension, self.scatter_seed,
                tuple(id(item["schematic"]) for item in values["objects"]),
                values["count"], values["spacing"], values["sink"], values["turn"], values["mirror"],
                values["avoid_water"])

    def _scatter_current_plan(self):
        """The previewed layout, while nothing it depends on has changed."""
        if self.scatter_plan is None or self.scatter_plan[0] != self._scatter_key():
            return None
        return self.scatter_plan[1]

    def _forget_scatter(self, variants=False):
        self.scatter_plan = None
        if variants:
            for turned in self.scatter_variants.values():
                self._drop_schematic_list(turned)
            self.scatter_variants = {}

    def _scatter_variant(self, schematic, turns, mirror):
        key = (id(schematic), turns, mirror)
        turned = self.scatter_variants.get(key)
        if turned is None:
            turned = schematic if not turns and not mirror else scatter.variant(schematic, turns, mirror)
            self.scatter_variants[key] = turned
        return turned

    def _add_scatter_files(self):
        self._release_camera_capture()
        root = tk.Tk()
        root.withdraw()
        try:
            from daiku.formats.schematic_files import FILE_TYPES
            paths = filedialog.askopenfilenames(parent=root, title=tr("Objects to scatter"),
                                                initialdir=self._schematic_folder(),
                                                filetypes=FILE_TYPES + [("All files", "*.*")])
        finally:
            root.destroy()
        if not paths:
            return
        from daiku.formats.schematic_files import load_file
        objects = self._scatter_values()["objects"]
        failed = []
        for path in map(Path, paths):
            self.schematic_dir = path.parent

            def job(p=path):
                yield 0, 1
                return load_file(p, self.minecraft_textures.block_shapes)
            try:
                schematic, _report = self._run_with_progress(f"Loading {path.name}...", job())
            except Exception as error:
                failed.append(f"{path.name}: {error}")
                continue
            schematic.name = path.stem
            objects.append({"name": path.stem, "schematic": schematic})
        self._forget_scatter()
        if failed:
            self._show_error("Some files could not be loaded", "\n".join(failed))
        self.status = f"{len(objects)} object{'s' if len(objects) != 1 else ''} to scatter · Preview to see the layout"

    def _add_scatter_copy(self):
        if not self.copy_stack:
            self.status = "No copies yet: copy something (Ctrl+C) or add a file"
            return
        lines = []
        for i, item in enumerate(self.copy_stack):
            w, h, l = item.size
            lines.append(f"#{i + 1}  {item.name or 'Copy'}   {w}×{l}×{h}")
        dialog = ListDialog("Add a copy to scatter", lines, "Your copies (Ctrl+C), newest first")
        dialog.ok_label = "Add"
        chosen = self._run_dialog(dialog)
        if chosen is None:
            return
        item = self.copy_stack[chosen]
        self._scatter_values()["objects"].append({"name": item.name or f"Copy #{chosen + 1}", "schematic": item})
        self._forget_scatter()
        self.status = f"Added {item.name or 'the copy'} · Preview to see the layout"

    def _remove_scatter_object(self, index):
        objects = self._scatter_values()["objects"]
        if 0 <= index < len(objects):
            gone = objects.pop(index)
            self._forget_scatter(variants=True)
            self.status = f"Removed {gone['name']}"

    def _shuffle_scatter(self):
        self.scatter_seed = random.randrange(1 << 30)
        had = self.scatter_plan is not None
        self._forget_scatter()
        if had:
            self._preview_scatter()
        else:
            self.status = "New random layout · Preview to see it"

    def _plan_scatter(self):
        values = self._scatter_values()
        low, high = self.selection_world
        session = EditSession(self.world, self.dimension, self._edit_chunks)
        sizes = [item["schematic"].size for item in values["objects"]]

        def job():
            yield 0, 1
            return scatter.plan_scatter(session, low, high, sizes, values["count"], values["spacing"],
                                        random.Random(self.scatter_seed), values["turn"], values["mirror"],
                                        values["sink"], values["avoid_water"])
        plan = self._run_with_progress("Finding spots on the ground...", job())
        self.scatter_plan = (self._scatter_key(), plan)
        return plan

    def _preview_scatter(self):
        values = self._scatter_values()
        if not self.world or not self.selection_world:
            self.status = "Select an area first (Select tool)"
            return
        if not values["objects"]:
            self.status = "Add an object first (Add Files… or Add a Copy…)"
            return
        try:
            plan = self._plan_scatter()
        except Exception as error:
            self.status = f"Scatter Objects: {error}"
            return
        wanted = values["count"]
        if not plan:
            self.status = "No room: no ground in the selection fits the objects (try less space between)"
        elif len(plan) < wanted:
            self.status = f"Preview: only {len(plan)} of {wanted} fit · Place builds them · Shuffle for another layout"
        else:
            self.status = f"Preview: {len(plan)} objects · Place builds them · Shuffle for another layout"

    def _run_scatter(self, values):
        if not values["objects"]:
            self.status = "Add an object first (Add Files… or Add a Copy…)"
            return
        plan = self._scatter_current_plan()
        if plan is None:
            try:
                plan = self._plan_scatter()
            except Exception as error:
                self.status = f"Scatter Objects: {error}"
                return
        if not plan:
            self.status = "No room: no ground in the selection fits the objects"
            return
        from daiku.pygame_app import CombinedChange
        objects = values["objects"]
        heights = WORLD_HEIGHT.get(self.dimension, (-64, 319))
        parts, touched, added = [], set(), 0

        def job():
            nonlocal added
            for number, placement in enumerate(plan, 1):
                turned = self._scatter_variant(objects[placement.index]["schematic"], placement.turns,
                                               placement.mirror)
                changes = BulkChanges()
                for _ in paste_iter(self._edit_chunk, turned, placement.origin, values["air"], True,
                                    heights, changes, touched):
                    pass
                if changes:
                    parts.append(changes)
                if turned.entities:
                    mob_changes, shown = paste_entities(self.world, self.dimension, turned.entities,
                                                        placement.origin, heights)
                    for (chunk_x, chunk_z), positions in shown.items():
                        if self.entity_index is not None:
                            self.entity_index.set_chunk(chunk_x, chunk_z, positions)
                    if mob_changes:
                        parts.append(mob_changes)
                        added += mob_changes.added
                yield number, len(plan)
        error = None
        try:
            self._run_with_progress(f"Placing {len(plan)} objects...", job())
        except Exception as problem:  # what was placed stays undoable
            error = problem
        self._save_edited_chunks(touched)
        if parts:
            self.undo_stack.append(self._settled(parts[0] if len(parts) == 1 else CombinedChange(parts)))
            self.redo_stack.clear()
        written = sum(len(part) for part in parts if isinstance(part, BulkChanges))
        self.scatter_seed = random.randrange(1 << 30)  # the next run is a new layout
        self._forget_scatter(variants=True)
        if error is not None:
            self.status = f"Scatter stopped: {error}" + (" · Ctrl+Z undoes the part done" if parts else "")
        else:
            mobs_note = f" · {added} entities" if added else ""
            self.status = f"Placed {len(plan)} objects · {written:,} blocks{mobs_note} · Ctrl+Z to undo"

    def _scatter_previewing(self):
        if self.active_tool != "filter" or self.filter_group != "Objects" or not self.world:
            return None
        return self._scatter_current_plan()

    def _draw_scatter_preview(self):
        plan = self._scatter_previewing()
        if not plan:
            return
        objects = self._scatter_values()["objects"]
        glEnable(GL_DEPTH_TEST)
        for number, placement in enumerate(plan):
            turned = self._scatter_variant(objects[placement.index]["schematic"], placement.turns,
                                           placement.mirror)
            glPushMatrix()
            glTranslatef(*placement.origin)
            buffers = self._schematic_list(turned) if number < 400 else None
            if buffers is not None:
                glEnable(GL_BLEND)
                glBlendColor(0.0, 0.0, 0.0, 0.7)
                glBlendFunc(GL_CONSTANT_ALPHA, GL_ONE_MINUS_CONSTANT_ALPHA)
                self._call_schematic_list(buffers)
                glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)
            glDisable(GL_TEXTURE_2D)
            glEnable(GL_BLEND)
            glLineWidth(1.5)
            glColor4f(1.0, 0.88, 0.12, 0.8)
            self._box_lines(*turned.size)
            glLineWidth(1.0)
            glPopMatrix()

    def _draw_scatter_labels(self):
        plan = self._scatter_previewing()
        if not plan:
            return
        w = self.size[0]
        self._rect(w / 2 - 170, 88, 340, 26, (0, 0, 0, 170))
        self._text(f"PREVIEW · {len(plan)} objects · Place to build them", w / 2, 94, YELLOW, 13, True, "center")

    # ---- Any angle (advanced): free turns around Y, X and Z ----

    FREE_PROGRESS_BLOCKS = 2_000_000
    FREE_AXES = ("y", "x", "z")

    def _free_value(self, axis=None):
        axis = axis or self.paste_free_axis
        return {"y": self.paste_free_angle, "x": self.paste_free_x, "z": self.paste_free_z}[axis]

    def _free_any(self):
        return bool(self.paste_free_angle or self.paste_free_x or self.paste_free_z)

    def _toggle_free_angle(self):
        self.paste_free_on = not self.paste_free_on
        if not self.paste_free_on and self._free_any():
            self._set_free_angles(0, 0, 0)
        self.paste_align = None
        self.status = ("Any angle: choose Y (turn), X or Z (tilt) · −/+ or [ ] (Shift: 15°) · "
                       "Align to 2 points lines it up with a road" if self.paste_free_on else "Any angle off")

    def _set_free_axis(self, axis):
        self.paste_free_axis = axis
        what = {"y": "turns it around the up axis", "x": "tilts it around the east-west axis",
                "z": "tilts it around the north-south axis"}[axis]
        self.status = f"{axis.upper()} angle {self._signed_angle(self._free_value(axis)):g}°: {what}"

    # Ratios: blocks along : blocks across. Walls at these angles step in an
    # even, repeating pattern (how builders make slanted walls by hand).
    FREE_RATIOS = ((3, 1), (2, 1), (1, 1), (1, 2), (1, 3))

    @staticmethod
    def _ratio_angle(along, across):
        return round(math.degrees(math.atan2(across, along)), 2)

    @staticmethod
    def _signed_angle(angle):
        """333.43 → −26.57: the angle as people say it."""
        angle = angle - 360 if angle > 180 else angle
        return round(angle, 2)

    def _ratio_matches(self, angle, along, across, within=0.01):
        """The angle is the ratio's, turned by quarter turns or mirrored."""
        angle = abs(self._signed_angle(angle))
        return abs((angle - self._ratio_angle(along, across) + 45) % 90 - 45) < within

    def _free_ratio_name(self, angle=None):
        """'2:1' when the angle is one of the ratios (any quarter turn of it)."""
        angle = self._free_value() if angle is None else angle
        for along, across in self.FREE_RATIOS:
            if self._ratio_matches(angle, along, across):
                return f"{along}:{across}"
        return None

    def _set_free_ratio(self, along, across):
        self._set_free_angle(self._ratio_angle(along, across))
        self.status = (f"{along}:{across} = {self._ratio_angle(along, across):g}° · every {along} block"
                       f"{'s' if along > 1 else ''} along, {across} across: the steps repeat evenly · " + self.status)

    def _step_free_angle(self, step):
        if pygame.key.get_mods() & pygame.KMOD_SHIFT:
            step *= 15
        current = self._free_value()
        if current != int(current):
            # From a ratio's angle, the first step lands on a whole degree.
            base = math.floor(current) if step > 0 else math.ceil(current)
            self._set_free_angle(base + step)
        else:
            self._set_free_angle(current + step)

    def _free_rotated(self, base, angles=None):
        from daiku.editing.free_rotate import rotate_xyz
        ax, ay, az = angles if angles is not None else (self.paste_free_x, self.paste_free_angle, self.paste_free_z)
        shapes = self.minecraft_textures.block_shapes
        try:
            if base.volume > self.FREE_PROGRESS_BLOCKS:
                def job():
                    yield 0, 1
                    return rotate_xyz(base, ax, ay, az, shapes)
                return self._run_with_progress("Turning...", job())
            return rotate_xyz(base, ax, ay, az, shapes)
        except Exception as error:
            self.status = f"Could not turn it: {type(error).__name__}: {error}"
            return None

    @staticmethod
    def _clean_angle(angle):
        angle = round(float(angle), 2) % 360.0
        return int(angle) if angle == int(angle) else angle

    def _set_free_angle(self, angle, axis=None):
        axis = axis or self.paste_free_axis
        values = {"x": self.paste_free_x, "y": self.paste_free_angle, "z": self.paste_free_z}
        values[axis] = angle
        self._set_free_angles(values["x"], values["y"], values["z"])

    def _set_free_angles(self, ax, ay, az, keep_centre=True):
        if self.paste_schematic is None:
            return
        ax, ay, az = (self._clean_angle(v) for v in (ax, ay, az))
        base = self.paste_free_base if self.paste_free_base is not None else self.paste_schematic
        old = self.paste_schematic
        if not (ax or ay or az):
            new, self.paste_free_base = base, None
        else:
            new = self._free_rotated(base, (ax, ay, az))
            if new is None:
                return
            self.paste_free_base = base
        self.paste_free_x, self.paste_free_angle, self.paste_free_z = ax, ay, az
        self.paste_free_on = self.paste_free_on or bool(ax or ay or az)
        if new is not old:
            self.paste_schematic = new
            self._drop_schematic_list(old)
            if self.paste_dest is not None and keep_centre:
                ow, _oh, ol = old.size
                nw, _nh, nl = new.size
                x, y, z = self.paste_dest
                self.paste_dest = (x + (ow - nw) // 2, y, z + (ol - nl) // 2)
        width, height, length = new.size
        report = getattr(new, "fix_report", None) if (ax or ay or az) else None
        fixes = ""
        if report:
            parts = []
            if report["gaps_closed"]:
                parts.append(f"{report['gaps_closed']} cracks closed")
            if report["reattached"]:
                parts.append(f"{report['reattached']} put back on walls")
            if report["dropped"]:
                parts.append(f"{report['dropped']} with no wall left out")
            fixes = " · " + ", ".join(parts) if parts else ""
        shown = []
        for axis, value in (("Y", ay), ("X", ax), ("Z", az)):
            if value or axis == "Y":
                ratio = self._free_ratio_name(value) if value else None
                shown.append(f"{axis} {self._signed_angle(value):g}°" + (f" ({ratio})" if ratio else ""))
        self.status = f"{' · '.join(shown)}{fixes} · {width}W × {length}L × {height}H"

    # ---- Paste while looking around (right mouse held): MCEdit's reticle ----

    def _paste_air_distance(self):
        """How far in front the copy floats: the wheel's tool distance, but
        never so close that the copy swallows the camera."""
        width, height, length = self.paste_schematic.size
        return max(float(self.tool_distance), math.sqrt(width * width + height * height + length * length) / 2 + 3)

    def _paste_aim_origin(self):
        """Low corner of the copy at the reticle: on top of the block aimed
        at when one is near, else floating in the air in front."""
        if self.paste_schematic is None:
            return None
        centre = (self.size[0] // 2, self.size[1] // 2)
        origin, direction = self._screen_ray(centre)
        distance = self._paste_air_distance()
        width, height, length = self.paste_schematic.size
        hit = self._pick_block(centre)
        if hit is not None and math.dist(origin, (hit[0] + 0.5, hit[1] + 0.5, hit[2] + 0.5)) <= distance:
            low_y, high_y = WORLD_HEIGHT.get(self.dimension, (-64, 319))
            return (hit[0] - width // 2, max(low_y, min(high_y - height + 1, hit[1] + 1)), hit[2] - length // 2)
        point = [math.floor(origin[i] + direction[i] * distance) for i in range(3)]
        low_y, high_y = WORLD_HEIGHT.get(self.dimension, (-64, 319))
        return (point[0] - width // 2, max(low_y, min(high_y - height + 1, point[1] - height // 2)),
                point[2] - length // 2)

    def _update_paste_aim(self):
        """Each frame while right mouse is held with a copy in hand."""
        if (self.active_tool == "paste" and self.paste_schematic is not None and self.camera_locked
                and self.paste_align is None and not self.top_view):
            self.paste_aim = self._paste_aim_origin()
            if self.paste_dest is None:
                self.paste_hover = self.paste_aim
        else:
            self.paste_aim = None

    def _paste_place_aim(self):
        """Left click while right mouse is held: set the copy down at the reticle."""
        aim = self._paste_aim_origin()
        if aim is None:
            return
        self.paste_dest = aim
        self.paste_hover_face = None
        self.status = (f"Placed at {aim[0]}, {aim[1]}, {aim[2]} · wheel while looking: nearer / further · "
                       "Enter to paste")

    def _draw_paste_aim(self):
        """Where a click would move the placed copy, as an outline."""
        aim = getattr(self, "paste_aim", None)
        if aim is None or self.paste_dest is None or aim == self.paste_dest:
            return
        width, height, length = self.paste_schematic.size
        glDisable(GL_TEXTURE_2D)
        glEnable(GL_BLEND)
        glLineWidth(2.0)
        glDisable(GL_DEPTH_TEST)  # seen through the copy too
        glColor4f(1.0, 1.0, 1.0, 0.8)
        glPushMatrix()
        glTranslatef(*aim)
        self._box_lines(width, height, length)
        glPopMatrix()
        glLineWidth(1.0)
        glEnable(GL_DEPTH_TEST)

    # ---- Align to 2 points (a road, a slope) ----

    def _start_align(self):
        if self.paste_schematic is None:
            return
        self.paste_align = []
        self.paste_align_hover = None
        self.status = ("Align: click the first point on the road (the copy's X side will run toward the "
                       "second) · Esc cancels")

    def _align_click(self, pos):
        hit = self._pick_block(pos)
        if hit is None:
            self.status = "Align: aim at a block on the road"
            return
        self.paste_align.append(tuple(int(v) for v in hit))
        if len(self.paste_align) == 1:
            self.status = f"Align: first point {hit[0]}, {hit[1]}, {hit[2]} · now click the second point"
            return
        a, b = self.paste_align
        self.paste_align = None
        if (a[0], a[2]) == (b[0], b[2]):
            self.status = "Align: the two points are in the same column · try two points further apart"
            return
        from daiku.editing.free_rotate import align_angles
        ax, ay, az = align_angles(a, b, self.paste_align_slope)
        self._set_free_angles(ax, ay, az, keep_centre=False)
        # Centre the copy on the middle of the line, standing on the lower point.
        width, height, length = self.paste_schematic.size
        mid_x, mid_z = (a[0] + b[0] + 1) / 2.0, (a[2] + b[2] + 1) / 2.0
        self.paste_dest = (int(round(mid_x - width / 2.0)), min(a[1], b[1]) + 1, int(round(mid_z - length / 2.0)))
        ratio = self._free_ratio_name(ay)
        near = ""
        if not ratio:
            close = [f"{p}:{q}" for p, q in self.FREE_RATIOS if self._ratio_matches(ay, p, q, 3)]
            if close:
                near = f" · close to {close[0]}: press it for even steps"
        slope = f" · tilted {az:g}° up the slope" if az else ""
        self.status = (f"Aligned to the road: turned {self._signed_angle(ay):g}°{slope}{near} · drag it beside the road · "
                       "Turn Y (E) swaps which side runs along it")

    def _cancel_align(self):
        self.paste_align = None
        self.status = "Align cancelled"

    def _draw_align_markers(self):
        if self.paste_align is None:
            return
        points = list(self.paste_align)
        if self.paste_align_hover is not None:
            points.append(tuple(self.paste_align_hover))
        if not points:
            return
        glDisable(GL_TEXTURE_2D)
        glDisable(GL_DEPTH_TEST)
        glEnable(GL_BLEND)
        glLineWidth(3.0)
        for i, (x, y, z) in enumerate(points):
            glColor4f(1.0, 0.55, 0.1, 1.0) if i < len(self.paste_align) else glColor4f(1.0, 1.0, 1.0, 0.7)
            glPushMatrix()
            glTranslatef(x - 0.02, y - 0.02, z - 0.02)
            self._box_lines(1.04, 1.04, 1.04)
            glPopMatrix()
        if len(points) == 2:
            (x0, y0, z0), (x1, y1, z1) = points
            glColor4f(1.0, 0.55, 0.1, 1.0)
            glBegin(GL_LINES)
            glVertex3f(x0 + 0.5, y0 + 1.02, z0 + 0.5)
            glVertex3f(x1 + 0.5, y1 + 1.02, z1 + 0.5)
            glEnd()
        glLineWidth(1.0)
        glEnable(GL_DEPTH_TEST)

    # ---- which way Turn / Roll / Flip / Mirror go ----

    AXIS_COLORS = {"x": (1.0, 0.45, 0.45), "y": (0.45, 0.95, 0.45), "z": (0.5, 0.65, 1.0)}
    # kind: (axis, a, b): a quarter turn takes direction a to direction b.
    TURNS = {"rotate": ("y", (0, 0, -1), (-1, 0, 0)), "roll": ("x", (0, 1, 0), (0, 0, 1)),
             "roll_z": ("z", (0, 1, 0), (-1, 0, 0))}

    def _paste_axis_kind(self):
        if self.active_tool != "paste" or self.paste_schematic is None:
            return None
        mouse = pygame.mouse.get_pos()
        for kind, rect in self.paste_axis_rects.items():
            if self._inside(rect, mouse):
                if kind == "mirror":
                    yaw = self.yaw % 360
                    kind = "mirror_z" if (45 <= yaw < 135 or 225 <= yaw < 315) else "mirror_x"
                return kind
        kind, when = self.paste_axis_flash
        return kind if time.perf_counter() - when < 1.5 else None

    def _paste_axis_frame(self):
        origin = self.paste_dest or self.paste_hover
        if origin is None or self.paste_schematic is None or self.top_view:
            return None
        size = self.paste_schematic.size
        centre = tuple(origin[i] + size[i] / 2.0 for i in range(3))
        return centre, size

    def _draw_paste_axes_3d(self):
        self._update_paste_aim()
        self._draw_paste_aim()
        self._draw_align_markers()
        kind = self._paste_axis_kind()
        frame = self._paste_axis_frame() if self.active_tool == "paste" else None
        if frame is None:
            return
        centre, size = frame
        glDisable(GL_TEXTURE_2D)
        glDisable(GL_DEPTH_TEST)
        glEnable(GL_BLEND)
        glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)
        # The three axes from the middle of the object: X east, Y up, Z south.
        glLineWidth(2.0)
        glBegin(GL_LINES)
        for i, axis in enumerate("xyz"):
            length = size[i] / 2.0 + 2.0
            glColor4f(*self.AXIS_COLORS[axis], 0.9)
            glVertex3f(*centre)
            tip = list(centre)
            tip[i] += length
            glVertex3f(*tip)
        glEnd()
        if kind in self.TURNS:
            axis, a, b = self.TURNS[kind]
            i = "xyz".index(axis)
            color = self.AXIS_COLORS[axis]
            # The axis through the object, then a ring around it with an arrow
            # going the way a press turns the object.
            glLineWidth(3.0)
            glColor4f(*color, 1.0)
            glBegin(GL_LINES)
            ends = [list(centre), list(centre)]
            ends[0][i] -= size[i] / 2.0 + 3.0
            ends[1][i] += size[i] / 2.0 + 3.0
            glVertex3f(*ends[0])
            glVertex3f(*ends[1])
            glEnd()
            radius = max(size[j] for j in range(3) if j != i) / 2.0 + 1.5
            points = []
            for step in range(46):
                t = math.radians(step * 6)  # 0..270 degrees
                points.append(tuple(centre[j] + radius * (a[j] * math.cos(t) + b[j] * math.sin(t))
                                    for j in range(3)))
            glBegin(GL_LINE_STRIP)
            for point in points:
                glVertex3f(*point)
            glEnd()
            # Arrowhead at the end of the arc (t = 270°, heading toward a).
            end = points[-1]
            heading = a
            outward = tuple(-c for c in b)  # at 270° the radius points along -b
            glBegin(GL_LINES)
            for side in (1, -1):
                glVertex3f(*end)
                glVertex3f(*(end[j] - heading[j] * 1.2 + outward[j] * 0.7 * side for j in range(3)))
            glEnd()
        elif kind in ("mirror_x", "mirror_z", "flip"):
            # The plane the object is mirrored across.
            i = {"mirror_x": 0, "mirror_z": 2, "flip": 1}[kind]
            color = self.AXIS_COLORS["xyz"[i]]
            others = [j for j in range(3) if j != i]
            corners = []
            for u, v in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
                point = list(centre)
                point[others[0]] += u * (size[others[0]] / 2.0 + 1.0)
                point[others[1]] += v * (size[others[1]] / 2.0 + 1.0)
                corners.append(point)
            glColor4f(*color, 0.25)
            glBegin(GL_QUADS)
            for point in corners:
                glVertex3f(*point)
            glEnd()
            glLineWidth(2.0)
            glColor4f(*color, 0.9)
            glBegin(GL_LINE_STRIP)
            for point in corners + corners[:1]:
                glVertex3f(*point)
            glEnd()
        glLineWidth(1.0)
        glEnable(GL_DEPTH_TEST)

    def _draw_paste_axes_2d(self):
        frame = self._paste_axis_frame() if self.active_tool == "paste" else None
        if frame is None:
            return
        centre, size = frame
        kind = self._paste_axis_kind()
        names = {"x": "X east", "y": "Y up", "z": "Z south"}
        for i, axis in enumerate("xyz"):
            tip = list(centre)
            tip[i] += size[i] / 2.0 + 2.5
            screen = self._line_screen([c - 0.5 for c in tip])
            if screen is not None:
                color = tuple(int(c * 255) for c in self.AXIS_COLORS[axis])
                width = self._text_width(names[axis], 12) + 10
                self._rect(screen[0] - width / 2, screen[1] - 9, width, 18, (0, 0, 0, 160))
                self._text(names[axis], screen[0], screen[1] - 7, color, 12, True, "center")
        if kind is not None:
            text = {"rotate": "Turns around Y (up): north side → west",
                    "roll": "Rolls around X (east-west): top → south",
                    "roll_z": "Rolls around Z (north-south): top → west",
                    "flip": "Flips upside down: top → bottom",
                    "mirror_x": "Mirrors east ↔ west", "mirror_z": "Mirrors north ↔ south"}[kind]
            # Under the object, clear of the axis names.
            screen = self._line_screen([centre[0] - 0.5, centre[1] - size[1] / 2.0 - 1.0, centre[2] - 0.5])
            if screen is not None:
                width = self._text_width(text, 13) + 16
                self._rect(screen[0] - width / 2, screen[1] + 4, width, 22, (0, 0, 0, 190))
                self._text(text, screen[0], screen[1] + 8, YELLOW, 13, True, "center")

    # ---- Clone (Ctrl+D) ----

    def _clone_selection(self):
        """MCEdit's Clone: pick up a copy of the selection where it is, then
        drag it (or click elsewhere) and press Paste. Not added to the copies."""
        if not self.world or not self.selection_world:
            self.status = "Select a region first, then Clone (Ctrl+D)"
            return
        low, high = self.selection_world
        volume = (high[0] - low[0] + 1) * (high[1] - low[1] + 1) * (high[2] - low[2] + 1)
        if volume > self.MAX_COPY_BLOCKS:
            self.status = f"Selection is too large to clone ({volume:,} blocks; limit {self.MAX_COPY_BLOCKS:,})"
            return
        self._unfocus_field()
        schematic = self._extract(low, high, f"Cloning {volume:,} blocks...")
        if schematic is None:
            return
        schematic.name = "clone"
        self._start_paste(schematic)
        self.paste_clone_origin = tuple(low)
        self.paste_repeat = 1
        self.paste_dest = tuple(low)
        self.status = ("Clone: drag a face of the copy to move it, or click where it should go · "
                       "Repeat makes a row of copies · Enter pastes")

    def _set_paste_repeat(self, value):
        self.paste_repeat = max(1, min(64, int(value)))
        self.status = f"Repeat: {self.paste_repeat} copies, each moved as far as the first"

    def _paste_targets(self, dest):
        """Where copies go: dest, then (Repeat) one more step each time."""
        origin = self.paste_clone_origin
        if origin is None or self.paste_repeat <= 1:
            return [tuple(dest)]
        step = tuple(dest[i] - origin[i] for i in range(3))
        if step == (0, 0, 0):
            return [tuple(dest)]
        return [tuple(origin[i] + step[i] * k for i in range(3)) for k in range(1, self.paste_repeat + 1)]

    # ---- Waypoints, Options, Help ----

    def _open_waypoints(self):
        if not self.world or self.world_path is None:
            self.status = "Open a world first"
            return
        points = preferences.load_waypoints(self.world_path)
        dialog = WaypointsDialog(points, self.dimension, self.camera_pos)
        action, payload = self._run_dialog(dialog) or ("close", None)
        if dialog.changed:
            points = dialog.waypoints
            preferences.save_waypoints(self.world_path, points)
        if action == "add":
            yaw = (self.yaw - 180.0 + 180.0) % 360.0 - 180.0
            points.append({"name": payload, "dimension": self.dimension,
                           "pos": [round(v, 2) for v in (self.camera_pos[0], self.camera_pos[1] - self.EYE_HEIGHT,
                                                          self.camera_pos[2])],
                           "yaw": round(yaw, 1), "pitch": round(-self.pitch, 1)})
            preferences.save_waypoints(self.world_path, points)
            self.status = f"Waypoint \"{payload}\" saved · Waypoints to go back to it"
        elif action == "go":
            place = PlayerPlace(tuple(payload["pos"]), payload["yaw"], payload["pitch"], payload["dimension"])
            self._goto_place(place, True)
            self.status = f"At waypoint \"{payload['name']}\""
        elif action == "coords":
            x, y, z = payload
            self._goto_place(PlayerPlace((x + 0.5, y, z + 0.5), 0.0, 0.0, self.dimension), False)
            self.status = f"Camera near {x}, {y}, {z}"

    def _open_options(self):
        result = self._run_dialog(OptionsDialog(self.options))
        if result is not None:
            if result.get("schematic_folder") != self.options.get("schematic_folder"):
                self.schematic_dir = None  # Import / Export start in the new folder
            language_changed = result.get("language") != self.options.get("language")
            pack_changed = result.get("resource_pack") != self.options.get("resource_pack")
            # The View panel's distances may have moved while the dialog was open.
            result.update({key: self.options[key] for key in ("view_distance", "detail_distance",
                                                                "hide_back_faces", "mod_block_outline")})
            vsync_changed = result.get("vsync") != self.options.get("vsync")
            self.options = result
            preferences.save_options(self.options)
            if vsync_changed:
                self._apply_vsync()
            if language_changed:
                self._apply_language()
            self.status = "Options saved"
            if pack_changed:
                self._reload_textures()

    def _apply_language(self):
        """Use the language chosen in Options (from the next frame on; the
        names of blocks and items follow it as well)."""
        from daiku import game_names
        i18n.set_language(i18n.resolve(self.options.get("language", i18n.AUTO)))
        textures = getattr(self, "minecraft_textures", None)
        game_names.configure(getattr(textures, "jar_path", None), i18n.current())

    def _open_help(self):
        self._run_dialog(HelpDialog())
