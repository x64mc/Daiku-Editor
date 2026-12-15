"""The schematic library: a folder of schematic files shown as 3D thumbnails
(MCEdit's Import tool lists Documents/MCEdit/Schematics the same way), to
import with a click, and batch conversion of old .schematic files.

Kept light on memory: the files of a page are read one at a time on a
worker thread; each is drawn once into a small image (about 100 KB of video
memory) and its blocks and 3D mesh are let go straight away. The images are
also saved in a small cache (thumbnail_cache), so a folder shown before
opens without reading its files. Files bigger than BIG_VOLUME blocks are not
loaded at all: a coarse copy is made by streaming the file (coarse_preview),
so a 769^3 schematic needs tens of megabytes instead of gigabytes.

A mixin of PygameEditor: it uses the editor's drawing helpers (_rect,
_text, _button) and its copy-preview mesh code.
"""
from __future__ import annotations

import math
import threading
import time
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tkinter import filedialog

import numpy as np
import pygame
from OpenGL.GL import (
    GL_BLEND, GL_COLOR_ATTACHMENT0, GL_COLOR_BUFFER_BIT, GL_COLOR_CLEAR_VALUE, GL_DEPTH_ATTACHMENT,
    GL_DEPTH_BUFFER_BIT, GL_DEPTH_COMPONENT24, GL_DEPTH_TEST, GL_FRAMEBUFFER, GL_FRAMEBUFFER_COMPLETE,
    GL_LINEAR, GL_MODELVIEW, GL_PROJECTION, GL_RENDERBUFFER, GL_RGB, GL_RGBA, GL_RGBA8, GL_SCISSOR_TEST,
    GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_TEXTURE_MIN_FILTER, GL_UNSIGNED_BYTE, glBegin, glBindFramebuffer,
    glBindRenderbuffer, glBindTexture, glCheckFramebufferStatus, glClear, glClearColor, glColor3f, glColor4f,
    glDeleteBuffers, glDeleteTextures, glDisable, glEnable, glEnd, glFramebufferRenderbuffer, glGenFramebuffers,
    glGenRenderbuffers, glGenTextures, glGetFloatv, glLoadIdentity, glMatrixMode, glOrtho, glReadPixels,
    glRenderbufferStorage, glRotatef, glScissor, glTexCoord2f, glTexImage2D, glTexParameteri, glTranslatef,
    glVertex2f, glViewport, GL_QUADS,
)

from daiku import thumbnail_cache
from daiku.i18n import tr
from daiku.formats.coarse_preview import Cancelled, coarse_from_schematic, read_coarse
from daiku.formats.schematic_files import EXTENSIONS
from daiku.formats.schematic_files import load_file as load_schematic_file
from daiku.formats.schematic_files import save_file as save_schematic_file
from daiku.render.block_models import clear_caches as clear_model_caches

WHITE = (237, 237, 237)
MUTED = (155, 155, 155)
YELLOW = (244, 239, 0)
THUMB_BACKGROUND = (24, 30, 40)
CONVERTED_FOLDER = "converted"
BIG_VOLUME = 8_000_000  # blocks; bigger files get a coarse preview made from a stream
MANY_STATES = 2048


def _thumbnail_job(path, shapes, build_quads, build_coarse_quads, cancel, progress):
    """Worker thread: what the tile needs, never the file's blocks.
    -> {"image": Surface} from the cache, {"quads", "draw"} to be drawn,
    or {} when only the box can be shown. Always with "dims" when known."""
    hit = thumbnail_cache.lookup(path)
    if hit is not None:
        image, dims, coarse = hit
        try:
            return {"image": pygame.image.load(str(image)), "dims": dims, "coarse": coarse}
        except (pygame.error, OSError):
            pass
    kind, dims, coarse = read_coarse(path, BIG_VOLUME, cancel, on_size=lambda size: progress.update(dims=size))
    if kind == "small":
        schematic, _report = load_schematic_file(path, shapes)
        if cancel.is_set():
            raise Cancelled
        size = schematic.size
        if len(schematic.palette) > MANY_STATES:
            # Thousands of different states (an "every block" test file): each
            # needs its own shape, seconds of work for a 184-pixel picture.
            coarse = coarse_from_schematic(schematic)
            del schematic
            return {"quads": build_coarse_quads(coarse), "draw": coarse.size, "dims": size, "coarse": False}
        quads = build_quads(schematic)
        del schematic  # only the mesh goes back; the blocks are oreed here
        return {"quads": quads, "draw": size, "dims": size, "coarse": False}
    if kind == "coarse":
        return {"quads": build_coarse_quads(coarse), "draw": coarse.size, "dims": dims, "coarse": True}
    return {"dims": dims, "coarse": False}


class LibraryMixin:
    library = None
    library_executor = None
    LIBRARY_TILE = (200, 196)
    _thumb_target = None  # (framebuffer, colour, depth, w, h)

    @property
    def _thumb_size(self):
        return self.LIBRARY_TILE[0] - 16, self.LIBRARY_TILE[1] - 66

    # ---- Opening and the folder's contents ----

    def _open_library(self, folder=None):
        if not self.world:
            self.status = "Open a world first"
            return
        if self.library_executor is None:
            self.library_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="library")
        self._release_camera_capture()
        self._library_show(Path(folder or self._schematic_folder()))

    def _library_show(self, folder: Path):
        old = self.library
        if old is not None:
            self._library_forget(old)
        try:
            children = sorted(folder.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            children = []
        folders = [p for p in children if p.is_dir() and not p.name.startswith(".")]
        files = [p for p in children if p.is_file() and p.suffix.lower() in EXTENSIONS]
        entries = ([("up", folder.parent)] if folder.parent != folder else []) + \
            [("folder", p) for p in folders] + [("file", p) for p in files]
        self.library = {"folder": folder, "entries": entries, "page": 0, "items": {}, "job": None,
                        "legacy": sum(1 for p in files if p.suffix.lower() == ".schematic")}
        self.schematic_dir = folder

    def _library_forget(self, library, keep=()):
        """Let go of the tiles not in ``keep`` (their images too) and stop
        working on a file that is no longer shown."""
        job = library.get("job")
        if job is not None and job[0] not in keep:
            job[2].set()
            library["job"] = None
        for path in list(library["items"]):
            if path in keep:
                continue
            item = library["items"].pop(path)
            if item.get("texture"):
                glDeleteTextures([item["texture"]])

    def _close_library(self):
        if self.library is not None:
            self._library_forget(self.library)
        self.library = None
        clear_model_caches()  # block shapes made for previews: built again when needed

    def _library_item(self, path: Path):
        items = self.library["items"]
        item = items.get(path)
        if item is None:
            item = items[path] = {"state": "queued", "texture": None, "dims": None, "coarse": False,
                                  "error": None, "progress": {}}
        return item

    def _library_pump(self, visible):
        """One file at a time: collect a finished thumbnail, start the next."""
        library = self.library
        job = library["job"]
        if job is not None:
            path, future, cancel = job
            if not future.done():
                return
            library["job"] = None
            item = library["items"].get(path)
            if item is not None and not cancel.is_set():
                try:
                    self._library_finish(path, item, future.result())
                except Cancelled:
                    item["state"] = "queued"
                except Exception as error:
                    item["state"], item["error"] = "error", f"{type(error).__name__}: {error}"
        for path in visible:
            item = self._library_item(path)
            if item["state"] == "queued":
                item["state"] = "working"
                cancel = threading.Event()
                future = self.library_executor.submit(
                    _thumbnail_job, path, self.minecraft_textures.block_shapes, self._build_schematic_quads,
                    self._build_coarse_quads, cancel, item["progress"])
                library["job"] = (path, future, cancel)
                return

    def _build_coarse_quads(self, schematic):
        """Worker thread: a coarse copy is drawn as plain textured cubes."""
        from daiku.render.schematic_mesh import schematic_quads
        from daiku.pygame_app import _block_color
        tex = self.minecraft_textures
        return schematic_quads(schematic, self._icon_face, lambda name: tex.block_shapes.get(name) == "cross",
                               _block_color, None)

    def _library_finish(self, path, item, result):
        item["dims"], item["coarse"] = result.get("dims"), result.get("coarse", False)
        if "image" in result:
            item["texture"], item["state"] = self._texture_from_surface(result["image"]), "done"
        elif result.get("quads") is not None:
            surface = self._render_thumbnail(result["quads"], result["draw"])
            item["texture"], item["state"] = self._texture_from_surface(surface), "done"
            thumbnail_cache.store(path, lambda target: pygame.image.save(surface, str(target)),
                                  item["dims"], item["coarse"])
        else:
            item["state"] = "box"

    # ---- Thumbnails as images ----

    def _render_thumbnail(self, quads, size):
        """Draws a copy's mesh once into an off-screen image (MCEdit's
        ThumbView angle) and frees the mesh; -> pygame Surface."""
        w, h = self._thumb_size
        target = self._thumb_target
        if target is None or target[3:] != (w, h):
            framebuffer = int(glGenFramebuffers(1))
            colour, depth = (int(v) for v in glGenRenderbuffers(2))
            glBindRenderbuffer(GL_RENDERBUFFER, colour)
            glRenderbufferStorage(GL_RENDERBUFFER, GL_RGBA8, w, h)
            glBindRenderbuffer(GL_RENDERBUFFER, depth)
            glRenderbufferStorage(GL_RENDERBUFFER, GL_DEPTH_COMPONENT24, w, h)
            glBindRenderbuffer(GL_RENDERBUFFER, 0)
            glBindFramebuffer(GL_FRAMEBUFFER, framebuffer)
            glFramebufferRenderbuffer(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_RENDERBUFFER, colour)
            glFramebufferRenderbuffer(GL_FRAMEBUFFER, GL_DEPTH_ATTACHMENT, GL_RENDERBUFFER, depth)
            target = self._thumb_target = (framebuffer, colour, depth, w, h)
        buffers = self._upload_schematic_quads(quads)
        clear = glGetFloatv(GL_COLOR_CLEAR_VALUE)
        glBindFramebuffer(GL_FRAMEBUFFER, target[0])
        try:
            if glCheckFramebufferStatus(GL_FRAMEBUFFER) != GL_FRAMEBUFFER_COMPLETE:
                raise RuntimeError("off-screen drawing is not available")
            glViewport(0, 0, w, h)
            glDisable(GL_SCISSOR_TEST)
            glClearColor(*(c / 255.0 for c in THUMB_BACKGROUND), 1.0)
            glClear(GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT)
            self._thumbnail_view(size, w, h)
            glEnable(GL_DEPTH_TEST)
            glDisable(GL_BLEND)
            self._call_schematic_list(buffers)
            pixels = np.frombuffer(glReadPixels(0, 0, w, h, GL_RGB, GL_UNSIGNED_BYTE), np.uint8).reshape(h, w, 3)
        finally:
            glBindFramebuffer(GL_FRAMEBUFFER, 0)
            glClearColor(*clear)
            glViewport(0, 0, *self.size)
            ids = [vbo for vbo in buffers[0::2] if vbo]
            if ids:
                glDeleteBuffers(len(ids), ids)
            self._begin_ui()
        return pygame.image.frombuffer(np.ascontiguousarray(pixels[::-1]).tobytes(), (w, h), "RGB")

    @staticmethod
    def _thumbnail_view(size, w, h):
        width, height, length = size
        radius = 0.5 * math.sqrt(width * width + height * height + length * length) + 0.5
        aspect = w / max(1, h)
        glMatrixMode(GL_PROJECTION)
        glLoadIdentity()
        glOrtho(-radius * aspect, radius * aspect, -radius, radius, -4 * radius - 10, 4 * radius + 10)
        glMatrixMode(GL_MODELVIEW)
        glLoadIdentity()
        glRotatef(30.0, 1.0, 0.0, 0.0)
        glRotatef(-45.0, 0.0, 1.0, 0.0)
        glTranslatef(-width / 2, -height / 2, -length / 2)

    @staticmethod
    def _texture_from_surface(surface):
        texture = int(glGenTextures(1))
        glBindTexture(GL_TEXTURE_2D, texture)
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR)
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR)
        data = pygame.image.tostring(surface, "RGBA", True)
        glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, surface.get_width(), surface.get_height(), 0,
                     GL_RGBA, GL_UNSIGNED_BYTE, data)
        return texture

    @staticmethod
    def _draw_texture(texture, rect):
        x, y, w, h = rect
        glEnable(GL_TEXTURE_2D)
        glBindTexture(GL_TEXTURE_2D, texture)
        glColor4f(1, 1, 1, 1)
        glBegin(GL_QUADS)
        glTexCoord2f(0, 1); glVertex2f(x, y)
        glTexCoord2f(1, 1); glVertex2f(x + w, y)
        glTexCoord2f(1, 0); glVertex2f(x + w, y + h)
        glTexCoord2f(0, 0); glVertex2f(x, y + h)
        glEnd()
        glDisable(GL_TEXTURE_2D)

    def _draw_size_box(self, size, rect, pulse):
        """A file whose blocks are not shown (yet): its box, in proportion."""
        x, y, w, h = (int(v) for v in rect)
        glViewport(x, self.size[1] - y - h, w, h)
        glEnable(GL_SCISSOR_TEST)
        glScissor(x, self.size[1] - y - h, w, h)
        self._thumbnail_view(size, w, h)
        glow = 0.55 + 0.3 * math.sin(pygame.time.get_ticks() / 180.0) if pulse else 0.7
        glColor3f(glow, glow, glow)
        self._box_lines(*size)
        glDisable(GL_SCISSOR_TEST)
        glViewport(0, 0, *self.size)
        self._begin_ui()

    # ---- Layout ----

    def _library_layout(self):
        w, h = self.size
        x, y, pw, ph = 40, 52, w - 80, h - 104
        tile_w, tile_h = self.LIBRARY_TILE
        gap = 10
        columns = max(1, (pw - 20 + gap) // (tile_w + gap))
        rows = max(1, (ph - 110 + gap) // (tile_h + gap))
        per_page = columns * rows
        entries = self.library["entries"]
        pages = max(1, -(-len(entries) // per_page))
        self.library["page"] = max(0, min(self.library["page"], pages - 1))
        first = self.library["page"] * per_page
        grid_x = x + (pw - (columns * (tile_w + gap) - gap)) / 2
        tiles = []
        for i, (kind, path) in enumerate(entries[first:first + per_page]):
            col, row = i % columns, i // columns
            tiles.append(((grid_x + col * (tile_w + gap), y + 64 + row * (tile_h + gap), tile_w, tile_h), kind, path))
        buttons = [("Close", (x + pw - 100, y + 12, 88, 34)),
                   ("Open File…", (x + pw - 228, y + 12, 120, 34)),
                   ("Change Folder…", (x + pw - 386, y + 12, 150, 34))]
        if self.library["legacy"]:
            buttons.append(("Convert Old Files…", (x + pw - 570, y + 12, 176, 34)))
        layout = {"panel": (x, y, pw, ph), "tiles": tiles, "buttons": buttons, "pages": pages}
        if pages > 1:
            layout["prev"] = (x + 12, y + ph - 42, 100, 32)
            layout["next"] = (x + pw - 112, y + ph - 42, 100, 32)
        return layout

    # ---- Drawing ----

    def _draw_library(self):
        layout = self._library_layout()
        self._library_pump([path for _rect, kind, path in layout["tiles"] if kind == "file"])
        x, y, pw, ph = layout["panel"]
        w, h = self.size
        self._rect(0, 0, w, h, (0, 0, 0, 120))
        self._rect(x, y, pw, ph, (16, 18, 16, 245), border=(90, 90, 90))
        self._text("Schematics", x + 16, y + 10, YELLOW, 18, True)
        from daiku.reports import mask_home
        folder = mask_home(str(self.library["folder"]))  # before cutting
        if len(folder) > 70:
            folder = "…" + folder[-69:]
        self._text(folder, x + 16, y + 36, MUTED, 12)
        for label, rect in layout["buttons"]:
            self._button(label, rect, label.startswith("Convert"))
        mouse = pygame.mouse.get_pos()
        tip = None  # the hovered tile's full name, drawn last so it may cover neighbours
        if not layout["tiles"]:
            self._text("No schematic files (.schematic .schem .nbt .litematic) in this folder",
                       x + pw / 2, y + 140, MUTED, 14, False, "center")
        for rect, kind, path in layout["tiles"]:
            tx, ty, tw, th = rect
            hover = self._inside(rect, mouse)
            self._rect(tx, ty, tw, th, (34, 38, 34) if hover else (24, 27, 24), border=YELLOW if hover else (70, 70, 70))
            thumb_w, thumb_h = self._thumb_size
            thumb = (tx + 8, ty + 8, thumb_w, thumb_h)
            if kind in ("up", "folder"):
                self._draw_folder_icon(thumb, kind == "up")
                name = "Up one folder" if kind == "up" else path.name
                tip = self._tile_name(name, rect, ty + th - 50, hover) or tip
                continue
            item = self._library_item(path)
            self._rect(*thumb, THUMB_BACKGROUND, border=(60, 60, 60))
            dims = item["dims"] or item["progress"].get("dims")
            middle = (thumb[0] + thumb[2] / 2, thumb[1] + thumb[3] / 2 - 8)
            if item["texture"]:
                self._draw_texture(item["texture"], thumb)
            elif item["state"] == "error":
                self._text("Cannot read", *middle, (255, 140, 100), 13, True, "center")
            elif dims is not None:
                self._draw_size_box(dims, thumb, pulse=item["state"] != "box")
                if item["state"] == "working":
                    self._rect(middle[0] - 52, thumb[1] + thumb[3] - 22, 104, 18, (*THUMB_BACKGROUND, 220))
                    self._text("Making preview…", middle[0], thumb[1] + thumb[3] - 21, MUTED, 11, False, "center")
            elif item["state"] in ("working", "queued"):
                dots = "." * (1 + pygame.time.get_ticks() // 300 % 3) if item["state"] == "working" else ""
                self._text(tr("Loading") + dots, *middle, MUTED, 13, False, "center")
            if item["state"] == "error":
                detail = self._clip(item["error"], 30)
            elif dims is not None:
                detail = f"{dims[0]}W × {dims[2]}L × {dims[1]}H" + ("  (large)" if item["coarse"] or
                                                                     item["state"] != "done" else "")
            else:
                detail = ""
            tip = self._tile_name(path.stem, rect, ty + th - 52, hover) or tip
            self._text(f"{path.suffix.lower()}  {detail}", tx + tw / 2, ty + th - 30, MUTED, 11, False, "center")
        if layout["pages"] > 1:
            self._button("◀ Prev", layout["prev"])
            self._button("Next ▶", layout["next"])
            self._text(f"Page {self.library['page'] + 1} / {layout['pages']}", x + pw / 2, y + ph - 42,
                       MUTED, 13, False, "center")
        self._text("Click a schematic to place it · Mouse wheel: next page · Esc: close",
                   x + pw / 2, y + ph - 22, MUTED, 12, False, "center")
        if tip:
            self._draw_name_tip(*tip)

    def _tile_name(self, name, rect, y, hover):
        """Draws a tile's name cut to the tile; returns its full-name label when it was cut and hovered."""
        tx, _ty, tw, _th = rect
        shown = self._fit_text(name, tw - 14, 13, True)
        self._text(shown, tx + tw / 2, y, WHITE, 13, True, "center")
        return (name, tx + tw / 2, y) if hover and shown != name else None

    def _draw_name_tip(self, name, cx, y):
        """The full name on a dark label over the tile's name line, wrapped only if wider than the window."""
        w, _h = self.size
        limit = min(w - 24, 640)
        lines, line = [], ""
        for ch in name:
            if line and self._text_width(line + ch, 13, True) > limit:
                lines.append(line)
                line = ""
            line += ch
        lines.append(line)
        width = max(self._text_width(text, 13, True) for text in lines) + 16
        left = min(max(cx - width / 2, 8), w - 8 - width)
        top = y - 3
        self._rect(left, top, width, 20 * len(lines) + 6, (8, 10, 8, 240), border=YELLOW)
        for i, text in enumerate(lines):
            self._text(text, left + 8, top + 3 + i * 20, WHITE, 13, True)

    def _draw_folder_icon(self, rect, up):
        x, y, w, h = rect
        cx, cy = x + w / 2, y + h / 2
        self._rect(cx - 46, cy - 30, 40, 12, (196, 160, 72))
        self._rect(cx - 46, cy - 20, 92, 58, (222, 186, 96), border=(150, 120, 50))
        if up:
            self._text("↑", cx, cy - 12, (90, 70, 30), 30, True, "center")

    @staticmethod
    def _clip(text, limit):
        return text if len(text) <= limit else text[:limit - 1] + "…"

    # ---- Input ----

    def _library_event(self, event):
        """Handles every event while the library is open."""
        if event.type == pygame.KEYDOWN:
            if event.key == pygame.K_ESCAPE:
                self._close_library()
            elif event.key in (pygame.K_PAGEDOWN, pygame.K_RIGHT):
                self._library_page(1)
            elif event.key in (pygame.K_PAGEUP, pygame.K_LEFT):
                self._library_page(-1)
            elif event.key == pygame.K_BACKSPACE and self.library["folder"].parent != self.library["folder"]:
                self._library_show(self.library["folder"].parent)
        elif event.type == pygame.MOUSEBUTTONDOWN and event.button in (4, 5):
            self._library_page(-1 if event.button == 4 else 1)
        elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            self._library_click(event.pos)
        elif event.type not in (pygame.KEYUP, pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP,
                                pygame.MOUSEMOTION, pygame.TEXTINPUT, pygame.MOUSEWHEEL):
            return False  # quitting, resizing...: the editor's
        return True

    def _library_page(self, step):
        pages = self._library_layout()["pages"]
        page = max(0, min(pages - 1, self.library["page"] + step))
        if page != self.library["page"]:
            self.library["page"] = page
            visible = {path for _rect, kind, path in self._library_layout()["tiles"] if kind == "file"}
            self._library_forget(self.library, keep=visible)

    def _library_click(self, pos):
        layout = self._library_layout()
        for label, rect in layout["buttons"]:
            if self._inside(rect, pos):
                if label == "Close":
                    self._close_library()
                elif label == "Open File…":
                    self._close_library()
                    self._import_schematic()
                elif label == "Change Folder…":
                    self._library_choose_folder()
                else:
                    self._library_convert()
                return
        if "prev" in layout and self._inside(layout["prev"], pos):
            self._library_page(-1)
            return
        if "next" in layout and self._inside(layout["next"], pos):
            self._library_page(1)
            return
        for rect, kind, path in layout["tiles"]:
            if self._inside(rect, pos):
                if kind in ("up", "folder"):
                    self._library_show(path)
                else:
                    self._library_import(path)
                return
        if not self._inside(layout["panel"], pos):
            self._close_library()

    def _library_choose_folder(self):
        root = tk.Tk()
        root.withdraw()
        try:
            folder = filedialog.askdirectory(parent=root, title=tr("Schematic folder"),
                                             initialdir=str(self.library["folder"]))
        finally:
            root.destroy()
        if folder:
            self._library_show(Path(folder))

    def _library_import(self, path):
        """The library keeps no blocks: the chosen file is read now (on its
        own thread, so a thumbnail being made does not hold it up)."""
        self._close_library()
        loader = ThreadPoolExecutor(max_workers=1, thread_name_prefix="import")
        future = loader.submit(load_schematic_file, path, self.minecraft_textures.block_shapes)
        loader.shutdown(wait=False)

        def wait():
            while not future.done():
                time.sleep(0.01)
                yield 0, 1
            return True
        if self._run_with_progress(f"Loading {path.name}...", wait(), cancel=True) is None:
            return
        try:
            schematic, report = future.result()
        except Exception as error:
            self._show_error("Import failed", f"{path.name}\n\n{type(error).__name__}: {error}")
            return
        schematic.name = path.stem
        self._add_copied_schematic(schematic)
        self._start_paste(schematic)
        width, height, length = schematic.size
        notes = f" · {'; '.join(report.notes)}" if report.notes else ""
        self.status = (f"Imported {path.name} ({width}W × {length}L × {height}H) · "
                       f"click to place, Enter to paste{notes}")

    # ---- Batch conversion of old .schematic files ----

    def _library_convert(self):
        folder = self.library["folder"]
        sources = [p for p in sorted(folder.rglob("*.schematic"))
                   if CONVERTED_FOLDER not in p.relative_to(folder).parts[:-1]]
        if not sources:
            self.status = "No .schematic files here"
            return
        target = folder / CONVERTED_FOLDER
        ext = self._ask(f"Convert {len(sources)} old .schematic files?",
                        (f"New files are written to: {self._clip(str(target), 60)}",
                         "Subfolders are included. The original files are not changed.",
                         "Choose the new file type:"),
                        (("Cancel", None), (".nbt", ".nbt"), (".litematic", ".litematic"),
                         (".schem (WorldEdit)", ".schem")), default=".schem", cancel=None)
        if ext is None:
            return
        data_version = int(self.world.data_version) if self.world and not self.world.legacy else 4671
        shapes = self.minecraft_textures.block_shapes
        result = {"done": 0, "failed": []}

        def job():
            for i, source in enumerate(sources):
                yield i, len(sources)
                out = target / source.relative_to(folder).with_suffix(ext)
                schematic = None  # the previous file is let go before the next is read
                try:
                    schematic, _report = load_schematic_file(source, shapes)
                    out.parent.mkdir(parents=True, exist_ok=True)
                    save_schematic_file(schematic, out, data_version)
                    result["done"] += 1
                except Exception as error:
                    result["failed"].append(f"{source.name}: {type(error).__name__}: {error}")
        if self._run_with_progress(f"Converting {len(sources)} files to {ext}...", job(), cancel=True) is None:
            self.status = f"Conversion stopped · {result['done']} files written to {target}"
        else:
            self.status = f"Converted {result['done']} of {len(sources)} files to {ext} in {target}"
        lines = [f"{result['done']} of {len(sources)} files written to:", self._clip(str(target), 70)]
        if result["failed"]:
            lines.append(f"{len(result['failed'])} could not be converted:")
            lines += [self._clip(line, 80) for line in result["failed"][:5]]
        self._ask("Conversion finished", lines, (("OK", True),), default=True, cancel=True)
        self._library_show(folder)
