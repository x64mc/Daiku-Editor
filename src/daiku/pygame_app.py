"""Pygame/OpenGL front end, shaped after MCEdit Unified's main viewport."""

from __future__ import annotations

import math
import os
import random
import re
import time
import sys
import weakref
import ctypes
from importlib.resources import files
from concurrent.futures import ThreadPoolExecutor
from collections import OrderedDict, defaultdict, deque
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox

import pygame
import numpy as np
import OpenGL
# PyOpenGL otherwise calls glGetError after every GL call: with the UI's
# immediate-mode quads and text that doubled the frame time (20 -> 7 ms while
# a world loads). Set PYOPENGL_ERROR_CHECKING=1 to get the checks back.
if "PYOPENGL_ERROR_CHECKING" not in os.environ:
    OpenGL.ERROR_CHECKING = False
from OpenGL.GL import *
from OpenGL.GLU import gluLookAt, gluPerspective, gluProject

from daiku.world.level import JavaWorld
from daiku.world.chunk import BlockState
from daiku.editing import brush as brushes
from daiku.editing import brush_preview, families, regions
from daiku.editing.patterns import AIR_NAMES, Pattern, PatternError, parse_mask, parse_pattern
from daiku.editing.bulk import BulkChanges, box_edit_iter, save_iter
from daiku.formats.schematic_files import FILE_TYPES as SCHEMATIC_FILE_TYPES
from daiku.formats.schematic_files import load_file as load_schematic_file, save_file as save_schematic_file
from daiku.editing.schematic import Schematic, extract_iter, paste_iter, save_structure, transform, turn_steps
from daiku.editing.session import WORLD_HEIGHT, EditSession
from daiku.render.schematic_mesh import schematic_quads
from daiku.render.block_models import state_quads, tint_color
from daiku import block_search
from daiku.world.entities import (EntityChanges, apply_entity_changes, copy_entities_in_box,
                                   delete_entities_in_box, paste_entities)
from daiku.world.players import SINGLE_PLAYER, PlayerChange, PlayerPlace
from daiku.recent import forget_world, last_opened, load_recent_worlds, remember_world
from daiku.reports import mask_home
from daiku.i18n import tr, trf
from daiku.library_ui import LibraryMixin
from daiku.world_tools_ui import WorldToolsMixin
from daiku.line_tool_ui import LinePointsChange, LineToolMixin
from daiku.nbt_editors_ui import ItemIconsMixin
from daiku.extra_tools_ui import ExtraToolsMixin
from daiku.symmetry_ui import SYMMETRY_LABELS, SymmetryMixin
from daiku.brush_ui import BrushPanelMixin
from daiku.render.chunk_mesh import (DETAIL_FULL, DETAIL_OUTSIDE, DETAIL_SURFACE, MISSING_TEXTURE,
                                     TINTED_GRASS_BLOCKS, WATER_BLOCKS, _block_color,
                                     chunk_vertices, load_chunk_geometry, shows_missing_texture)
from daiku.render.mesh_worker import MeshWorkerPool
from daiku.render.far_terrain import SURFACE_LIMIT, FarTerrain, far_plane
from daiku.render.region_lod import LodColors
from daiku import preferences
from daiku.render.minecraft_textures import MinecraftTextures


BLACK = (5, 5, 5)
BAR = (18, 18, 18)
BUTTON = (48, 48, 48)
YELLOW = (244, 239, 0)
WHITE = (237, 237, 237)
MUTED = (155, 155, 155)
LINK = (177, 177, 255)  # MCEdit's Replace / "Replace with:" link
WATER_OPACITY = 0.55  # water is see-through so the floor of seas and rivers stays visible
CHUNK_VIEW_EYE_Y = 1024.0  # above the 1.21 build limit (319); the far plane reaches y = -128
# The tool bar at the bottom (keys 1-8). Copy, Clone and Import live in the
# Select panel / Paste panel and on Ctrl+C / Ctrl+D / Ctrl+I; Spawn is a tab
# of the Player tool, Biome a tab of the Filter tool.
APP_NAME = "Daiku Editor"
TOOLS = (("select", "□", "Select"), ("brush", "●", "Brush"), ("fill", "▰", "Fill"),
         ("line", "╱", "Line"), ("paste", "▤", "Paste"), ("filter", "⚗", "Filter"),
         ("player", "☺", "Player"), ("chunk", "▦", "Chunk"))
TOOL_NAMES = dict((key, label) for key, _glyph, label in TOOLS) | {
    "spawn": "Spawn", "biome": "Biome", "copy": "Copy", "clone": "Clone", "import": "Import"}
# Which bar tile lights up for a tool.
TOOL_TILE = {"spawn": "player", "biome": "filter"}
# Tools that are two tabs of one bar tile: [(tool, tab label)].
TOOL_TABS = {"player": (("player", "Players"), ("spawn", "Spawn")),
             "filter": (("filter", "Filters"), ("biome", "Biome"))}
TOOL_TABS["spawn"], TOOL_TABS["biome"] = TOOL_TABS["player"], TOOL_TABS["filter"]
TOOL_TIPS = {
    "select": "Select a box: click two corners. Then delete, copy, clone, export, analyze, edit chests…",
    "brush": "Paint with a brush: fill, paint, replace, erase, smooth, topsoil, flood fill",
    "fill": "Fill the selection with a block, or replace one block with another",
    "line": "Draw straight lines and smooth curves through points you click",
    "paste": "Place copies: clone the selection (Ctrl+D), paste a copy (Ctrl+V), import a file (Ctrl+I)",
    "filter": "Ready-made changes for the selection: clean up, terrain, trees, mobs, find blocks · Biome tab",
    "biome": "Set the biome of the selection (a tab of the Filter tool)",
    "player": "Move players and the world spawn point",
    "chunk": "Delete, relight or prune whole chunks",
}
PANEL_TOOLS = ("fill", "brush", "paste", "player", "spawn", "filter", "biome", "chunk", "line")
# Movement keys while the paste panel's Nudge button is held (MCEdit's NudgeButton).
PASTE_NUDGE_KEYS = (pygame.K_w, pygame.K_s, pygame.K_a, pygame.K_d, pygame.K_SPACE,
                    pygame.K_LSHIFT, pygame.K_RSHIFT)
BLOCK_CATALOG = tuple(
    line.strip() for line in files("daiku").joinpath("data/blocks_1_21_11.txt")
    .read_text(encoding="utf-8").splitlines() if line.strip()
)
BLOCK_CATALOG_SET = frozenset(BLOCK_CATALOG)


class SelectionChange:
    """A selection made, resized, moved or cleared: like MCEdit, a step of
    Undo / Redo of its own (it changes no blocks)."""
    __slots__ = ("before", "after")

    def __init__(self, before, after):
        self.before, self.after = before, after


class CombinedChange:
    """Several undo records made by one operation (a paste's blocks and its
    entities): one step of Undo / Redo."""
    __slots__ = ("parts",)

    def __init__(self, parts):
        self.parts = list(parts)

    def __len__(self):
        return sum(len(part) for part in self.parts)


def _set_window_icon():
    """The window's (and taskbar's) icon: data/icon.png, made by packaging/make_icon.py.
    Run from source, Windows would group the window under python.exe's icon: an app id
    of its own lets the taskbar show this one (the packaged exe has it built in)."""
    if sys.platform == "win32" and not getattr(sys, "frozen", False):
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("x64mc.DaikuEditor")
        except Exception:
            pass
    try:
        with files("daiku").joinpath("data/icon.png").open("rb") as icon:
            pygame.display.set_icon(pygame.image.load(icon, "icon.png"))
    except Exception:  # no icon is no reason not to start
        pass


class PygameEditor(LibraryMixin, WorldToolsMixin, LineToolMixin, ItemIconsMixin, ExtraToolsMixin, SymmetryMixin,
                   BrushPanelMixin):
    def __init__(self):
        # Only what the editor uses: pygame.init() also starts game controllers
        # (0.3 s) and sound, and keeps both running.
        pygame.display.init()
        pygame.font.init()
        # The first Clock starts SDL's timer; pygame.time.get_ticks() is 0 until then.
        self.clock = pygame.time.Clock()
        pygame.display.gl_set_attribute(pygame.GL_DEPTH_SIZE, 24)
        pygame.display.gl_set_attribute(pygame.GL_DOUBLEBUFFER, 1)
        pygame.display.set_caption(APP_NAME)
        _set_window_icon()
        self.size = (1440, 900)
        self.flags = pygame.OPENGL | pygame.DOUBLEBUF | pygame.RESIZABLE
        self.vsync = 1 if preferences.load_options().get("vsync", True) else 0
        pygame.display.set_mode(self.size, self.flags, vsync=self.vsync)
        self.last_activity = time.perf_counter()
        self.textures: dict[tuple[str, tuple[int, int, int], int, bool], tuple[int, int, int]] = {}
        self.screen = "home"
        self.world_path: Path | None = None
        self.world: JavaWorld | None = None
        self.last_world: Path | None = None
        self.dimension = "Overworld"
        # Entities as game models (Show… menu); with Entities off, Entity
        # Outlines alone draws see-through boxes; both off hides them all.
        self.show_entities = True
        self.show_entity_outlines = True  # thin boxes of each entity's real size (Show menu)
        self.entity_records = None
        self.entity_plain = set()
        self.ui_hidden = False  # F3: only the 3D view (for screenshots)
        self.screenshot_requested = False  # F2: saved at the end of the next frame
        self.toast = None  # (text, until ticks): a short note drawn over everything
        self.show_menu_open = False
        self.entity_index = None
        self.entity_list = 0
        self.entity_list_key = None
        self.entity_count = 0
        # MCEdit 1.5.6.0: default 8, even values 2..32. Full detail out to the
        # view distance, low detail out to 2x (4x in the overhead view).
        self.view_distance = 8
        self.active_tool = "select"
        self.chunk_view = False
        self.camera_locked = False
        self.right_button_held = False
        self.suppress_movement_until_s_up = False
        self.camera_pos = [8.0, 12.0, 25.0]
        self.yaw = -18.0
        self.pitch = -22.0
        self.top_view = False  # MCEdit's Chunk View (Tab)
        self.chunk_view_scale = 1.0  # pixels per block, 1/16..4 like MCEdit
        self.chunk_view_panning = False
        self.player_position = None
        # MCEdit's Player / Spawn tools.
        self.player_list = []  # [(name, PlayerPlace)]
        self.player_selected = None
        self.player_moving = False  # "Move" pressed: the next world click sets the player down
        self.spawn_place = None
        self.recent_worlds = load_recent_worlds()
        self.tool_distance = 15
        # MCEdit's Fill tool: "Fill with:" / "Find:" block, "Replace with:"
        # block (Air by default), Keep Data Intact, and the replace chance.
        self.fill_block = BlockState("minecraft:stone")
        self.fill_wildcard = False  # "Any Subtype": Find matches every state
        self.replace_block = BlockState("minecraft:air")
        self.fill_replacing = False
        self.fill_keep_data = False
        # What Find finds: "exact" (the Find block), "family" (all its colours
        # or woods) or "list" (find_list_text, a mask: white_wool,*_carpet).
        self.fill_match = "exact"
        self.find_list_text = ""
        self.fill_keep_variant = False  # red_wool -> red_terracotta: the colour stays
        self.replace_percent = 100.0
        self.percent_text = "100"
        # More Replace-with blocks, each with its own share of the found
        # blocks: [[BlockState, percent]] (the first block uses replace_percent).
        self.replace_more = []
        self.percent_dragging = False
        self.recent_blocks = defaultdict(list)  # slot -> blocks used before, newest first
        # The paste tool's "Replace in this copy" blocks.
        self.paste_replace = {"paste_find": BlockState("minecraft:cobblestone_wall"),
                              "paste_with": BlockState("minecraft:stone_brick_wall")}
        self.last_click_pos = (0, 0)
        self.fill_marker_list = 0
        self.fill_marker_key = None
        self.block_field_focus = None  # "pattern_text", "mask_text" or "percent_text" while typing
        # WorldEdit-style pattern ("50%stone,50%andesite") and mask ("grass_block,dirt")
        # for the brush.
        self.pattern_text = "minecraft:stone"
        self.mask_text = ""
        self.rng = random.Random()
        self.brush_mode = "fill"
        self.brush_shape = "sphere"
        self.brush_size = 4  # the largest of brush_radii (smooth uses it)
        self.brush_radii = [4, 4, 4]  # x, y, z
        self.brush_hollow = 0  # shell thickness; 0 = solid
        self.brush_cut = "none"  # brushes.CUTS: keep half of the shape
        self.brush_yaw = 0
        self.brush_pitch = 0
        self.brush_stamp_source = None  # Schematic the stamp brush comes from
        self.brush_stamp_turn = 0  # quarter turns
        self.brush_stamp_random = False  # a random turn for every dab
        self.brush_stamp_own = True  # fill places the stamp's blocks (else the pattern)
        self.brush_stamp_cache = {}
        self.brush_scatter_kind = "trees"  # brushes.SCATTER_KINDS
        self.brush_scatter_tree = "mixed"
        self.brush_strength = 2  # smooth iterations
        self.brush_hover = None  # block the brush is centred on
        self.brush_stroke = None  # EditSession while the left button is held
        self.brush_last_center = None
        self.brush_stroke_y = None  # a stroke stays at the height it started
        # MCEdit's BlockPicker: one block, chosen for a slot ("fill", "replace", "brush").
        self.block_picker_open = False
        self.block_picker_target = "fill"
        self.block_picker_query = ""
        self.block_picker_composing = ""
        self.block_picker_legacy = {}
        self.block_picker_legacy_state = "idle"
        self.block_picker_results = list(BLOCK_CATALOG)
        self.block_picker_scroll = 0
        self.block_picker_selected: str | None = None
        self.block_picker_any = False
        self.block_picker_allow_any = False
        self.block_picker_last_click = (0, None)  # (ticks, block) for double-click
        self.block_picker_multi = False  # ticking several blocks (Find list, more Replace-with blocks)
        self.block_picker_checked = []  # the ticked block ids, in the order ticked
        self.selection_creating = False
        self.selection_preview = None
        self.selection_anchor = None
        self.selection_end = None
        self.selection_resize = None
        self.selection_hover_face = None
        self.selection_face_candidates = ()
        self.selection_face_lock_pos = None
        self.scene_projection = None
        self.scene_modelview = None
        self.scene_viewport = None
        self.aim_cache_key = None
        self.aim_air_block = None
        # Air aim (Q): tools aim at the point tool_distance along the cursor
        # ray, in the air, instead of the block behind it.
        self.air_aim = False
        self.air_dragging = False  # the distance slider
        # The Brush panel's 3D view of the brush as blocks: turned by dragging.
        self.brush_view_angles = [35.0, 28.0]  # yaw, pitch (degrees)
        self.brush_view_drag = None  # last mouse position while turning it
        self.brush_view_zoom = 1.2  # the wheel over the view
        self.brush_view = None  # (key, Schematic)
        self.edit_revision = 0
        self.schematic_dir = None  # last folder used by Import / Export
        self.selection_world: tuple[tuple[int, int, int], tuple[int, int, int]] | None = None
        self.selection_committed = None  # the selection as last recorded for Undo
        self.selection_size = "No selection"
        # A question asked inside the editor window (MCEdit's ask()): see _ask.
        self.modal = None
        self._edit_chunks = {}
        self.undo_stack = []
        self.redo_stack = []
        # MCEdit's copy stack (newest first, shown on the right; kept across
        # worlds) and the Paste tool's object being placed.
        self.copy_stack: list[Schematic] = []
        self.max_copies = 32  # MCEdit's default "Copy stack size"
        self.copy_panel_page = 0
        self.paste_source: Schematic | None = None
        self.paste_schematic: Schematic | None = None  # transformed working copy
        self.paste_dest = None  # low corner once placed
        self.paste_hover = None  # low corner following the cursor
        # MCEdit's clone tool: drag a face of the placed object to move it in
        # that face's plane; hold Nudge and use the movement keys.
        self.paste_drag = None
        self.paste_hover_face = None  # (axis, side) of the placed object under the cursor
        self.paste_nudge_held = False
        self.paste_last_click = -10_000
        self.paste_copy_air = True
        self.paste_copy_water = True
        self.paste_turns = []  # rotate/roll/flip/mirror_x/mirror_z done to the copy being placed
        self.paste_turn_source = None  # that copy before the turns (they are made from it at once)
        self.paste_turns_memory = {}  # id(copy in the list) -> turns it was last pasted with
        # mesh_key -> {"users": ids of schematics drawn with it, "future", "buffers"}
        self.schematic_lists = {}
        self.preview_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="copy-preview")
        self.progress = None  # (text, fraction) while copying/pasting
        self.status = "Open a world to begin"
        self.save_overlay_until = 0
        self.save_overlay_title = ""
        self.save_overlay_detail = ""
        self.running = True
        self.preview_list = 0
        self.grid_list = 0
        self.chunk_list = 0
        self.generated_marker_list = 0  # MCEdit's loadable chunk markers
        self.generated_marker_key = None
        self._init_world_tools()
        self._init_line_tool()
        self._init_extra_tools()
        self._init_symmetry()
        self._init_brush_ui()
        self.view_distance = self.options["view_distance"]
        self.detail_distance = min(self.options["detail_distance"], self._detail_limit())
        # A trial, off unless DAIKU_OUTSIDE_FACES=<chunks> is set: chunks farther
        # than that (still within Full detail) get only the faces that can be
        # seen from outside the ground, a much smaller mesh. None: not used.
        try:
            self.outside_from = max(0, int(os.environ["DAIKU_OUTSIDE_FACES"]))
        except (KeyError, ValueError):
            self.outside_from = None
        pygame.display.set_caption(self._app_caption())
        self.hide_back_faces = self.options["hide_back_faces"]  # Show menu; saved
        self.mod_block_outline = self.options["mod_block_outline"]  # Show menu; saved
        self.show_fps = False  # Show menu: frames per second at the bottom right
        self.fps_shown = (0.0, 0)  # (value, when it was last measured, ticks)
        self.view_menu_open = False
        self.view_slider_drag = None  # "view_distance" or "detail_distance" while dragging
        self.selection_press_pos = None  # where the press that started a selection was
        # The selection's shape inside its box (regions.SHAPES); a polygon's
        # corners are clicked one by one, its height set in the panel.
        self.selection_shape = "box"
        self.selection_polygon = []
        self.selection_polygon_height = 1
        self.fill_part = "all"  # regions.PARTS: Fill / Replace the walls, faces or edges only
        self.generated_marker_version = 0  # bumped when chunks may have been added/removed
        self.generated_chunk_count = 0
        self.floor_texture = 0
        # Chunks of regions with unsaved edits are meshed here, from the
        # editor's in-memory data; all others go to mesh_pool's processes.
        self.mesh_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="chunk-mesh")
        self.mesh_pool: MeshWorkerPool | None = None
        self.mesh_jobs = {}
        self.mesh_revisions = {}
        self.mesh_job_revisions = {}
        self.mesh_detail_cache = {}
        self.mesh_job_detail = {}
        self.mesh_cache: OrderedDict[tuple[int, int], tuple[int, int]] = OrderedDict()
        self.mesh_sizes: dict[tuple[int, int], int] = {}
        self.mesh_bytes = 0
        self.mesh_memory_limit = 384 * 1024 * 1024
        self.mesh_candidate_cache_key = None
        self.mesh_candidate_iterator = None
        self.mesh_priority_queue = deque()
        self.mesh_priority_keys = set()
        self.empty_meshes: set[tuple[int, int]] = set()
        self.mesh_limit = 16384
        self.visible_chunk_count = 0
        self.mesh_scan_position = None  # camera position of the last chunk scan
        self.mesh_scan_view = None
        self.mesh_scan_time = 0
        self.master_lists = None  # all loaded chunks' display lists, for one glCallLists
        self.master_water_lists = np.zeros(0, dtype=np.uint32)  # their translucent halves
        self.master_glass_lists = np.zeros(0, dtype=np.uint32)  # their glass and ice
        self.master_model_lists = np.zeros(0, dtype=np.uint32)  # their stairs, plants...
        self.master_rim_lists = np.zeros(0, dtype=np.uint32)  # the rims of mod blocks
        self.master_version = 0  # bumped whenever master_lists is rebuilt
        # Past 12 chunks of view distance: one coarse mesh per region beyond
        # the surface tiles (see far_terrain).
        self.far_terrain = FarTerrain()
        self.lod_colors = None
        self.last_mesh_request = 0.0
        self._setup_gl()
        self.minecraft_textures = MinecraftTextures(BLOCK_CATALOG, self._resource_pack_paths())
        self._use_default_states()
        self._apply_language()  # again, now that the game's jar is known (names of blocks, mobs...)
        self._create_gl_resources()

    def _create_gl_resources(self):
        self.preview_list = glGenLists(1)
        glNewList(self.preview_list, GL_COMPILE)
        self._build_preview_terrain()
        glEndList()
        self._compile_grid_lists()

    def _setup_gl(self):
        glEnable(GL_DEPTH_TEST)
        glDisable(GL_CULL_FACE)
        glClearColor(0.49, 0.64, 0.94, 1.0)

    def _cull_back_faces(self, on):
        """Back-face culling for the terrain's cube faces (Show > Hide back faces).
        The mesher winds cube faces clockwise as seen from outside."""
        if on and self.hide_back_faces:
            glEnable(GL_CULL_FACE)
            glFrontFace(GL_CW)
            glCullFace(GL_BACK)
        else:
            glDisable(GL_CULL_FACE)
            glFrontFace(GL_CCW)

    IDLE_FPS = 15  # Options > Slow down while idle
    IDLE_AFTER = 1.5  # seconds without input or loading

    def run(self):
        if self.mesh_pool is None:
            # While the menu is shown: the workers are there when a world is
            # opened, and its first chunks do not wait for them to start.
            self._start_mesh_pool()
        self._open_entity_jar()
        if not self._accept_notice():
            self.running = False
        while self.running:
            dt = min(self.clock.tick(self._frame_rate_cap()) / 1000.0, 0.05)
            events = pygame.event.get()
            if events:
                self.last_activity = time.perf_counter()
            for event in events:
                self._event(event)
            self._move_camera(dt)
            self._draw()
        self._shutdown()

    NOTICE_LINES = (
        "Daiku Editor is an alpha version, provided free of charge and as is, with no warranty.",
        "Always back up your worlds before editing.",
        "The author is not liable for damage from its use, such as a broken or lost world,",
        "except in case of intent or gross negligence.",
        "The full terms are in the LICENSE file (MIT License).",
        "By choosing \"Agree and start\", you agree to the above.",
    )

    def _accept_notice(self) -> bool:
        """The first start: alpha, no warranty, back up first. True once agreed
        (kept in the settings folder, not asked again); False: quit."""
        if preferences.notice_accepted():
            return True
        if not self._ask("Before you start", self.NOTICE_LINES,
                         (("Quit", False), ("Agree and start", True)), default=True, cancel=False):
            return False
        preferences.accept_notice()
        return True

    def _frame_rate_cap(self) -> int:
        """Frames per second for clock.tick (0: no cap): the Options limit, or
        IDLE_FPS once nothing has moved or loaded for a moment."""
        limit = int(self.options.get("fps_limit", 60))
        if self.options.get("idle_slowdown", True) and self._is_idle():
            return min(limit, self.IDLE_FPS) if limit else self.IDLE_FPS
        return limit

    def _is_idle(self) -> bool:
        if self.mesh_jobs or self.mesh_priority_queue or self.far_terrain.jobs:
            self.last_activity = time.perf_counter()
            return False
        if getattr(self, "line_job", None) is not None:
            return False
        if any(pygame.mouse.get_pressed()) or any(pygame.key.get_pressed()):
            self.last_activity = time.perf_counter()
            return False
        return time.perf_counter() - self.last_activity > self.IDLE_AFTER

    def _apply_vsync(self):
        """Options > Vertical sync, at once where the driver allows it (WGL);
        otherwise from the next start."""
        on = bool(self.options.get("vsync", True))
        try:
            from OpenGL.WGL.EXT.swap_control import wglSwapIntervalEXT
            wglSwapIntervalEXT(1 if on else 0)
        except Exception:
            self.status = "Vertical sync changes from the next start"

    # ---- Keys that work everywhere: screenshot (F2), hide the UI (F3) ----

    def _global_key(self, event) -> bool:
        """F2 and F3 work on every screen and in the editor's own dialogs, so
        an error message can be photographed as it is shown."""
        if event.key == pygame.K_F2:
            # Draw and save now: a dialog closed by the next key is still in the picture.
            self.screenshot_requested = True
            self._draw()
            return True
        if event.key == pygame.K_F3 and self.screen == "editor":
            self._set_ui_hidden(not self.ui_hidden)
            return True
        if (event.key == pygame.K_ESCAPE and self.ui_hidden and self.screen == "editor"
                and self.library is None and not self.block_picker_open and not self.modal
                and getattr(self, "dialog", None) is None):
            self._set_ui_hidden(False)
            return True
        return False

    def _set_ui_hidden(self, hidden: bool):
        self.ui_hidden = hidden
        self.show_menu_open = False
        if hidden:
            self._show_toast("UI hidden · F3 or Esc shows it again · F2 screenshot")
        else:
            self.toast = None
            self.status = "UI shown"

    def _show_toast(self, text: str, seconds: float = 2.5):
        self.toast = (text, pygame.time.get_ticks() + int(seconds * 1000))

    def _draw_toast(self):
        if not self.toast:
            return
        text, until = self.toast
        if pygame.time.get_ticks() >= until:
            self.toast = None
            return
        w, h = self.size
        width = self._text_width(text, 13, True) + 28
        self._rect((w - width) / 2, h - 82, width, 32, (0, 0, 0, 190), border=(90, 90, 90))
        self._text(text, w / 2, h - 74, WHITE, 13, True, "center")

    def _save_screenshot(self):
        """The frame just drawn (before it is shown) as a PNG file."""
        from daiku import reports
        try:
            w, h = self.size
            glPixelStorei(GL_PACK_ALIGNMENT, 1)
            data = glReadPixels(0, 0, w, h, GL_RGB, GL_UNSIGNED_BYTE)
            pixels = np.frombuffer(data, np.uint8).reshape(h, w, 3)[::-1]
            surface = pygame.surfarray.make_surface(pixels.swapaxes(0, 1).copy())
            path = reports.screenshot_path(self.options.get("screenshot_folder", ""))
            pygame.image.save(surface, str(path))
        except (OSError, pygame.error, ValueError) as problem:
            self.status = f"Screenshot failed: {problem}"
            self._show_toast("Screenshot failed")
            return None
        self.last_screenshot = path
        # Only the file name: the next screenshot shows this line, and the
        # folder path holds the user's name. Main menu > Screenshots… opens it.
        self.status = f"Screenshot saved: {path.name}  (Main menu > Screenshots… opens the folder)"
        self._show_toast(f"Screenshot saved: {path.name}")
        return path

    def _event(self, event):
        if event.type == pygame.KEYDOWN and self._global_key(event):
            return
        if self._scrollbar_event(event):  # a scroll bar being dragged gets the mouse
            return
        if (self.ui_hidden and self.screen == "editor" and event.type == pygame.MOUSEBUTTONDOWN
                and event.button in (1, 2) and self.library is None and not self.block_picker_open):
            # Nothing to click while the UI is hidden: say how to bring it back.
            self._show_toast("UI hidden · F3 or Esc shows it again")
            return
        if self.library is not None and self._library_event(event):
            return
        if self.block_picker_open:
            # The search field always has the keyboard, as in MCEdit's picker.
            if event.type == pygame.TEXTEDITING:
                # IME text being composed: shown underlined, and searched already
                # (かこうがん finds 花崗岩 before it is converted).
                if event.text != self.block_picker_composing:
                    self.block_picker_composing = event.text
                    self._refresh_block_picker_results()
                return
            if event.type == pygame.KEYDOWN and self.block_picker_composing:
                return  # Enter, Esc and Backspace belong to the IME while composing
            if event.type == pygame.KEYDOWN:
                visible = self._block_picker_visible_rows()
                if event.key == pygame.K_ESCAPE:
                    self._close_block_picker(commit=False)
                elif event.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
                    self._close_block_picker(commit=True)
                elif event.key == pygame.K_BACKSPACE:
                    self.block_picker_query = self.block_picker_query[:-1]
                    self._refresh_block_picker_results()
                elif event.key == pygame.K_UP:
                    self._move_block_picker_selection(-1)
                elif event.key == pygame.K_DOWN:
                    self._move_block_picker_selection(1)
                elif event.key == pygame.K_PAGEUP:
                    self._move_block_picker_selection(-visible)
                elif event.key == pygame.K_PAGEDOWN:
                    self._move_block_picker_selection(visible)
                return
            if event.type == pygame.TEXTINPUT:
                self.block_picker_composing = ""
                candidate = self.block_picker_query + event.text.lower()
                # Any printable text: names may be searched in the UI language (IME input too).
                if len(candidate) <= 96 and candidate.isprintable():
                    self.block_picker_query = candidate.lstrip()
                self._refresh_block_picker_results()
                return
            if event.type == pygame.MOUSEBUTTONDOWN:
                if event.button == 4:
                    self.block_picker_scroll = max(0, self.block_picker_scroll - 3)
                elif event.button == 5:
                    max_scroll = max(0, len(self.block_picker_results) - self._block_picker_visible_rows())
                    self.block_picker_scroll = min(max_scroll, self.block_picker_scroll + 3)
                elif event.button == 1:
                    self._click_block_picker(event.pos)
                return
            if event.type not in (pygame.QUIT, pygame.VIDEORESIZE):
                return
        if event.type == pygame.QUIT:
            if self._close_world():
                self.running = False
        elif event.type == pygame.VIDEORESIZE:
            self.size = (max(800, event.w), max(600, event.h))
            pygame.display.set_mode(self.size, self.flags, vsync=1 if self.options.get("vsync", True) else 0)
            for texture, _w, _h in self.textures.values():
                glDeleteTextures([texture])
            self.textures.clear()
            self.preview_list = 0
            self.grid_list = 0
            self.chunk_list = 0
            self.generated_marker_list = 0
            self.generated_marker_key = None
            self.floor_texture = 0
            self.fill_marker_list = 0
            self.fill_marker_key = None
            self.schematic_lists.clear()
            self._setup_gl()
            self._create_gl_resources()
        elif event.type == pygame.KEYDOWN:
            if event.key in (pygame.K_RETURN, pygame.K_KP_ENTER, pygame.K_TAB) and self.block_field_focus:
                self._unfocus_field()
            elif event.key == pygame.K_BACKSPACE and self.block_field_focus:
                field = self.block_field_focus
                current = getattr(self, field)
                setattr(self, field, current[:-1])
            elif (self.block_field_focus and event.key != pygame.K_ESCAPE
                  and not event.mod & pygame.KMOD_CTRL):
                pass  # typed characters arrive as TEXTINPUT; no shortcuts while typing
            elif self.brush_adv_open and event.key in (pygame.K_ESCAPE, pygame.K_RETURN, pygame.K_KP_ENTER):
                self._close_brush_adv()
            elif self.line_adv_open and event.key in (pygame.K_ESCAPE, pygame.K_RETURN, pygame.K_KP_ENTER):
                self._close_line_adv()
            elif self.paste_nudge_held and event.key in PASTE_NUDGE_KEYS:
                self._paste_nudge_key(event.key)
            elif getattr(self, "pick_armed", None) and event.key == pygame.K_ESCAPE:
                self.pick_armed = None
                self.status = "Cancelled"
            elif self.player_moving and event.key == pygame.K_ESCAPE:
                self.player_moving = False
                self.status = "Move cancelled"
            elif (self.screen == "editor" and self.active_tool == "paste" and self.paste_schematic
                  and not self.camera_locked and not event.mod & pygame.KMOD_CTRL
                  and (event.key in (pygame.K_e, pygame.K_r, pygame.K_t, pygame.K_f, pygame.K_g, pygame.K_RETURN,
                                     pygame.K_LEFTBRACKET, pygame.K_RIGHTBRACKET,
                                     pygame.K_KP_ENTER, pygame.K_ESCAPE)
                       or (event.mod & pygame.KMOD_ALT and event.key in (pygame.K_1, pygame.K_2)))):
                self._paste_key(event.key)
            elif (self.screen == "editor" and self.active_tool == "line" and self.world
                  and not self.camera_locked and not event.mod & (pygame.KMOD_CTRL | pygame.KMOD_ALT)
                  and self._line_key(event.key)):
                pass
            elif event.key == pygame.K_ESCAPE:
                if self.camera_locked:
                    self._set_camera_lock(False)
                elif self.block_field_focus:
                    self._unfocus_field()
                elif self.screen == "editor":
                    self.screen = "home"
            elif event.key == pygame.K_o and event.mod & pygame.KMOD_CTRL:
                self._open_world()
            elif event.key == pygame.K_s and event.mod & pygame.KMOD_CTRL:
                self.suppress_movement_until_s_up = True
                self._save_world()
            elif event.key == pygame.K_c and event.mod & pygame.KMOD_CTRL:
                self._copy_selection()
            elif event.key == pygame.K_v and event.mod & pygame.KMOD_CTRL:
                self._start_paste()
            elif event.key == pygame.K_i and event.mod & pygame.KMOD_CTRL and self.screen == "editor":
                self._open_library()
            elif event.key == pygame.K_e and event.mod & pygame.KMOD_CTRL and self.screen == "editor":
                self._export_selection()
            elif event.key == pygame.K_x and event.mod & pygame.KMOD_CTRL:
                self._cut_selection()
            elif event.key == pygame.K_d and event.mod & pygame.KMOD_CTRL and self.screen == "editor":
                self._clone_selection()
            elif event.key == pygame.K_F1:
                self._open_help()
            elif (event.key == pygame.K_DELETE and self.screen == "editor" and self.world
                  and self.selection_world and not self.camera_locked):
                self._fill_selection(BlockState("minecraft:air"))  # MCEdit: Delete removes the selected blocks
            elif event.key == pygame.K_z and event.mod & pygame.KMOD_CTRL:
                if event.mod & pygame.KMOD_SHIFT:
                    self._history_step(self.redo_stack, self.undo_stack, undo=False)
                else:
                    self._history_step(self.undo_stack, self.redo_stack, undo=True)
            elif event.key == pygame.K_y and event.mod & pygame.KMOD_CTRL:
                self._history_step(self.redo_stack, self.undo_stack, undo=False)
            elif event.key == pygame.K_f and event.mod & pygame.KMOD_CTRL and self.screen == "editor":
                self._swap_view_distance(-1 if event.mod & pygame.KMOD_SHIFT else 1)
            elif event.key == pygame.K_w and event.mod & pygame.KMOD_CTRL and self.screen == "editor":
                self._close_to_menu()
            elif (self.screen == "editor" and self.active_tool == "fill" and self.world
                  and event.key in (pygame.K_r, pygame.K_x, pygame.K_RETURN, pygame.K_KP_ENTER)
                  and not event.mod & (pygame.KMOD_CTRL | pygame.KMOD_ALT)):
                # MCEdit's Fill shortcuts: R replace on/off, X swap, Enter confirm.
                if event.key == pygame.K_r:
                    self._toggle_replacing()
                elif event.key == pygame.K_x:
                    self._swap_fill_blocks()
                else:
                    self._confirm_fill()
            elif event.key == pygame.K_TAB and self.screen == "editor":
                self._toggle_chunk_view()
            elif (event.key == pygame.K_q and self.screen == "editor" and self.world
                  and not event.mod & (pygame.KMOD_CTRL | pygame.KMOD_ALT)):
                self._toggle_air_aim()
            elif (event.key == pygame.K_e and self.screen == "editor" and self.world
                  and not event.mod & (pygame.KMOD_CTRL | pygame.KMOD_ALT)):
                self._edit_block_under_cursor()  # the chest / sign under the cursor
            elif self.screen == "editor" and pygame.K_1 <= event.key < pygame.K_1 + len(TOOLS):
                self._set_tool(TOOLS[event.key - pygame.K_1][0])
            elif event.key == pygame.K_c:
                self.status = "Slow movement"
        elif event.type == pygame.KEYUP and event.key == pygame.K_s:
            self.suppress_movement_until_s_up = False
        elif event.type == pygame.TEXTINPUT and self.block_field_focus:
            field = self.block_field_focus
            current = getattr(self, field)
            candidate = current + event.text.lower()
            if field.startswith("create_"):  # Create filters: free text (case and any language kept)
                candidate = current + event.text
                if len(candidate) <= 200 and candidate.isprintable():
                    setattr(self, field, candidate)
            elif field == "percent_text":
                if len(candidate) <= 5 and re.fullmatch(r"\d{0,3}(\.\d?)?", candidate):
                    self.percent_text = candidate
            elif field == "biome_query":  # biome names may be searched in the UI language
                if len(candidate) <= 64 and candidate.isprintable():
                    setattr(self, field, candidate)
            # Block IDs plus pattern/mask syntax: 50%stone,oak_log[axis=x] !air #existing
            elif len(candidate) <= 256 and re.fullmatch(r"[a-z0-9_:./%,!#*\[\]= -]*", candidate):
                setattr(self, field, candidate)
        elif event.type == pygame.MOUSEBUTTONDOWN:
            if (event.button in (4, 5) and self.screen == "editor" and self.active_tool == "biome"
                    and self._inside(self._biome_list_rect(), event.pos)):
                self.biome_scroll = max(0, self.biome_scroll + (-3 if event.button == 4 else 3))
            elif (event.button == 1 and getattr(self, "pick_armed", None) and self.screen == "editor"
                  and self.world and self._is_scene_point(event.pos) and not self.block_picker_open
                  and not self.right_button_held):
                self._armed_click(event.pos)
            elif event.button in (4, 5) and self.top_view and self.screen == "editor" \
                    and not self.block_picker_open:
                self._zoom_chunk_view(1 if event.button == 4 else -1, event.pos)
            elif event.button == 4:
                self._wheel(1)
            elif event.button == 5:
                self._wheel(-1)
            elif (self.screen == "editor" and self.world and self._is_scene_point(event.pos)
                  and (event.button == 2 or (event.button == 1 and pygame.key.get_mods() & pygame.KMOD_ALT))
                  and self.active_tool != "paste" and not self.block_picker_open):
                # MCEdit's Pick Block (Alt+click), also on the middle button as in the game.
                self._pick_block_under(event.pos, replace=bool(pygame.key.get_mods() & pygame.KMOD_SHIFT))
            elif (event.button == 1 and self.right_button_held and self.screen == "editor" and self.world
                  and not self.top_view and not self.block_picker_open
                  and self.active_tool in self.RETICLE_TOOLS):
                # Right mouse held (looking round): the click is for the air
                # block at the reticle, in this tool, wherever the cursor was.
                self._unfocus_field()
                self._reticle_click()
            elif (event.button == 1 and self.screen == "editor" and self.world
                  and self.active_tool == "line" and not self.block_picker_open
                  and not self.right_button_held and self._is_scene_point(event.pos)):
                self._unfocus_field()
                self._line_mouse_down(event.pos)
            elif (event.button == 1 and self.screen == "editor" and self.world
                  and self.active_tool == "brush" and not self.block_picker_open
                  and self._is_scene_point(event.pos)):
                self._unfocus_field()
                self._brush_begin(event.pos)
            elif (event.button == 1 and self.screen == "editor" and self.world
                  and self.active_tool == "paste" and self.paste_schematic
                  and not self.right_button_held and self._is_scene_point(event.pos)):
                self._paste_mouse_down(event.pos)
            elif (event.button == 1 and self.screen == "editor" and self.world and self.camera_locked
                  and self.active_tool == "paste" and self.paste_schematic and self.paste_align is None):
                self._paste_place_aim()  # MCEdit: right mouse to look, left click sets it at the reticle
            elif (event.button == 1 and self.screen == "editor" and self.world
                  and self.active_tool in ("player", "spawn") and not self.right_button_held
                  and self._is_scene_point(event.pos)):
                self._player_scene_click(event.pos)
            elif event.button == 3 and self.screen == "editor" and self.top_view:
                # ChunkViewport: right-drag drags the map; no mouse-look.
                self.chunk_view_panning = True
            elif event.button == 3 and self.screen == "editor":
                self.right_button_held = True
                if self.selection_creating:
                    endpoint = self._current_aimed_block()
                    if endpoint is not None:
                        self._update_selection_preview(endpoint)
                self._set_camera_lock(True)
            elif event.button == 1:
                is_scene_click = self._is_scene_point(event.pos)
                if (self.screen == "editor" and self.world
                        and self.active_tool not in ("select", "paste", "chunk")):
                    target = self._pick_block(event.pos) if is_scene_click else None
                    # (with the right mouse held the click is for the reticle: a
                    # tool that works on the selection starts one there, in the air)
                    if target is not None or (self.right_button_held and not self.top_view
                                              and event.pos[1] < self.size[1] - 80):
                        self._set_tool("select")
                if (self.right_button_held and self.world and self.active_tool in ("select", "chunk")
                        and event.pos[1] < self.size[1] - 80):
                    if self.selection_creating:
                        endpoint = self._current_aimed_block()
                        if endpoint is not None:
                            self._finish_world_selection(endpoint)
                    else:
                        self._begin_aim_selection()
                else:
                    self._click(event.pos)
        elif event.type == pygame.MOUSEBUTTONUP and event.button == 1:
            self.percent_dragging = False
            self.air_dragging = False
            self.brush_view_drag = None
            if self.slider_drag is not None and self._shade_key():
                preferences.save_options(self.options)  # the shading slider was let go
            self.slider_drag = None
            if self.view_slider_drag is not None:
                self._set_view_setting(self.view_slider_drag, getattr(self, self.view_slider_drag), save=True)
                self.view_slider_drag = None
            press, self.selection_press_pos = self.selection_press_pos, None
            if (press is not None and self.selection_creating and not self.right_button_held
                    and abs(event.pos[0] - press[0]) + abs(event.pos[1] - press[1]) > 6):
                # MCEdit's drag-select: press on one corner, release on the other.
                endpoint = self._pick_select_point(event.pos)
                if endpoint is not None:
                    self._finish_world_selection(endpoint)
            self.paste_nudge_held = False
            self._line_mouse_up(event.pos)
            if self.paste_drag is not None:
                self._paste_drag_end()
            if self.selection_resize is not None:
                self.selection_resize = None
                self._commit_selection()
            if self.brush_stroke is not None:
                self._brush_end()
        elif event.type == pygame.MOUSEBUTTONUP and event.button == 3:
            self.chunk_view_panning = False
            self.right_button_held = False
            self._set_camera_lock(False)
        elif event.type == pygame.WINDOWFOCUSLOST:
            self.paste_nudge_held = False
            self._line_mouse_up()
            if self.paste_drag is not None:
                self._paste_drag_end()
            self.chunk_view_panning = False
            self.right_button_held = False
            self._set_camera_lock(False)
            if self.brush_stroke is not None:
                self._brush_end()
        elif event.type == pygame.MOUSEMOTION:
            if self.percent_dragging:
                self._set_percent_from_slider(event.pos[0])
                return
            if self.air_dragging:
                self._set_air_distance(self._air_slider_value(event.pos[0]))
                return
            if self.slider_drag is not None:
                self._drag_slider(event.pos[0])
                return
            if self.brush_view_drag is not None:
                self._turn_brush_view(event.pos)
                return
            if self.view_slider_drag is not None:
                key = self.view_slider_drag
                self._set_view_setting(key, self._view_slider_value(key, event.pos[0]))
                return
            if self.active_tool == "brush" and self.world and not self.camera_locked:
                self._brush_hover(event.pos)
            if (self.line_drag is not None or self.line_pending is not None) and not self.camera_locked:
                self._line_mouse_move(event.pos)
                return
            if self.active_tool == "line" and not self.camera_locked:
                self.line_hover = self._line_hover_at(event.pos) if self._is_scene_point(event.pos) else None
            if self.paste_drag is not None:
                self._paste_drag_update(event.pos)
            elif self.active_tool == "paste" and self.paste_schematic and not self.camera_locked:
                if self.paste_align is not None:
                    hit = self._pick_block(event.pos) if self._is_scene_point(event.pos) else None
                    self.paste_align_hover = tuple(hit) if hit else None
                elif self.paste_dest is None:
                    self.paste_hover = self._paste_reticle(event.pos)
                    self.paste_hover_face = None
                else:
                    self._paste_hover_face_at(event.pos)
            if self.chunk_view_panning and self.top_view:
                dx, dy = event.rel
                self.camera_pos[0] -= dx / self.chunk_view_scale
                self.camera_pos[2] -= dy / self.chunk_view_scale
            if self.camera_locked:
                dx, dy = event.rel
                turn = 0.18 * self.options["mouse_sensitivity"]
                if self.options["invert_mouse"]:
                    dy = -dy
                self.yaw += dx * turn
                self.pitch = max(-88.0, min(88.0, self.pitch - dy * turn))
            if self.right_button_held and self.selection_creating:
                endpoint = self._current_aimed_block()
                if endpoint is not None:
                    self._update_selection_preview(endpoint)
            elif self.selection_creating:
                endpoint = self._pick_select_point(event.pos)
                if endpoint is not None:
                    self._update_selection_preview(endpoint)
            elif self.selection_resize is not None:
                self._update_selection_resize(event.pos)
            elif self.selection_world:
                if self.selection_face_lock_pos != event.pos:
                    self.selection_face_lock_pos = None
                    self.selection_hover_face = self._pick_selection_face(event.pos)

    # Tools whose click does something at one block: with the right mouse held
    # that block is the one in the air at the reticle (Select, Chunk and Paste
    # have their own handling; the others start a selection there).
    RETICLE_TOOLS = ("brush", "line", "player", "spawn")

    def _reticle_click(self):
        center = (self.size[0] // 2, self.size[1] // 2)
        target = self._find_air_target(center)
        if target is None:
            self.status = "No air block at the reticle"
            return
        if self.active_tool == "brush":
            self._brush_begin(center, target)
        elif self.active_tool == "line":
            self._line_add_point(center, bool(pygame.key.get_mods() & pygame.KMOD_SHIFT), target)
        else:
            self._player_scene_click(center, target)

    def _begin_aim_selection(self):
        center = (self.size[0] // 2, self.size[1] // 2)
        anchor = self._find_air_target(center)
        if anchor is None:
            self.status = "No air block at the reticle"
            return
        self.selection_anchor = anchor
        self.selection_end = anchor
        self.selection_creating = True
        self.selection_world = None
        self._update_selection_preview(anchor)
        self.status = "Blue start set · aim and move, then left-click to finish"

    def _current_aimed_block(self):
        center = (self.size[0] // 2, self.size[1] // 2)
        # While camera control is held, the selection endpoint must be the
        # same air voxel shown by the reticle, never the solid ray hit.
        return self._find_air_target(center) or self.selection_anchor

    def _update_selection_preview(self, endpoint):
        if self.selection_anchor is None:
            return
        self.selection_end = tuple(int(value) for value in endpoint)
        self.selection_preview = self._bounds_from_points(self.selection_anchor, self.selection_end)
        if self.active_tool == "chunk":
            self.selection_preview = self._chunk_bounds(self.selection_preview)
        low, high = self.selection_preview
        sx, sy, sz = (high[0] - low[0] + 1, high[1] - low[1] + 1, high[2] - low[2] + 1)
        self.selection_size = f"{sx}W × {sz}L × {sy}H"

    def _click(self, pos):
        x, y = pos
        width, height = self.size
        if self.screen == "home":
            menu = self._home_rects()
            if self._inside(menu["open"], pos):
                self._open_world()
            elif self._inside(menu["quick"], pos):
                latest = last_opened(self.recent_worlds)
                last = self.last_world or (Path(latest["path"]) if latest else None)
                if last and (last / "level.dat").is_file():
                    self._load_world(last)
                else:
                    self._open_world()
            elif any(self._inside(self._recent_forget_rect(rect), pos) for rect, _e in self._home_recent_rects()):
                entry = next(entry for rect, entry in self._home_recent_rects()
                             if self._inside(self._recent_forget_rect(rect), pos))
                forget_world(self.recent_worlds, entry)
                self.status = f"Removed {entry['name']} from the recent worlds (the world itself is kept)"
            elif any(self._inside(rect, pos) for rect, _entry in self._home_recent_rects()):
                entry = next(entry for rect, entry in self._home_recent_rects() if self._inside(rect, pos))
                self._open_recent_world(entry)
            elif any(self._inside(rect, pos) for rect in self._home_folder_rects().values()):
                which = next(k for k, rect in self._home_folder_rects().items() if self._inside(rect, pos))
                self._open_folder_of(which)
            elif self._inside(menu["controls"], pos):
                self._open_help()
            elif self._inside(menu["options"], pos):
                self._open_options()
            elif any(self._inside(menu[key], pos) for key, _label, _url in self.HOME_LINKS):
                self._open_home_link(next(key for key, _l, _u in self.HOME_LINKS if self._inside(menu[key], pos)))
            elif self._inside(menu["about"], pos):
                self._show_info("About", "Daiku Editor\nA Windows-first Minecraft Java world editor.\n"
                                "Released under the MIT License.\n\n"
                                "NOT AN OFFICIAL MINECRAFT PRODUCT. NOT APPROVED BY OR\n"
                                "ASSOCIATED WITH MOJANG OR MICROSOFT.\n"
                                "A new program modelled on MCEdit / MCEdit-Unified; its behaviour,\n"
                                "look and source code served as a reference. Not a fork of MCEdit,\n"
                                "and not affiliated with its developers. Thanks to them.\n\n"
                                "Minecraft textures are read from your own installed game;\n"
                                "none are included. Back up your worlds before editing.")
            elif self._inside(menu["quit"], pos):
                self.running = False
            return
        self.last_click_pos = pos
        if self.brush_adv_open:
            self._click_brush_adv(pos)  # the Advanced dialog has the mouse until Done / Esc
            return
        if self.line_adv_open:
            self._click_line_adv(pos)
            return
        bar = self._top_bar_rects()
        if self.view_menu_open and self._click_view_menu(pos):
            return
        if self.sym_menu_open and not self._inside(bar["sym"], pos) and self._click_sym_menu(pos):
            return
        if self.show_menu_open and not self._inside(bar["show"], pos):
            # MCEdit's Show… menu: each row toggles a layer; any other click closes it.
            self.show_menu_open = False
            for i, (attr, label) in enumerate(self.SHOW_ITEMS):
                if self._inside(self._show_item_rect(i), pos):
                    setattr(self, attr, not getattr(self, attr))
                    self.status = f"{label}: {'shown' if getattr(self, attr) else 'hidden'}"
                    if attr == "hide_back_faces":
                        self.options[attr] = self.hide_back_faces
                        preferences.save_options(self.options)
                        self.status = ("Back faces hidden: hollows show from inside, as in MCEdit"
                                       if self.hide_back_faces else "Back faces drawn")
                    if attr == "mod_block_outline":
                        self.options[attr] = self.mod_block_outline
                        preferences.save_options(self.options)
                        self.status = ("Mod blocks have a glowing rim" if self.mod_block_outline
                                       else "Mod blocks are drawn without the rim")
                    if attr == "show_entities" and self.show_entities and self.entity_index is not None:
                        self.status += f" ({self.entity_count:,} nearby)"
                    if attr in ("show_entities", "show_entity_outlines"):
                        if self.show_entities:
                            self.status = "Entities: models" + (" with outlines" if self.show_entity_outlines else "")
                        elif self.show_entity_outlines:
                            self.status = ("Entities: boxes and outlines only "
                                           "(turn Entity Outlines off too to hide them all)")
                        else:
                            self.status = "Entities: hidden"
                    return
            return
        if self._click_copy_panel(pos):
            return
        panel = self._tool_panel_rect()
        if self.block_field_focus and not self._inside(panel, pos):
            self._unfocus_field()

        if self._inside(bar["menu"], pos):
            self._close_to_menu()
        elif self._inside(bar["view"], pos):
            self.view_menu_open = True
            self.show_menu_open = False
        elif self._inside(bar["show"], pos):
            self.show_menu_open = not self.show_menu_open
            self.view_menu_open = False
        elif self._inside(bar["chunk_view"], pos):
            self._toggle_chunk_view()  # MCEdit's viewport button (Shortcut: Tab)
        elif self._inside(bar["air"], pos):
            self._toggle_air_aim()
        elif self._inside(bar["sym"], pos):
            self.sym_menu_open = not self.sym_menu_open
            self.view_menu_open = self.show_menu_open = False
        elif self._inside(bar["dimension"], pos):
            self._switch_dimension()
        elif self._inside(bar["undo"], pos):
            self._history_step(self.undo_stack, self.redo_stack, undo=True)
        elif self._inside(bar["redo"], pos):
            self._history_step(self.redo_stack, self.undo_stack, undo=False)
        elif self._inside(bar["waypoints"], pos):
            self._open_waypoints()
        elif self._inside(bar["help"], pos):
            self._open_help()
        elif self._inside(bar["save"], pos):
            self._save_world()
        elif self._inside(bar["world_info"], pos) and self.world:
            self._open_world_info()
        elif y < 42:
            pass  # the empty part of the top bar
        elif self._inside(panel, pos):
            for rect, action, _draw in self._air_row_controls():
                if self._inside(rect, pos):
                    self._unfocus_field()
                    action()
                    return
            if self.active_tool in PANEL_TOOLS:
                for rect, action, _draw in self._tool_panel_controls():
                    if self._inside(rect, pos):
                        if not (isinstance(action, str) and action == self.block_field_focus):
                            self._unfocus_field()
                        if isinstance(action, str):
                            self._focus_field(action)
                        else:
                            self.panel_press_pos = pos  # for controls that need the point (scroll bars)
                            action()
                        return
                self._unfocus_field()
            elif self.active_tool == "select":
                for i, name in enumerate(self.SELECT_ACTIONS):
                    if self._inside(self._select_button_rect(i), pos):
                        self._select_action(name)
                        return
                for rect, action, _text, _active in self._select_shape_controls():
                    if self._inside(rect, pos):
                        action()
                        return
                self.status = "Choose a selection action"
        elif self.selection_world and self._click_selection_nudge(pos):
            return
        else:
            for (key, _glyph, _label), rect in zip(TOOLS, self._tool_tile_rects()):
                if self._inside(rect, pos):
                    self._set_tool(key)
                    return
            if (y < height - 80 and self.world and self.selection_world
                    and self.active_tool not in ("select", "chunk")):
                if self.selection_face_lock_pos == pos and self.selection_hover_face:
                    face = self.selection_hover_face
                else:
                    face = self._pick_selection_face(pos)
                if face is not None:
                    self.selection_resize = {
                        "face": face,
                        "mouse": pos,
                        "bounds": self.selection_world,
                        "axis_screen": self._selection_axis_screen_vector(face),
                    }
                    self.status = "Drag this face to resize the selection"
            elif (y < height - 80 and self.world and self.active_tool == "select"
                  and self.selection_shape == "polygon"):
                self._add_polygon_point(pos)  # a polygon is clicked corner by corner
            elif y < height - 80 and self.world and self.active_tool in ("select", "chunk"):
                # The Chunk tool selects like Select, a whole chunk column at a time.
                if self.selection_creating:
                    endpoint = self._pick_select_point(pos)
                    if endpoint is not None:
                        self._finish_world_selection(endpoint)
                    else:
                        self.status = "Aim at a block and left-click to finish the selection"
                else:
                    if self.selection_face_lock_pos == pos and self.selection_hover_face:
                        face = self.selection_hover_face
                    else:
                        face = self._pick_selection_face(pos) if self.selection_world else None
                    if face is not None:
                        self.selection_resize = {
                            "face": face,
                            "mouse": pos,
                            "bounds": self.selection_world,
                            "axis_screen": self._selection_axis_screen_vector(face),
                        }
                        self.status = "Drag this face to resize the selection"
                    else:
                        anchor = self._pick_select_point(pos)
                        if anchor is None:
                            self.status = "No block hit at this position"
                        else:
                            self.selection_anchor = anchor
                            self.selection_end = anchor
                            self.selection_creating = True
                            self.selection_world = None
                            self.selection_press_pos = pos  # releasing elsewhere ends a drag-select
                            self._update_selection_preview(anchor)
                            self.status = "Move the cursor to grow the box; click again to fix it"

    @staticmethod
    def _inside(rect, pos):
        x, y, w, h = rect
        return x <= pos[0] <= x + w and y <= pos[1] <= y + h

    def _open_world(self):
        dialog = tk.Tk()
        dialog.withdraw()
        try:
            folder = filedialog.askdirectory(title=tr("Select a Minecraft Java world folder"), parent=dialog)
        finally:
            dialog.destroy()
        if not folder:
            return
        candidate = Path(folder)
        if not (candidate / "level.dat").is_file():
            popup = tk.Tk()
            popup.withdraw()
            messagebox.showerror(tr("Cannot open world"), tr("The selected folder does not contain level.dat."), parent=popup)
            popup.destroy()
            return
        self._load_world(candidate)

    def _load_world(self, candidate: Path):
        candidate = Path(candidate).resolve()
        if self.world is not None and self.world.path == candidate:
            self.screen = "editor"
            return
        try:
            # Version first, read-only: a refused world is not touched (no session.lock).
            if not self._version_allows(JavaWorld(candidate, lock=False)):
                return
            opened_world = JavaWorld(candidate)
        except Exception as error:
            self._show_error("Cannot open world", str(error))
            return
        if not self._close_world():
            opened_world.close()
            return
        self.world = opened_world
        self.world_path = candidate
        self.last_world = candidate
        self.screen = "editor"
        if self.mesh_pool is None:
            self._start_mesh_pool()
        else:
            self.mesh_pool.retarget(candidate)  # the processes are there already: no new start-up
        region_dir = self.world.region_directory(self.dimension)
        region_count = len(list(region_dir.glob("r.*.*.mca"))) if region_dir.is_dir() else 0
        self.far_terrain.clear()
        self.lod_colors = None
        self.mesh_cache.clear()
        self.mesh_sizes.clear()
        self.mesh_bytes = 0
        self.mesh_candidate_cache_key = None
        self.mesh_candidate_iterator = None
        self.mesh_priority_queue.clear()
        self.mesh_priority_keys.clear()
        self.empty_meshes.clear()
        self.mesh_detail_cache.clear()
        self.mesh_jobs.clear()
        self.mesh_revisions.clear()
        self.mesh_job_revisions.clear()
        self.mesh_job_detail.clear()
        self.edit_revision = 0
        self.aim_cache_key = None
        self._edit_chunks.clear()
        self.selection_world = None
        self.selection_preview = None
        self.selection_anchor = None
        self.selection_end = None
        self.selection_creating = False
        self.selection_resize = None
        self.selection_hover_face = None
        self.selection_size = "No selection"
        self._end_paste()
        self.undo_stack.clear()
        self.redo_stack.clear()
        self.selection_committed = None
        self.player_moving = False
        self._refresh_players()
        self.player_selected = self.player_list[0][0] if self.player_list else None
        start = dict(self.player_list).get(self.player_selected)
        if start is not None and start.dimension == "Overworld":
            (px, py, pz), player_yaw, player_pitch = start.pos, start.yaw, start.pitch
        else:
            sx, sy, sz = self.spawn_place.pos
            px, py, pz = sx + 0.5, float(sy), sz + 0.5
            player_yaw, player_pitch = 0.0, 0.0
        self.player_position = (px, py, pz)
        remember_world(self.recent_worlds, candidate, self.world.name)
        self.camera_pos = [px, py + 10.0, pz]
        self.yaw = (player_yaw + 180.0) % 360.0
        self.pitch = max(-75.0, min(-8.0, -25.0 - player_pitch))
        self.top_view = False
        self._reset_entities()
        self._set_world_version()
        self.status = (f"Loaded {self.world.name} · DataVersion {self.world.data_version} · "
                       f"{region_count} region files · loading nearby chunks")
        if self.world_version_note:
            self.status = self.world_version_note
        self._set_world_caption()
        self._offer_recovery()

    def _app_caption(self) -> str:
        """The editor's name for the window title. The trial of outside-only
        meshes is made to look the same, so the title says when it is on."""
        if self.outside_from is None:
            return APP_NAME
        return f"{APP_NAME}  [DAIKU_OUTSIDE_FACES={self.outside_from}]"

    def _set_world_caption(self):
        if self.world is None:
            pygame.display.set_caption(self._app_caption())
        else:
            pygame.display.set_caption(f"{self.world.name} ({self.world_version_name}) — {self._app_caption()}")

    def _version_allows(self, world) -> bool:
        """Older formats are refused (a misread chunk must never be saved);
        a world newer than the tested version opens after a warning, and one
        from 26.1 or newer (another folder layout) is not opened."""
        from daiku import versions
        data_version = int(world.data_version or 0)
        name = versions.name_for(data_version)
        kind = versions.support(data_version)
        if kind == "too_new":
            self._ask(trf("This world is from Minecraft 26.1 or newer: {}", name),
                      [tr("Daiku Editor opens worlds from 1.6 to 1.21.11."),
                       tr("26.1 changed how worlds are saved; this version cannot read it yet."),
                       tr("This world was not changed.")],
                      [("OK", True)], default=True, cancel=True)
            return False
        if kind == "legacy":
            regions = world.region_directory("Overworld")
            if regions.is_dir() and not any(regions.glob("*.mca")) and any(regions.glob("*.mcr")):
                self._ask(tr("This world is from Minecraft 1.1 or older"),
                          [tr("Open it once in Minecraft 1.2 or newer to convert it, then open it here."),
                           tr("This world was not changed.")],
                          [("OK", True)], default=True, cancel=True)
                return False
            from daiku.world.legacy_chunks import release_guess
            if not data_version and release_guess(world.level_data) is None:
                release = self._ask(tr("Which Minecraft version is this world from?"),
                                    [tr("Worlds of 1.7 and older do not record their version."),
                                     tr("It decides which blocks the block list offers.")],
                                    [("1.7", (1, 7)), ("1.6", (1, 6)), ("Cancel", None)],
                                    default=(1, 7), cancel=None)
                if release is None:
                    return False
                self.legacy_release = release
            else:
                self.legacy_release = None
            return True
        if kind == "newer":
            return bool(self._ask(
                trf("This world is newer than 1.21.11: {}", name),
                [tr("It may use data Daiku Editor does not know yet."),
                 tr("Back up the world before saving edits.")],
                [("Open", True), ("Cancel", False)], default=False, cancel=False))
        return True

    def _close_world(self) -> bool:
        self._release_camera_capture()
        self._close_library()
        if self.world is not None:
            has_changes = self.world.has_unsaved_changes()
            if has_changes:
                choice = self._ask_save_changes()
                if choice is None:
                    return False
                if choice:
                    try:
                        self.world.save()
                    except Exception as error:
                        self._show_error("Save failed", str(error))
                        return False
                # Saved or deliberately not saved: the crash copy is not needed.
                self._recovery_forget(self.world.path)
            else:
                self.autosaver.wait()
            # Worker jobs hold references to the region cache; finish before releasing the file lock.
            for future in self.mesh_jobs.values():
                future.cancel()
                try:
                    future.result()
                except Exception:
                    pass
            self.world.close()
            self.world = None
            self._reset_entities()
            # The mesh pool stays for the next world (see MeshWorkerPool.retarget).
            for batches in self.mesh_cache.values():
                self._delete_mesh_batches(batches)
            self.far_terrain.clear()
            self.mesh_cache.clear()
            self.mesh_sizes.clear()
            self.mesh_bytes = 0
            self.mesh_candidate_cache_key = None
            self.mesh_candidate_iterator = None
            self.empty_meshes.clear()
            self.mesh_detail_cache.clear()
            self.mesh_jobs.clear()
            self.mesh_job_detail.clear()
            self._edit_chunks.clear()
            self.selection_world = None
            self.selection_preview = None
            self.selection_anchor = None
            self.selection_end = None
            self.selection_creating = False
            self.selection_resize = None
            self.selection_hover_face = None
            self.selection_size = "No selection"
            self._end_paste()
        self.world_path = None
        self._release_camera_capture()
        return True

    def _close_to_menu(self):
        # Release a captured/hidden mouse before showing a save prompt or the home menu.
        self._release_camera_capture()
        if not self._close_world():
            return False
        self.screen = "home"
        pygame.display.set_caption(self._app_caption())
        self.status = "World closed"
        return True

    def _release_camera_capture(self):
        self.camera_locked = False
        self.right_button_held = False
        pygame.event.set_grab(False)
        pygame.mouse.set_visible(True)
        pygame.mouse.get_rel()

    def _has_unsaved_changes(self):
        if self.world is None:
            return False
        return self.world.has_unsaved_changes()

    def _ask_save_changes(self):
        """MCEdit's "Save unsaved edits before closing?" with Cancel / Don't
        Save / Save. True: save, False: close without saving, None: stay."""
        return self._ask("Save your changes before closing?",
                         ("If you don't save, your edits will be lost.",),
                         (("Cancel", None), ("Don't Save", False), ("Save", True)),
                         default=True, cancel=None, keys={pygame.K_n: False, pygame.K_d: False})

    MODAL_BUTTON_H = 34

    def _modal_layout(self):
        """Rects of the open question's box and buttons."""
        message, details, buttons = self.modal["message"], self.modal["details"], self.modal["buttons"]
        # Measured, not counted: translated text (Japanese) is wider per character.
        widths = [max(96, 26 + self._text_width(label, 16, True)) for label, _value in buttons]
        gap = 12
        row = sum(widths) + gap * (len(widths) - 1)
        box_w = max(row + 48, 40 + self._text_width(message, 16, True),
                    *(40 + self._text_width(line, 13) for line in details), 360)
        box_w = min(box_w, self.size[0] - 20)
        box_h = 64 + 20 * len(details) + self.MODAL_BUTTON_H + 18
        x, y = (self.size[0] - box_w) / 2, (self.size[1] - box_h) / 2
        bx, by = x + (box_w - row) / 2, y + box_h - self.MODAL_BUTTON_H - 18
        rects = []
        for w_, (label, value) in zip(widths, buttons):
            rects.append(((bx, by, w_, self.MODAL_BUTTON_H), label, value))
            bx += w_ + gap
        return (x, y, box_w, box_h), rects

    def _draw_modal(self):
        (x, y, w, h), rects = self._modal_layout()
        self._rect(0, 0, self.size[0], self.size[1], (0, 0, 0, 90))
        self._rect(x, y, w, h, (24, 24, 24, 245), border=(95, 95, 95))
        self._text(self.modal["message"], x + w / 2, y + 22, WHITE, 16, True, "center")
        for i, line in enumerate(self.modal["details"]):
            # Brighter than MUTED: this is what the question is about, on a dark box.
            self._text(line, x + w / 2, y + 50 + i * 20, (205, 205, 205), 13, False, "center")
        mouse = pygame.mouse.get_pos()
        for rect, label, value in rects:
            default = value == self.modal["default"]
            hover = self._inside(rect, mouse)
            rx, ry, rw, rh = rect
            self._rect(rx, ry, rw, rh, (62, 62, 62) if hover else BUTTON,
                       border=(150, 150, 230) if default else (90, 90, 90), width=2 if default else 1)
            self._text(label, rx + rw / 2, ry + (rh - 16) / 2, (170, 170, 255) if default else YELLOW,
                       16, True, "center")

    def _ask(self, message, details, buttons, default=None, cancel=None, keys=None):
        """Ask in the editor window (MCEdit's ask): returns the value of the
        button clicked. Enter picks ``default``, Esc or closing ``cancel``."""
        self._release_camera_capture()
        self.modal = {"message": message, "details": tuple(details), "buttons": tuple(buttons),
                      "default": default}
        try:
            while True:
                for event in pygame.event.get():
                    if event.type == pygame.QUIT:
                        return cancel
                    if event.type == pygame.VIDEORESIZE:
                        self._event(event)
                    elif event.type == pygame.KEYDOWN:
                        if self._global_key(event):
                            continue  # F2 screenshot of the question, F3 hide UI
                        if event.key == pygame.K_ESCAPE:
                            return cancel
                        if event.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
                            return default
                        if keys and event.key in keys:
                            return keys[event.key]
                    elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
                        for rect, _label, value in self._modal_layout()[1]:
                            if self._inside(rect, event.pos):
                                return value
                self._draw()
                self.clock.tick(60)
        finally:
            self.modal = None

    @staticmethod
    def _show_error(title: str, message: str):
        # Windows' own message box: F2 cannot photograph it, so its text goes
        # to the message log for reports (Ctrl+C in the box also copies it).
        from daiku import reports
        reports.log_message(title, message)
        dialog = tk.Tk()
        dialog.withdraw()
        try:
            messagebox.showerror(tr(title), tr(message), parent=dialog)
        finally:
            dialog.destroy()

    def _save_world(self):
        if self.screen == "editor" and self.world_path:
            self.save_overlay_until = pygame.time.get_ticks() + 500
            self.save_overlay_title = "Saving world…"
            self.save_overlay_detail = "Writing region files and backups"
            try:
                self.status = "Saving world files…"
                self._draw(force_save_overlay=True)
                self.save_overlay_until = pygame.time.get_ticks() + 500
                if self.mesh_pool is not None:
                    self.mesh_pool.wait_idle()  # no worker reading a region file being replaced
                count = self.world.save() if self.world else 0
                if count and self.mesh_pool is not None:
                    self.mesh_pool.world_saved()
                if self.world and not self.world.has_unsaved_changes():
                    self._recovery_forget(self.world.path)  # saved: no crash copy needed
                self.generated_marker_version += 1
                if count:
                    self.status = f"Saved and overwrote {count} world file(s) · 3 rotating backups kept"
                    self.save_overlay_title = "World saved"
                    self.save_overlay_detail = f"{count} file(s) · 3 backups kept"
                    codec = self.world.codec if self.world else None
                    if getattr(codec, "missing", 0):
                        # Pasted blocks the world's version does not have (1.12 and older).
                        codec.missing = 0
                        self.status = "Saved · blocks this version does not have were written as air"
                else:
                    self.status = "No unsaved changes · no files were overwritten"
                    self.save_overlay_title = "Already saved"
                    self.save_overlay_detail = "No files needed to be written"
            except Exception as error:
                self.status = f"Save failed: {error}"
                self.save_overlay_title = "Save failed"
                self.save_overlay_detail = str(error)[:72]

    def _draw_saving_overlay(self):
        width, height = self.size
        self._begin_ui()
        card_width, card_height = 420, 112
        left, top = (width - card_width) / 2, (height - card_height) / 2
        self._rect(left, top, card_width, card_height, (32, 32, 32, 238), border=(130, 130, 130))
        self._text(self.save_overlay_title, left + 18, top + 20, YELLOW, 20, True)
        self._text(self.save_overlay_detail, left + 18, top + 61, WHITE, 13)

    TILE_OFF = (92, 92, 92)  # the text of a tool's tile that cannot be chosen now

    def _tool_blocked(self, tool):
        """Why the tool cannot be chosen as things are (its tile on the bar
        is drawn dark then), or None."""
        if tool == "fill" and not self.selection_world:
            # MCEdit enables the Fill tool only while there is a selection.
            return "Fill needs a selection · select a region first"
        return None

    def _set_tool(self, tool):
        self._unfocus_field()
        self.pick_armed = None
        if self.brush_stroke is not None:
            self._brush_end()
        self.brush_hover = None
        self.percent_dragging = False
        if self.block_picker_open:
            self._close_block_picker(commit=False)
        blocked = self._tool_blocked(tool)
        if blocked:
            self.status = blocked
            return
        if tool == "copy":
            self._copy_selection()  # the Copy button copies; the current tool stays
            return
        if tool == "import":
            self._open_library()  # MCEdit's Import: the schematics folder, then place one
            return
        if tool == "clone":
            self._clone_selection()
            return
        if self.active_tool == "paste" and tool != "paste":
            self._end_paste(keep_tool=True)
        self.player_moving = False
        previous, self.active_tool = self.active_tool, tool
        self.status = TOOL_TIPS.get(tool, f"{TOOL_NAMES[tool]} tool selected")
        if tool == "paste" and self.paste_schematic is None:
            self.status = "Paste: choose what to place · Clone Selection, a copy, or a file"
        if tool == "chunk" and self.selection_world and not self.selection_creating:
            # MCEdit's Chunk tool works on whole chunks: the selection grows to them.
            snapped = self._chunk_bounds(self.selection_world)
            if snapped != self.selection_world:
                self._set_selection(snapped)
                self._commit_selection()
                self.status = "Chunk: selection grown to whole chunks · click to select chunks"
        # MCEdit opened the block picker as Fill was chosen; here the blocks
        # chosen last stay, and the block buttons open the picker.

    # ---- MCEdit's Fill / Replace ----

    def _slot_block(self, slot):
        if slot.startswith("filter:"):
            return self._filter_slot_block(slot)
        if slot == "brush":
            return self._brush_slot_block()
        if slot.startswith("brush:"):
            return self._brush_mix_block(int(slot[6:]))
        if slot in self.paste_replace:
            return self.paste_replace[slot]
        if slot == "line":
            return self.line_block
        if slot.startswith("more:"):
            index = int(slot[5:])
            return self.replace_more[index][0] if index < len(self.replace_more) else self.replace_block
        return self.fill_block if slot == "fill" else self.replace_block

    def _set_slot_block(self, slot, state, wildcard=False):
        """Set the Fill/Find ("fill") or Replace-with ("replace") block. Like
        MCEdit's BlockButton, the block it replaces joins the recent strip."""
        previous = self._slot_block(slot)
        recent = self.recent_blocks[slot]
        if previous != state and previous not in recent:
            recent.insert(0, previous)
        if state in recent:
            recent.remove(state)
        del recent[7:]
        if slot.startswith("filter:"):
            self._set_filter_slot_block(slot, state)
            return
        if slot == "brush":
            self._set_brush_slot_block(state)
            return
        if slot.startswith("brush:"):
            self._set_brush_mix_block(int(slot[6:]), state)
            return
        if slot in self.paste_replace:
            self.paste_replace[slot] = state
            self.status = f"{'Find' if slot == 'paste_find' else 'Replace with'}: {self._block_label(state)}"
            return
        if slot == "line":
            self.line_block = state
            self.status = f"Line block: {self._block_label(state)}"
            return
        if slot.startswith("more:"):
            index = int(slot[5:])
            if index < len(self.replace_more):
                self.replace_more[index][0] = state
            self.status = f"Replace with: {self._block_label(state)}"
            return
        if slot == "fill":
            self.fill_block = state
            self.fill_wildcard = wildcard
        else:
            self.replace_block = state
        self.fill_marker_key = None
        role = ("Find" if self.fill_replacing else "Fill with") if slot == "fill" else "Replace with"
        self.status = f"{role}: {self._block_label(state, wildcard)}"

    def _block_label(self, state, wildcard=False):
        text = self._block_display_name(state.name)
        if wildcard:
            return f"{text} (any subtype)"
        if state.properties:
            text += " [" + ",".join(f"{k}={v}" for k, v in state.properties) + "]"
        return text

    def _toggle_replacing(self):
        self._unfocus_field()
        self.fill_replacing = not self.fill_replacing
        self.fill_marker_key = None
        if self.fill_replacing:
            self.status = "Replace: Find → Replace with · X swaps · Enter replaces"
        else:
            self.status = "Fill: sets every block of the selection"

    def _set_replacing(self, replacing):
        """The Fill panel's Fill / Replace tabs."""
        if self.fill_replacing != replacing:
            self._toggle_replacing()

    def _swap_fill_blocks(self):
        if not self.fill_replacing:
            self.status = "Swap works in Replace mode (R)"
            return
        self.fill_block, self.replace_block = self.replace_block, self.fill_block
        self.recent_blocks["fill"], self.recent_blocks["replace"] = (
            self.recent_blocks["replace"], self.recent_blocks["fill"])
        self.fill_wildcard = False
        self.fill_marker_key = None
        self.status = (f"Swapped · Find {self._block_label(self.fill_block)} → "
                       f"{self._block_label(self.replace_block)}")

    def _toggle_keep_data(self):
        self.fill_keep_data = not self.fill_keep_data
        self.status = ("Keep Data Intact: facing, half, axis… are kept where the new block has them"
                       if self.fill_keep_data else "Keep Data Intact off")

    def _set_replace_percent(self, value):
        value = max(0.0, min(100.0, round(float(value), 1)))
        self.replace_percent = value
        self.percent_text = f"{value:g}"

    def _begin_percent_drag(self):
        self._unfocus_field()
        self.percent_dragging = True
        self._set_percent_from_slider(self.last_click_pos[0])

    def _set_percent_from_slider(self, mouse_x):
        x, _y, w, _h = self.percent_track_rect
        self._set_replace_percent(round((mouse_x - x) / w * 100.0))
        self.status = f"Replace chance: {self.replace_percent:g}%"

    def _pick_fill_block(self, pos):
        """MCEdit's Pick Block (hold Alt and click): the block under the cursor,
        with its states, becomes the Fill / Find block."""
        target = self._pick_block(pos)
        if target is None:
            self.status = "No block under the cursor"
            return
        state = EditSession(self.world, self.dimension, self._edit_chunks).get(*target)
        if state is not None:
            self._set_slot_block("fill", state)
            self.status = f"Picked {self._block_label(state)}"

    FILL_MATCHES = (("exact", "This block"), ("family", "All colours"), ("list", "List"))

    def _set_fill_match(self, match):
        self.fill_match = match
        if match == "family":
            members = families.members(self.fill_block.name, BLOCK_CATALOG_SET)
            family = families.family_of(self.fill_block.name)
            self.status = (tr("Find every {}: {} blocks").format(family.partition(":")[2], len(members))
                           if family else "This block has no colours or wood types: Find finds just it")
        elif match == "list":
            self.status = "Find list: tick blocks in the list, or type them (white_wool,*_carpet)"
            if self.world is not None:
                self._choose_find_list()
        else:
            self.status = "Find: the block above"

    def _toggle_keep_variant(self):
        self.fill_keep_variant = not self.fill_keep_variant
        self.status = ("Keep colour: each block keeps its colour or wood (red_wool → red_terracotta)"
                       if self.fill_keep_variant else "Every found block becomes the Replace-with block")

    def _fill_rows(self) -> dict:
        """Where each part of the Replace panel starts (pixels below its top):
        shared by the controls and the panel's height."""
        rows = {}
        ty = 158 + (30 if self.fill_match == "list" else 0)
        rows["summary"] = ty
        ty += 18 if self.fill_match != "exact" else 0
        rows["with"] = ty
        rows["more"] = ty + 160
        ty = rows["more"] + 30 * len(self.replace_more)
        rows["add"] = ty
        ty += 30 if len(self.replace_more) < self.MAX_REPLACE_MORE else 0
        ty += 18 if self.replace_more else 0
        rows["options"] = ty + 4
        rows["end"] = rows["options"] + 210
        return rows

    def _draw_small_block_button(self, state, rect):
        """One more Replace-with block: icon and name in a row-sized button."""
        x, y, w, h = rect
        hot = self._inside(rect, pygame.mouse.get_pos())
        self._rect(x, y, w, h, (44, 44, 44) if hot else BUTTON, border=(110, 110, 110) if hot else (80, 80, 80))
        self._draw_block_icon(state.name, x + 5, y + (h - 18) / 2, 18)
        self._text(self._fit_text(self._block_display_name(state.name), w - 34, 12), x + 28, y + (h - 15) / 2 + 1,
                   WHITE, 12)

    # ---- Replace with several blocks; the Find list from the picker ----

    MAX_REPLACE_MORE = 5  # six Replace-with blocks in all: the panel still fits a 900-high window

    def _add_replace_blocks(self, names):
        """More Replace-with blocks from the picker. Each gets the first block's
        share while the shares stay within 100%, else what is left (split)."""
        names = [n for n in names if BlockState(n) not in
                 [self.replace_block] + [state for state, _p in self.replace_more]]
        names = names[:self.MAX_REPLACE_MORE - len(self.replace_more)]
        if not names:
            self.status = tr("At most {} Replace-with blocks").format(self.MAX_REPLACE_MORE + 1)
            return
        used = self.replace_percent + sum(p for _s, p in self.replace_more)
        share = self.replace_percent
        if used + share * len(names) > 100.0:
            share = max(0.0, round((100.0 - used) / len(names), 1))
        for name in names:
            self.replace_more.append([BlockState(name), share])
        self.status = tr("Replace with {} blocks · each has its own share").format(len(self.replace_more) + 1)

    def _remove_replace_more(self, index):
        if index < len(self.replace_more):
            state, _percent = self.replace_more.pop(index)
            self.status = f"Removed {self._block_label(state)}"

    def _set_more_percent(self, index, value):
        if index < len(self.replace_more):
            self.replace_more[index][1] = max(0.0, min(100.0, round(float(value), 1)))

    def _choose_find_list(self):
        """The Find list from the picker, ticking blocks; typed families
        (*_carpet) in the list stay."""
        ticked = [entry if ":" in entry else f"minecraft:{entry}"
                  for entry in (e.strip() for e in self.find_list_text.split(","))
                  if entry and not any(c in entry for c in "*#![")]
        self._open_block_picker("find_list", multi=True, checked=ticked)

    def _set_find_list(self, names):
        keep = [e.strip() for e in self.find_list_text.split(",") if e.strip() and any(c in e for c in "*#![")]
        self.find_list_text = ",".join(keep + [name.partition(":")[2] for name in names])
        self.fill_match = "list"
        summary, error = self._find_summary()
        self.status = f"Find list: {error or summary}"

    def _find_summary(self):
        """(text, error) about what Find finds with the Match row's choice."""
        if self.fill_match == "family":
            family = families.family_of(self.fill_block.name)
            if family is None:
                return "No colours or woods: just this block", None
            count = len(families.members(self.fill_block.name, BLOCK_CATALOG_SET))
            return tr("{} ({} blocks)").format(family.partition(":")[2], count), None
        if self.fill_match == "list":
            try:
                mask = parse_mask(self.find_list_text, BLOCK_CATALOG_SET)
            except PatternError as problem:
                return "", str(problem)
            if mask is None:
                return "", "Type blocks to find (e.g. white_wool,*_carpet)"
            count = sum(1 for name in BLOCK_CATALOG if mask(BlockState(name)))
            return tr("{} kinds of block").format(count), None
        return "", None

    def _replace_steps(self):
        """[(mapper, chance)] for Replace: the Replace-with block at the replace
        chance, then each added block at its own share. Shares are of the
        blocks found at the start, so each later pass takes its share of what
        the earlier ones left. None (and a status) when it cannot run."""
        targets = [(self.replace_block, self.replace_percent)] + [
            (state, percent) for state, percent in self.replace_more]
        total = sum(percent for _state, percent in targets)
        if total > 100.0 + 1e-6:
            self.status = tr("The shares add up to {:g}%: at most 100%").format(total)
            return None
        steps, used = [], 0.0
        for state, percent in targets:
            if percent <= 0:
                continue
            mapper = self._replace_mapper(state)
            if mapper is None:
                return None
            left = 100.0 - used
            steps.append((mapper, min(100.0, percent / left * 100.0) if left > 0 else 0.0))
            used += percent
        if not steps:
            self.status = "Replace: every share is 0%"
            return None
        return steps

    def _replace_verb(self):
        if self.replace_more:
            total = self.replace_percent + sum(percent for _state, percent in self.replace_more)
            return tr("Replace ({} blocks, {:g}%)").format(len(self.replace_more) + 1, total)
        percent = self.replace_percent
        return f"Replace ({percent:g}%)" if percent < 100 else "Replace"

    def _replace_mapper(self, target=None):
        """The block -> new block (or None) function of Replace, or None and a status."""
        find, target = self.fill_block, (self.replace_block if target is None else target)
        any_subtype, keep_data = self.fill_wildcard, self.fill_keep_data
        properties = self.minecraft_textures.block_properties
        match = None
        if self.fill_match == "family":
            match = families.family_matcher(find.name)
        elif self.fill_match == "list":
            _text, error = self._find_summary()
            if error:
                self.status = f"Find list: {error}"
                return None
            match = parse_mask(self.find_list_text, BLOCK_CATALOG_SET)
        keep_variant = self.fill_keep_variant

        def replace(block):
            return brushes.replacement_for(block, find, target, any_subtype=any_subtype, keep_data=keep_data,
                                           block_properties=properties, match=match,
                                           keep_variant=keep_variant, known=BLOCK_CATALOG_SET)
        return replace

    def _confirm_fill(self):
        # The Fill tool stays chosen afterwards (unlike MCEdit), so the next
        # Fill or a further share of Replace is one click away.
        self._unfocus_field()
        if self.fill_replacing and self.world_replace_all and self.world:
            steps = self._replace_steps()
            if steps is None:
                return
            self._world_replace(steps[0][0], self._replace_verb(), steps[0][1], steps=steps)
            return
        if not self.selection_world:
            self.status = "Select a region first"
            return
        inside = self._selection_inside(self.fill_part)
        if self.fill_replacing:
            steps = self._replace_steps()
            if steps is None:
                return
            verb = self._replace_verb()
            if self.fill_part != "all":
                verb = f"{verb} ({self.fill_part})"
            self._box_edit(None, verb, 100.0, inside=inside,
                           steps=[(mapper, inside, chance) for mapper, chance in steps])
            return
        fill_block = self.fill_block

        def mapper(_block):
            return fill_block
        verb = "Fill" if self.fill_part == "all" else f"Fill ({self.fill_part})"
        self._box_edit(mapper, verb, 100.0, inside=inside)

    # ---- Block icons from the game's textures ----

    _ICON_TINTS = {"grass": (0x91, 0xBD, 0x59), "foliage": (0x77, 0xAB, 0x2F),
                   "water": (0x3F, 0x76, 0xE4)}
    _LEAF_TINTS = {"minecraft:spruce_leaves": (0x61, 0x99, 0x61),
                   "minecraft:birch_leaves": (0x80, 0xA7, 0x55)}

    def _icon_face(self, name, face):
        """(uv region, rgb tint 0..1) of one face of a block, or None."""
        tex = self.minecraft_textures
        faces = tex.block_faces.get(name)
        if not faces and tex.atlas_id is not None and shows_missing_texture(name) \
                and MISSING_TEXTURE in tex.regions:
            return tex.regions[MISSING_TEXTURE], (1.0, 1.0, 1.0)  # a mod's block
        if not faces or tex.atlas_id is None:
            return None
        path = faces.get(face) or faces.get("south") or faces.get("top") or next(iter(faces.values()))
        region = tex.regions.get(path)
        if region is None:
            return None
        block = name.partition(":")[2]
        kind = tex.block_tints.get(name, {}).get(face)
        if block in WATER_BLOCKS:
            kind = "water"
        elif block == "grass_block":
            kind = "grass" if face == "top" else None
        elif kind is None and block in TINTED_GRASS_BLOCKS:
            kind = "grass"
        rgb = self._LEAF_TINTS.get(name) if kind == "foliage" else None
        rgb = rgb or self._ICON_TINTS.get(kind, (255, 255, 255))
        return region, tuple(c / 255.0 for c in rgb)

    @staticmethod
    def _textured_quad(region, corners, color):
        """corners: image top-left, top-right, bottom-right, bottom-left."""
        u0, v0, u1, v1 = region
        glColor4f(*color)
        glTexCoord2f(u0, v1); glVertex2f(*corners[0])
        glTexCoord2f(u1, v1); glVertex2f(*corners[1])
        glTexCoord2f(u1, v0); glVertex2f(*corners[2])
        glTexCoord2f(u0, v0); glVertex2f(*corners[3])

    def _begin_icons(self):
        glEnable(GL_TEXTURE_2D)
        glBindTexture(GL_TEXTURE_2D, self.minecraft_textures.atlas_id)
        glEnable(GL_ALPHA_TEST)
        glAlphaFunc(GL_GREATER, 0.1)

    @staticmethod
    def _end_icons():
        glDisable(GL_ALPHA_TEST)
        glDisable(GL_TEXTURE_2D)

    def _draw_block_icon(self, name, x, y, size):
        """A flat 16px-style icon (the block's side), as in the picker's table."""
        if name in AIR_NAMES:
            return
        face = self._icon_face(name, "south")
        if face is None:
            self._rect(x + 1, y + 1, size - 2, size - 2, _block_color(name), border=(90, 90, 90))
            return
        region, tint = face
        self._begin_icons()
        glBegin(GL_QUADS)
        self._textured_quad(region, ((x, y), (x + size, y), (x + size, y + size), (x, y + size)),
                            (*tint, 1.0))
        glEnd()
        self._end_icons()

    def _model_icon_quads(self, name, props=()):
        """(StateQuads, tint) of a block drawn from its game model (stairs,
        slabs, fences, panes...), or None for plain cubes and plants."""
        tex = self.minecraft_textures
        if tex.block_shapes.get(name) != "model" or tex.atlas_id is None:
            return None
        # An unconnected pane or wall is almost nothing to look at: as in the
        # game's inventory, show one joined east-west where no state says otherwise.
        given = dict(props)
        path = name.partition(":")[2]
        if path.endswith("_wall"):
            joined = {"up": "true", "east": "low", "west": "low"}
        elif path.endswith(("_pane", "_fence", "_bars")) or path == "iron_bars":
            joined = {"east": "true", "west": "true"}
        else:
            joined = {}
        if joined and not any(given.get(k) not in (None, "false", "none") for k in joined if k != "up"):
            props = tuple(sorted({**given, **joined}.items()))
        quads = state_quads(tex.block_models, name, tuple(props), tex.regions, tex.white_uv)
        if quads is None or not len(quads):
            return None
        tint = tint_color(name, dict(props))
        if tint is None:
            kind = "foliage" if name.endswith(("_leaves", ":vine")) else "grass"
            tint = self._LEAF_TINTS.get(name) or self._ICON_TINTS[kind]
        return quads, tuple(c / 255.0 for c in tint)

    def _draw_model_icon(self, name, model, cx, cy, size):
        """The block's real shape, seen from the same corner as the cube icon
        (south-east, from above); faces painted back to front."""
        quads, tint = model
        w = size / 2
        pos = quads.positions  # (n, 4, 3), one block = 0..1
        sx = cx + w * (pos[:, :, 0] - pos[:, :, 2])
        sy = cy + w * (1 - pos[:, :, 1]) - w / 2 * (2 - pos[:, :, 0] - pos[:, :, 2])
        order = np.argsort((pos[:, :, 0] + pos[:, :, 1] + pos[:, :, 2]).mean(axis=1), kind="stable")
        base = [c / 255.0 for c in _block_color(name)]
        self._begin_icons()
        glBegin(GL_QUADS)
        for i in order:
            shade = float(quads.shade[i])
            if quads.textured[i]:
                rgb = tint if quads.tinted[i] else (1.0, 1.0, 1.0)
            else:
                rgb = base
            glColor4f(rgb[0] * shade, rgb[1] * shade, rgb[2] * shade, 1.0)
            for k in range(4):
                glTexCoord2f(float(quads.uvs[i, k, 0]), float(quads.uvs[i, k, 1]))
                glVertex2f(float(sx[i, k]), float(sy[i, k]))
        glEnd()
        self._end_icons()

    def _draw_block_cube(self, name, cx, cy, size, props=()):
        """MCEdit's BlockThumbView: the block as a small isometric cube, or
        in its real shape when it has a game model (``props``: its state)."""
        if name in AIR_NAMES:
            return
        if self.minecraft_textures.block_shapes.get(name) == "cross":
            self._draw_block_icon(name, cx - size * 0.4, cy - size * 0.4, size * 0.8)
            return
        model = self._model_icon_quads(name, props)
        if model is not None:
            self._draw_model_icon(name, model, cx, cy, size)
            return
        w = size / 2
        top, c, bottom = (cx, cy - w), (cx, cy), (cx, cy + w)
        ul, ur = (cx - w, cy - w / 2), (cx + w, cy - w / 2)
        ll, lr = (cx - w, cy + w / 2), (cx + w, cy + w / 2)
        quads = (("top", (top, ur, c, ul), 1.0), ("south", (ul, c, bottom, ll), 0.8),
                 ("east", (c, ur, lr, bottom), 0.62))
        faces = [(self._icon_face(name, face), corners, shade) for face, corners, shade in quads]
        if any(face is None for face, _c, _s in faces):
            r, g, b = _block_color(name)
            glBegin(GL_QUADS)
            for _face, corners, shade in faces:
                glColor4f(r / 255 * shade, g / 255 * shade, b / 255 * shade, 1.0)
                for corner in corners:
                    glVertex2f(*corner)
            glEnd()
            return
        self._begin_icons()
        glBegin(GL_QUADS)
        for (region, tint), corners, shade in faces:
            self._textured_quad(region, corners, (tint[0] * shade, tint[1] * shade, tint[2] * shade, 1.0))
        glEnd()
        self._end_icons()

    # ---- MCEdit's BlockPicker ----

    def _world_blocks(self):
        """The blocks the open world's version has (from its client jar), else
        the built-in 1.21.11 list."""
        if self.world is None:
            return BLOCK_CATALOG
        return getattr(self, "world_block_catalog", None) or BLOCK_CATALOG

    def _world_block_set(self):
        if self.world is None:
            return BLOCK_CATALOG_SET
        return getattr(self, "world_block_set", None) or BLOCK_CATALOG_SET

    def _set_world_version(self):
        """Choose the block list for the open world's version, and say when
        that version's jar is missing (the Minecraft Launcher downloads it)."""
        from daiku import versions
        self.world_block_catalog = self.world_block_set = None
        self.world_version_note = ""
        data_version = int(self.world.data_version or 0)
        self.world_version_name = versions.name_for(data_version)
        # Older worlds hold y 0..255 (every tool reads the range from here).
        WORLD_HEIGHT["Overworld"] = self.world.height_range
        codec = self.world.codec
        if codec is not None and hasattr(codec, "block_names"):
            # 1.12 and older: the blocks with an id in that version.
            from daiku.world.legacy_chunks import release_guess
            if not data_version:  # 1.8 and older do not record their version
                release = getattr(self, "legacy_release", None) or release_guess(self.world.level_data)
                if release is not None:
                    codec.release = release
            if not data_version and codec.release:
                self.world_version_name = f"{codec.release[0]}.{codec.release[1]}"
            ids = frozenset(codec.block_names())
            if ids:
                ordered = [b for b in BLOCK_CATALOG if b in ids] + sorted(ids - BLOCK_CATALOG_SET)
                self.world_block_catalog = tuple(ordered)
                self.world_block_set = frozenset(ordered)
            else:
                self.world_version_note = "The 1.21.11 client jar is needed to read blocks of this world"
            return
        jar = versions.same_release_jar(data_version)
        ids = versions.block_ids(jar) if jar is not None else None
        if ids and codec is not None:
            ids = frozenset(codec.names.up(BlockState(name)).name for name in ids)
        if ids:
            # Known (textured) blocks first in their usual order, then the rest.
            ordered = [b for b in BLOCK_CATALOG if b in ids] + sorted(ids - BLOCK_CATALOG_SET)
            self.world_block_catalog = tuple(ordered)
            self.world_block_set = frozenset(ordered)
        elif data_version != versions.TESTED_UP_TO:
            self.world_version_note = (
                f"No {self.world_version_name} client jar: the block list is 1.21.11's · "
                f"start {self.world_version_name} once in the Minecraft Launcher")

    def _open_block_picker(self, target="brush", multi=False, checked=()):
        """The block picker. ``multi``: blocks are ticked one by one and OK
        hands the whole list to the target ("find_list" or "replace_more")."""
        if self.camera_locked:
            self._set_camera_lock(False)
        self._unfocus_field()
        self.percent_dragging = False
        self.block_picker_open = True
        self.block_picker_target = target
        self.block_picker_query = ""
        self.block_picker_composing = ""  # IME text not yet confirmed
        self.block_picker_legacy = {}  # block -> old ID ("35:14") for rows found by one
        block_search.start_legacy_load()
        self.block_picker_legacy_state = block_search.legacy_state()
        self.block_picker_results = list(self._world_blocks())
        self.block_picker_multi = multi
        known = self._world_block_set()
        self.block_picker_checked = [name for name in checked if name in known]
        current_state = None
        if multi:
            current = self.block_picker_checked[0] if self.block_picker_checked else None
        elif target == "brush":
            pattern, _mask, _error = self._read_pattern_and_mask(quiet=True)
            current_state = pattern.states[0] if pattern is not None and pattern.states else None
            current = current_state.name if current_state is not None else None
        else:
            current_state = self._slot_block(target)
            current = current_state.name
        self.block_picker_selected = current if current in known else None
        # The state set under the preview (snow layers, stair facing...): the
        # slot's own to begin with, cleared when another block is chosen.
        self.block_picker_props = dict(current_state.properties) if current_state is not None else {}
        self.block_picker_props_for = self.block_picker_selected
        # "Any Subtype" belongs to the Fill / Find block (allowWildcards).
        self.block_picker_allow_any = target == "fill"
        self.block_picker_any = self.fill_wildcard if target == "fill" else False
        self.block_picker_last_click = (0, None)
        self.block_picker_scroll = 0
        self._scroll_block_picker_to_selection()
        pygame.key.start_text_input()
        # The IME's candidate window opens under the search field.
        pygame.key.set_text_input_rect(pygame.Rect(*map(int, self._block_picker_layout()["search"])))
        role = {"fill": "Find" if self.fill_replacing else "Fill with", "replace": "Replace with",
                "brush": "Brush pattern", "paste_find": "Find in the copy",
                "paste_with": "Replace with", "line": "Line block",
                "find_list": "Find list", "replace_more": "More Replace-with blocks"}.get(
            target, target.split(":")[1] if target.startswith("filter:")
            else tr("Brush block {}").format(int(target[6:]) + 1) if target.startswith("brush:")
            else "Replace with" if target.startswith("more:") else target)
        if multi:
            self.status = f"Tick blocks · {role} · click a row to tick or untick it, Enter = OK, Esc = cancel"
        else:
            self.status = f"Choose a block · {role} · type to search, Enter = OK, Esc = cancel"

    def _refresh_block_picker_results(self):
        raw = (self.block_picker_query + getattr(self, "block_picker_composing", "")).strip()
        query = block_search.fold(raw)
        self.block_picker_legacy = {}
        if not query:
            self.block_picker_results = list(self._world_blocks())
        else:
            # Old numeric IDs and old names (35:14, 35, wool) first, then names.
            known = self._world_block_set()
            for name, old in block_search.legacy_matches(raw):
                if name in known:
                    self.block_picker_legacy[name] = old
            self.block_picker_results = list(self.block_picker_legacy) + [
                block for block in self._world_blocks()
                if block not in self.block_picker_legacy and (
                    query in block.casefold()
                    or query in block.partition(":")[2].replace("_", " ").casefold()
                    or block_search.name_matches(query, self._block_display_name(block)))
            ]
        self.block_picker_legacy_state = block_search.legacy_state()
        if block_search.looks_like_id(raw) and self.block_picker_legacy_state == "missing":
            self.status = "Old ID search needs Minecraft: its client jar holds the table"
        elif block_search.looks_like_id(raw) and self.block_picker_legacy_state == "loading":
            self.status = "Reading the old ID table…"
        self.block_picker_scroll = 0
        # As in MCEdit, the first match is selected while typing.
        if self.block_picker_selected not in self.block_picker_results:
            self.block_picker_selected = self.block_picker_results[0] if self.block_picker_results else None
        self._scroll_block_picker_to_selection()

    def _move_block_picker_selection(self, delta):
        results = self.block_picker_results
        if not results:
            return
        try:
            index = results.index(self.block_picker_selected) + delta
        except ValueError:
            index = 0 if delta > 0 else len(results) - 1
        self.block_picker_selected = results[max(0, min(len(results) - 1, index))]
        self._scroll_block_picker_to_selection()

    def _scroll_block_picker_to_selection(self):
        try:
            index = self.block_picker_results.index(self.block_picker_selected)
        except ValueError:
            return
        visible = self._block_picker_visible_rows()
        if index < self.block_picker_scroll:
            self.block_picker_scroll = index
        elif index >= self.block_picker_scroll + visible:
            self.block_picker_scroll = index - visible + 1

    @staticmethod
    def _block_display_name(block_id):
        """The game's own name in the UI language, else one made from the id."""
        from daiku import game_names
        return game_names.block(block_id) or block_id.partition(":")[2].replace("_", " ").title()

    def _block_picker_layout(self):
        width, height = self.size
        dialog_w = min(760, width - 40)
        dialog_h = min(620, height - 40)
        left = (width - dialog_w) / 2
        top = (height - dialog_h) / 2
        side_w = 210
        side_x = left + dialog_w - side_w - 14
        table = (left + 14, top + 52, side_x - left - 28, dialog_h - 66)
        row_height = 22
        visible = max(1, int((table[3] - 24) // row_height))
        return {
            "dialog": (left, top, dialog_w, dialog_h),
            "search": (left + 80, top + 12, table[2] - 66, 28),
            "table": table,
            "rows_top": table[1] + 24,
            "row_height": row_height,
            "visible": visible,
            "preview": (side_x, table[1], side_w, 190),
            "state": (side_x, table[1] + 246, side_w, dialog_h - 66 - 246 - 108),
            "any": (side_x, top + dialog_h - 104, side_w, 22),
            "ok": (side_x, top + dialog_h - 54, side_w, 38),
        }

    # ---- the chosen block's state (layers, facing, half...) under the preview ----

    def _picker_props(self):
        """{property: value} set for the highlighted block; another block
        starts afresh (from its old ID's data when it was found by one)."""
        chosen = self.block_picker_selected
        if getattr(self, "block_picker_props_for", None) != chosen:
            self.block_picker_props_for = chosen
            self.block_picker_props = self._legacy_props(chosen) if chosen else {}
        return self.block_picker_props

    def _legacy_props(self, block):
        """The properties of the old ID the row was found by ("78:3": layers=4)."""
        old = self.block_picker_legacy.get(block) if getattr(self, "block_picker_legacy", None) else None
        block_id, sep, data = str(old or "").partition(":")
        if not (sep and block_id.isdigit() and data.isdigit()):
            return {}
        from daiku.formats.legacy_ids import flattening_table, legacy_to_state
        state = legacy_to_state(flattening_table(), int(block_id), int(data))
        if state is None or state.name != block:
            return {}
        values = self._block_state_values(block)
        return {k: v for k, v in state.properties if v in values.get(k, ())}

    def _block_state_values(self, block):
        textures = self.minecraft_textures
        return (getattr(textures, "block_property_values", {}) or {}).get(block, {}) if textures else {}

    def _picker_state_rows(self, layout):
        """(rect, property, values) of the rows that set the block's state."""
        if self.block_picker_multi or not self.block_picker_selected:
            return []
        x, y, w, h = layout["state"]
        values = self._block_state_values(self.block_picker_selected)
        rows = max(0, int((h - 20) // 22))
        return [((x, y + 20 + i * 22, w, 20), prop, options)
                for i, (prop, options) in enumerate(sorted(values.items())[:rows])]

    def _picker_state_click(self, pos, layout) -> bool:
        for rect, prop, options in self._picker_state_rows(layout):
            if not self._inside(rect, pos):
                continue
            props = self._picker_props()
            choices = [None] + list(options)  # None: not set (the game's default)
            index = choices.index(props.get(prop)) if props.get(prop) in choices else 0
            # The value's left half (‹) goes back; its right half (›) or the name goes on.
            step = -1 if rect[0] + rect[2] * 0.5 <= pos[0] < rect[0] + rect[2] * 0.75 else 1
            value = choices[(index + step) % len(choices)]
            if value is None:
                props.pop(prop, None)
            else:
                props[prop] = value
            return True
        return False

    def _picker_chosen_state(self):
        chosen = self.block_picker_selected
        if chosen is None:
            return None
        values = self._block_state_values(chosen)
        props = {k: v for k, v in self._picker_props().items() if k in values}
        return BlockState(chosen, tuple(sorted(props.items())))

    def _block_picker_visible_rows(self):
        return self._block_picker_layout()["visible"]

    def _block_picker_track(self, layout=None):
        layout = layout or self._block_picker_layout()
        tx, _ty, tw, th = layout["table"]
        return (tx + tw - 8, layout["rows_top"], 6, th - 26)

    def _set_block_picker_scroll(self, value):
        self.block_picker_scroll = value

    # ---- scroll bars (shared by every list): drag the bar, or click the track ----

    SCROLL_HIT = 7  # extra pixels each side of a thin bar that still grab it

    @staticmethod
    def _scrollbar_thumb(track, total, visible, scroll):
        """(top, height) of the bar inside its track."""
        _x, y, _w, h = track
        bar_h = max(20, h * visible / max(1, total))
        return y + (h - bar_h) * scroll / max(1, total - visible), bar_h

    def _draw_scrollbar(self, track, total, visible, scroll):
        if total <= visible:
            return
        x, y, w, h = track
        top, bar_h = self._scrollbar_thumb(track, total, visible, scroll)
        drag = getattr(self, "scroll_drag", None)
        mouse = pygame.mouse.get_pos()
        hot = (drag is not None and drag["track"] == tuple(track)) or (
            x - self.SCROLL_HIT <= mouse[0] <= x + w + self.SCROLL_HIT and top <= mouse[1] <= top + bar_h)
        self._rect(x, y, w, h, (40, 40, 40))
        self._rect(x, top, w, bar_h, (190, 190, 190) if hot else (120, 120, 120))

    def _scrollbar_press(self, pos, track, total, visible, scroll, set_scroll) -> bool:
        """A left press on a scroll bar: grab the bar where it was pressed, or
        (on the track) move it there; it then follows the mouse until release."""
        if total <= visible:
            return False
        x, y, w, h = track
        if not (x - self.SCROLL_HIT <= pos[0] <= x + w + self.SCROLL_HIT and y <= pos[1] <= y + h):
            return False
        top, bar_h = self._scrollbar_thumb(track, total, visible, scroll)
        grab = pos[1] - top if top <= pos[1] <= top + bar_h else bar_h / 2
        self.scroll_drag = {"track": tuple(track), "total": total, "visible": visible,
                            "grab": grab, "set": set_scroll}
        self._scrollbar_follow(pos)
        return True

    def _scrollbar_follow(self, pos):
        drag = self.scroll_drag
        _x, y, _w, h = drag["track"]
        bar_h = max(20, h * drag["visible"] / max(1, drag["total"]))
        fraction = (pos[1] - drag["grab"] - y) / max(1.0, h - bar_h)
        drag["set"](round(min(1.0, max(0.0, fraction)) * (drag["total"] - drag["visible"])))

    def _scrollbar_event(self, event) -> bool:
        """Mouse motion / release while a scroll bar is held (True: used)."""
        if getattr(self, "scroll_drag", None) is None:
            return False
        if event.type == pygame.MOUSEMOTION:
            self._scrollbar_follow(event.pos)
            return True
        if event.type == pygame.MOUSEBUTTONUP and event.button == 1:
            self.scroll_drag = None
            return True
        return False

    def _close_block_picker(self, commit):
        target, chosen = self.block_picker_target, self.block_picker_selected
        self.block_picker_open = False
        pygame.key.stop_text_input()
        if self.block_picker_multi:
            self.block_picker_multi = False
            names = list(self.block_picker_checked)
            if not commit:
                self.status = "Block choice cancelled"
                return
            if not names and chosen is not None and target != "find_list":
                names = [chosen]  # Enter on a highlighted row with nothing ticked
            if target == "find_list":
                self._set_find_list(names)
            elif names:
                self._add_replace_blocks(names)
            else:
                self.status = "No blocks ticked"
            return
        if not commit or chosen is None:
            self.status = "Block choice cancelled"
            return
        state = self._picker_chosen_state()
        if target == "brush":  # the panel's block: the mix's first one (the others stay)
            self._set_slot_block("brush", state)
        else:
            self._set_slot_block(target, state,
                                 wildcard=self.block_picker_any if target == "fill" else False)

    def _tick_picker_block(self, block):
        checked = self.block_picker_checked
        if block in checked:
            checked.remove(block)
        else:
            checked.append(block)
        self.status = tr("{} blocks ticked · Enter or OK adds them").format(len(checked))

    def _picker_ticked_rows(self, layout):
        """(rect, block) of the ticked list beside the preview (click: untick)."""
        px, py, pw, ph = layout["preview"]
        top = py + ph + 64
        rows = max(0, int((layout["ok"][1] - 30 - top) // 20))
        return [((px, top + i * 20, pw, 19), block) for i, block in enumerate(self.block_picker_checked[:rows])]

    def _click_block_picker(self, pos):
        layout = self._block_picker_layout()
        if not self._inside(layout["dialog"], pos):
            self._close_block_picker(commit=False)  # a click outside cancels
            return
        if self.block_picker_multi:
            for rect, block in self._picker_ticked_rows(layout):
                if self._inside(rect, pos):
                    self._tick_picker_block(block)
                    return
        if self.block_picker_allow_any and self._inside(layout["any"], pos):
            self.block_picker_any = not self.block_picker_any
            return
        if self._picker_state_click(pos, layout):
            return
        if self._inside(layout["ok"], pos):
            self._close_block_picker(commit=True)
            return
        if self._scrollbar_press(pos, self._block_picker_track(layout), len(self.block_picker_results),
                                 layout["visible"], self.block_picker_scroll, self._set_block_picker_scroll):
            return
        tx, _ty, tw, th = layout["table"]
        rows_top, row_height = layout["rows_top"], layout["row_height"]
        if tx <= pos[0] <= tx + tw and rows_top <= pos[1] < rows_top + layout["visible"] * row_height:
            index = int((pos[1] - rows_top) // row_height) + self.block_picker_scroll
            if index >= len(self.block_picker_results):
                return
            block = self.block_picker_results[index]
            now = pygame.time.get_ticks()
            last_time, last_block = self.block_picker_last_click
            if self.block_picker_multi:
                self._tick_picker_block(block)
                self.block_picker_selected = block
                self.block_picker_last_click = (now, block)
                return
            if block == self.block_picker_selected == last_block and now - last_time < 450:
                self._close_block_picker(commit=True)  # double-click = OK
                return
            self.block_picker_selected = block
            self.block_picker_last_click = (now, block)

    def _draw_block_picker(self):
        layout = self._block_picker_layout()
        left, top, dialog_w, dialog_h = layout["dialog"]
        self._rect(0, 0, *self.size, (0, 0, 0, 120))
        self._rect(left, top, dialog_w, dialog_h, (38, 38, 38, 250), border=(150, 150, 150))
        self._text("Search:", left + 14, top + 17, WHITE, 13)
        sx, sy, sw, sh = layout["search"]
        self._rect(sx, sy, sw, sh, (22, 22, 22), border=YELLOW)
        caret = "|" if pygame.time.get_ticks() // 500 % 2 == 0 else ""
        typed_w, _h = self._text(self.block_picker_query, sx + 8, sy + 6, WHITE, 13, max_width=10 ** 6)
        composing = getattr(self, "block_picker_composing", "")
        if composing:
            # IME text not yet confirmed: underlined, as Windows shows it.
            cx = sx + 8 + (typed_w if self.block_picker_query else 0)
            cw, _h = self._text(composing, cx, sy + 6, (255, 235, 150), 13, max_width=10 ** 6)
            self._rect(cx, sy + 22, cw, 1, (255, 235, 150))
            typed_w = cx + cw - sx - 8
        elif not self.block_picker_query:
            typed_w = 0
        self._text(caret, sx + 8 + typed_w, sy + 6, WHITE, 13)
        if not self.block_picker_query and not composing:
            self._text("Name or old ID (35:14)", sx + 16, sy + 7, (110, 110, 110), 12, max_width=sw - 24)
        self._text(f"{len(self.block_picker_results):,} blocks", sx + sw + 10, sy + 7, MUTED, 11)
        # The old-ID table finished loading while an ID was typed: search again.
        if self.block_picker_legacy_state == "loading" and block_search.legacy_state() != "loading":
            selected = self.block_picker_selected
            self._refresh_block_picker_results()
            if selected in self.block_picker_results and not self.block_picker_legacy:
                self.block_picker_selected = selected

        tx, ty, tw, th = layout["table"]
        rows_top, row_height, visible = layout["rows_top"], layout["row_height"], layout["visible"]
        id_x = tx + tw * 0.52
        self._rect(tx, ty, tw, th, (22, 22, 22), border=(90, 90, 90))
        self._rect(tx, ty, tw, 22, (50, 50, 50))
        self._text("Name", tx + 30, ty + 3, WHITE, 12, True)
        self._text("ID", id_x, ty + 3, WHITE, 12, True)
        for row in range(visible):
            index = self.block_picker_scroll + row
            if index >= len(self.block_picker_results):
                break
            block = self.block_picker_results[index]
            row_y = rows_top + row * row_height
            ticked = self.block_picker_multi and block in self.block_picker_checked
            if block == self.block_picker_selected:
                self._rect(tx + 1, row_y, tw - 10, row_height, (62, 88, 140))
            elif ticked:
                self._rect(tx + 1, row_y, tw - 10, row_height, (60, 60, 34))
            elif index % 2:
                self._rect(tx + 1, row_y, tw - 10, row_height, (30, 30, 30))
            name_x = tx + 30
            if self.block_picker_multi:
                self._rect(tx + 6, row_y + 3, 16, 16, (22, 22, 22), border=(170, 170, 170))
                if ticked:
                    self._check_mark(tx + 6, row_y + 3)
                self._draw_block_icon(block, tx + 28, row_y + 3, 16)
                name_x = tx + 50
            else:
                self._draw_block_icon(block, tx + 6, row_y + 3, 16)
            name_w = id_x - name_x - 8
            id_w = tx + tw - 14 - id_x
            old = self.block_picker_legacy.get(block)
            if old:
                # Found by its pre-1.13 ID: that ID at the end of the row.
                ow, _h = self._text(old, tx + tw - 14, row_y + 3, (255, 210, 120), 12, True, "right")
                id_w -= ow + 8
            if block == self.block_picker_selected:
                # The chosen row's long name and ID slide along to be read whole.
                self._marquee_text(self._block_display_name(block), name_x, row_y + 3, name_w, WHITE, 12,
                                   key="name")
                self._marquee_text(block.partition(":")[2], id_x, row_y + 3, id_w, (200, 200, 200), 12,
                                   key="id")
            else:
                self._text(self._fit_text(self._block_display_name(block), name_w, 12),
                           name_x, row_y + 3, WHITE, 12)
                self._text(self._fit_text(block.partition(":")[2], id_w, 12), id_x, row_y + 3,
                           (200, 200, 200), 12)
        self._draw_scrollbar(self._block_picker_track(layout), len(self.block_picker_results), visible,
                             self.block_picker_scroll)

        px, py, pw, ph = layout["preview"]
        self._rect(px, py, pw, ph, (28, 28, 28), border=(90, 90, 90))
        chosen = self.block_picker_selected
        if chosen:
            shown = self._picker_chosen_state() if not self.block_picker_multi else BlockState(chosen)
            self._draw_block_cube(chosen, px + pw / 2, py + ph / 2, 120, shown.properties)
            name = self._block_display_name(chosen)
            self._marquee_text(name, px, py + ph + 10, pw, WHITE, 14, True, key="preview")
            self._marquee_text(chosen, px, py + ph + 32, pw, MUTED, 11, key="preview_id")
        state_rows = self._picker_state_rows(layout)
        if state_rows:
            sx0, sy0, _sw0, _sh0 = layout["state"]
            self._text("State (click ‹ or ›)", sx0, sy0, YELLOW, 12, True, max_width=pw)
            props = self._picker_props()
            mouse = pygame.mouse.get_pos()
            for (rx, ry, rw, rh), prop, _options in state_rows:
                hot = self._inside((rx, ry, rw, rh), mouse)
                self._rect(rx, ry, rw, rh, (48, 48, 48) if hot else (30, 30, 30), border=(80, 80, 80))
                self._text(self._fit_text(prop, rw * 0.5 - 6, 11), rx + 6, ry + 3, MUTED, 11)
                value = props.get(prop)
                label = value if value is not None else tr("not set")
                self._text("‹", rx + rw * 0.5, ry + 2, WHITE, 12, True)
                self._text(self._fit_text(label, rw * 0.5 - 30, 11), rx + rw * 0.75, ry + 3,
                           WHITE if value is not None else (130, 130, 130), 11, False, "center")
                self._text("›", rx + rw - 12, ry + 2, WHITE, 12, True)
        if self.block_picker_multi:
            rows = self._picker_ticked_rows(layout)
            self._text(tr("Ticked: {}").format(len(self.block_picker_checked)), px, py + ph + 46,
                       YELLOW, 12, True)
            for (rx, ry, rw, _rh), block in rows:
                self._draw_block_icon(block, rx, ry + 1, 16)
                self._text(self._fit_text(self._block_display_name(block), rw - 40, 11), rx + 22, ry + 2, WHITE, 11)
                self._text("×", rx + rw - 6, ry + 1, MUTED, 13, True, "right")
            if len(self.block_picker_checked) > len(rows):
                self._text(tr("+{} more").format(len(self.block_picker_checked) - len(rows)),
                           px, rows[-1][0][1] + 20 if rows else py + ph + 64, MUTED, 11)
        if self.block_picker_allow_any:
            ax, ay, _aw, _ah = layout["any"]
            self._rect(ax, ay + 3, 16, 16, (22, 22, 22), border=(170, 170, 170))
            if self.block_picker_any:
                self._check_mark(ax, ay + 3)
            self._text("Any Subtype", ax + 24, ay + 2, WHITE, 13)
        self._text("Click: tick / untick · Enter = OK" if self.block_picker_multi
                   else "Double-click or Enter = OK · Esc = cancel", px, layout["ok"][1] - 22, MUTED, 11,
                   max_width=pw)
        self._button("OK", layout["ok"], True)

    def _wheel(self, direction):
        if self.paste_drag is not None:
            self._paste_drag_lift(direction)
            return
        pos = pygame.mouse.get_pos()
        if self.brush_adv_open:
            self._wheel_brush_adv(direction, pos)
            return
        if self.line_adv_open:
            self._wheel_line_adv(direction, pos)
            return
        if (self.active_tool in ("brush", "line", "select", "chunk") and self._inside(self._tool_panel_rect(), pos)
                and self._wheel_rows_hit(self.panel_wheel_rows, direction, pos)):
            return  # the wheel over a slider row changes that value
        if self.active_tool == "brush" and self._inside(self._brush_view_rect() or (0, 0, 0, 0), pos):
            # Over the turnable view: the wheel zooms it (the brush keeps its size).
            self.brush_view_zoom = max(0.5, min(4.0, self.brush_view_zoom * (1.15 if direction > 0 else 1 / 1.15)))
            return
        if pygame.key.get_mods() & pygame.KMOD_CTRL and self.active_tool in self.AIR_TOOLS:
            # Ctrl+wheel only ever sets the air distance (never the brush size).
            self._set_air_distance(self.tool_distance + direction)
            return
        if self.active_tool == "brush":
            if self._brush_stamping():
                self.brush_stamp_turn = (self.brush_stamp_turn + (1 if direction > 0 else 3)) % 4
                self.status = f"Stamp turned {self.brush_stamp_turn * 90}°"
            else:
                self._grow_brush(direction)
            return
        if self.selection_world and self.selection_face_candidates:
            faces = self.selection_face_candidates
            try:
                index = faces.index(self.selection_hover_face)
            except ValueError:
                index = 0
            self.selection_hover_face = faces[(index + direction) % len(faces)]
            self.selection_face_lock_pos = pygame.mouse.get_pos()
            axis, side = self.selection_hover_face
            label = ("−X", "+X", "−Y", "+Y", "−Z", "+Z")[axis * 2 + side]
            self.status = f"{label} face selected · left-drag to resize"
            return
        self.tool_distance = max(1, min(128, self.tool_distance + direction))
        self.status = f"Tool distance: {self.tool_distance}"
        if self.active_tool == "paste" and self.paste_schematic is not None and self.camera_locked:
            self.tool_distance = max(1, min(128, int(self._paste_air_distance())))
            self.status = (f"The copy floats {self.tool_distance} blocks in front · "
                           "left click sets it there")

    def _set_camera_lock(self, locked):
        self.camera_locked = locked
        self.right_button_held = locked
        pygame.event.set_grab(locked)
        pygame.mouse.set_visible(not locked)
        pygame.mouse.get_rel()
        if not locked:
            # What a click said meanwhile (a point set in the air...) stays to be read.
            if self.status == getattr(self, "_look_status", None):
                self.status = "Camera control off"
            return
        self.status = "Camera control on — release right mouse to show cursor"
        if self.active_tool == "paste" and getattr(self, "paste_schematic", None) is not None:
            self.status = ("Looking around: the copy follows the reticle (in the air if nothing is near) · "
                           "left click sets it there · wheel: nearer / further")
        self._look_status = self.status

    def _move_camera(self, dt):
        if self.screen != "editor":
            return
        if self.block_picker_open or self.block_field_focus:
            return  # keys are typing into a field
        if self.paste_nudge_held:
            return  # the movement keys nudge the object instead (MCEdit's Nudge)
        keys = pygame.key.get_pressed()
        ctrl_down = bool(pygame.key.get_mods() & pygame.KMOD_CTRL)
        move_keys_allowed = not ctrl_down and not self.suppress_movement_until_s_up
        slow = 0.22 if keys[pygame.K_c] else 1.0
        speed = 36.0 * dt * slow * self.options["move_speed"]
        angle = math.radians(self.yaw)
        if self.top_view:
            forward = (math.sin(angle), 0.0, -math.cos(angle))
        else:
            pitch = math.radians(self.pitch)
            forward = (math.sin(angle) * math.cos(pitch), math.sin(pitch),
                       -math.cos(angle) * math.cos(pitch))
        right = (math.cos(angle), math.sin(angle))
        if move_keys_allowed and keys[pygame.K_w]:
            self.camera_pos[0] += forward[0] * speed
            self.camera_pos[1] += forward[1] * speed
            self.camera_pos[2] += forward[2] * speed
        if move_keys_allowed and keys[pygame.K_s]:
            self.camera_pos[0] -= forward[0] * speed
            self.camera_pos[1] -= forward[1] * speed
            self.camera_pos[2] -= forward[2] * speed
        if move_keys_allowed and keys[pygame.K_d]:
            self.camera_pos[0] += right[0] * speed
            self.camera_pos[2] += right[1] * speed
        if move_keys_allowed and keys[pygame.K_a]:
            self.camera_pos[0] -= right[0] * speed
            self.camera_pos[2] -= right[1] * speed
        if keys[pygame.K_SPACE]:
            self.camera_pos[1] += speed
        if keys[pygame.K_LSHIFT] or keys[pygame.K_RSHIFT]:
            self.camera_pos[1] -= speed
        if self.top_view:
            # In map view, arrows pan along world axes independent of camera yaw.
            if keys[pygame.K_UP]:
                self.camera_pos[2] -= speed
            if keys[pygame.K_DOWN]:
                self.camera_pos[2] += speed
            if keys[pygame.K_LEFT]:
                self.camera_pos[0] -= speed
            if keys[pygame.K_RIGHT]:
                self.camera_pos[0] += speed
        if self.right_button_held and self.selection_creating:
            endpoint = self._current_aimed_block()
            if endpoint is not None:
                self._update_selection_preview(endpoint)

    def _draw(self, force_save_overlay=False):
        glViewport(0, 0, *self.size)
        if self.screen == "home":
            glClearColor(0.0, 0.0, 0.0, 1.0)
        else:
            glClearColor(0.49, 0.64, 0.94, 1.0)
        glClear(GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT)
        if self.screen == "editor":
            self._draw_3d_scene()
        elif self.mesh_pool is not None:
            self.mesh_pool.tick()  # (in the editor: _request_nearby_meshes)
        self._begin_ui()
        if self.screen == "home":
            self._draw_home()
        else:
            if not self.ui_hidden:
                self._draw_editor_ui()
            if self.library is not None:
                self._draw_library()
        if self.block_picker_open:
            self._draw_block_picker()
        if self.progress:
            self._draw_progress_overlay()
        if force_save_overlay or self.save_overlay_until:
            if force_save_overlay or pygame.time.get_ticks() < self.save_overlay_until:
                self._draw_saving_overlay()
            else:
                self.save_overlay_until = 0
                self.save_overlay_title = ""
                self.save_overlay_detail = ""
        self._draw_dialog()
        if self.modal:
            self._draw_modal()
        if self.screenshot_requested:
            self.screenshot_requested = False
            self._save_screenshot()  # before the note below, which is not in the picture
        self._draw_toast()
        pygame.display.flip()
        self._recovery_tick()

    def _draw_3d_scene(self):
        self._collect_meshes()
        width, height = self.size
        glEnable(GL_DEPTH_TEST)
        glMatrixMode(GL_PROJECTION)
        glLoadIdentity()
        glMatrixMode(GL_MODELVIEW)
        glLoadIdentity()
        yaw = math.radians(self.yaw)
        pitch = math.radians(self.pitch)
        fx = math.sin(yaw) * math.cos(pitch)
        fy = math.sin(pitch)
        fz = -math.cos(yaw) * math.cos(pitch)
        px, py, pz = self.camera_pos
        if self.top_view:
            # MCEdit's ChunkViewport: straight down, chunk_view_scale pixels
            # per block, looking from above the build limit so every column
            # shows its top whatever the camera height.
            half_w = 0.5 * width / self.chunk_view_scale
            half_h = 0.5 * height / self.chunk_view_scale
            glMatrixMode(GL_PROJECTION)
            glLoadIdentity()
            glOrtho(-half_w, half_w, -half_h, half_h, 0.1, CHUNK_VIEW_EYE_Y + 128.0)
            glMatrixMode(GL_MODELVIEW)
            glLoadIdentity()
            gluLookAt(px, CHUNK_VIEW_EYE_Y, pz, px, 0.0, pz, 0.0, 0.0, -1.0)
        else:
            glMatrixMode(GL_PROJECTION)
            glLoadIdentity()
            # MCEdit's 4000-block far plane, pushed out for the far terrain.
            gluPerspective(self._fov(), width / float(height), 0.1, far_plane(self._load_radius()))
            glMatrixMode(GL_MODELVIEW)
            glLoadIdentity()
            gluLookAt(px, py, pz, px + fx, py + fy, pz + fz, 0.0, 1.0, 0.0)

        self.scene_projection = glGetDoublev(GL_PROJECTION_MATRIX)
        self.scene_modelview = glGetDoublev(GL_MODELVIEW_MATRIX)
        self.scene_viewport = glGetIntegerv(GL_VIEWPORT)
        # After the matrices: the frustum test must see this frame's camera,
        # or a jump (teleport, Tab) scans with the old view and loads nothing.
        self._request_nearby_meshes()

        glDisable(GL_TEXTURE_2D)
        if self.world is None:
            # The origin grid is the empty-scene floor; with a world open the
            # generated-chunk markers take its place, as in MCEdit.
            glCallList(self.grid_list)
            glCallList(self.preview_list)
        else:
            if self.minecraft_textures.atlas_id is not None:
                glEnable(GL_TEXTURE_2D)
                glEnable(GL_BLEND)
                glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)
                glEnable(GL_ALPHA_TEST)
                glAlphaFunc(GL_GREATER, 0.05)
                glBindTexture(GL_TEXTURE_2D, self.minecraft_textures.atlas_id)
            # MCEdit's callMasterLists: every loaded chunk is drawn, whichever
            # way the camera faces, with one glCallLists. Chunks leave only
            # when they fall outside the view distance.
            # Rebuilt after any add/evict (they reset it) or a bulk clear.
            if self.master_lists is None or len(self.master_lists) != len(self.mesh_cache):
                self.master_lists = np.fromiter(
                    (mesh[0] for mesh in self.mesh_cache.values()),
                    dtype=np.uint32, count=len(self.mesh_cache))
                self.master_water_lists = np.fromiter(
                    (mesh[0] + 1 for mesh in self.mesh_cache.values() if mesh[2]),
                    dtype=np.uint32)
                self.master_glass_lists = np.fromiter(
                    (mesh[0] + 2 for mesh in self.mesh_cache.values() if mesh[3]),
                    dtype=np.uint32)
                self.master_model_lists = np.fromiter(
                    (mesh[0] + 3 for mesh in self.mesh_cache.values() if mesh[4]),
                    dtype=np.uint32)
                self.master_rim_lists = np.fromiter(
                    (mesh[5] for mesh in self.mesh_cache.values() if len(mesh) > 5 and mesh[5]),
                    dtype=np.uint32)
                self.master_version += 1
            if len(self.master_lists):
                # Cube faces: as in MCEdit, a face seen from behind is not
                # drawn, so from inside a hill or a building its hollows show.
                self._cull_back_faces(True)
                glCallLists(self.master_lists)
                self._cull_back_faces(False)
            if len(self.master_model_lists):
                glCallLists(self.master_model_lists)  # stairs, plants...: both sides
            self.visible_chunk_count = len(self.master_lists)
            if self.far_terrain.regions:
                self.far_terrain.draw(self.dimension, self.mesh_cache.keys(), self.master_version)
                if self.minecraft_textures.atlas_id is not None:
                    glEnable(GL_TEXTURE_2D)
            if len(self.master_glass_lists):
                # Glass and ice, after every opaque face so the blocks behind
                # show through (MCEdit's own pass for them). Blended by the
                # texture's alpha; depth is tested but not written, so glass
                # behind glass still shows.
                if self.minecraft_textures.atlas_id is not None:
                    glEnable(GL_TEXTURE_2D)
                    glBindTexture(GL_TEXTURE_2D, self.minecraft_textures.atlas_id)
                glEnable(GL_BLEND)
                glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)
                glDepthMask(GL_FALSE)
                self._cull_back_faces(True)
                glCallLists(self.master_glass_lists)
                self._cull_back_faces(False)
                glDepthMask(GL_TRUE)
            glDisable(GL_TEXTURE_2D)
            glDisable(GL_ALPHA_TEST)
            self._draw_generated_markers()
            if len(self.master_water_lists):
                # Translucent pass: water over everything opaque, blended at a
                # constant opacity so the sea floor and caves show through. It
                # tests depth but does not write it, so water behind water
                # still shows.
                if self.minecraft_textures.atlas_id is not None:
                    glEnable(GL_TEXTURE_2D)
                    glBindTexture(GL_TEXTURE_2D, self.minecraft_textures.atlas_id)
                glEnable(GL_BLEND)
                glBlendColor(0.0, 0.0, 0.0, WATER_OPACITY)
                glBlendFunc(GL_CONSTANT_ALPHA, GL_ONE_MINUS_CONSTANT_ALPHA)
                glDepthMask(GL_FALSE)
                self._cull_back_faces(True)
                glCallLists(self.master_water_lists)
                self._cull_back_faces(False)
                glDepthMask(GL_TRUE)
                glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)
                glDisable(GL_BLEND)
                glDisable(GL_TEXTURE_2D)
            self._draw_mod_rims()
        if self.chunk_view:
            glCallList(self.chunk_list)
        self._draw_selection_3d()
        self._draw_brush_preview()
        self._draw_line_preview()
        self._draw_selection_shape()
        self._draw_air_cursor()
        self._draw_symmetry_planes()
        self._draw_paste_preview()
        self._draw_paste_axes_3d()
        self._draw_scatter_preview()
        self._draw_entities()
        self._draw_players()
        if self.camera_locked and self.world:
            self._draw_center_block_highlight()
        glDisable(GL_DEPTH_TEST)

    def _draw_selection_3d(self):
        bounds = self.selection_preview if self.selection_creating else self.selection_world
        if not bounds:
            return
        low, high = bounds
        x0, y0, z0 = low
        x1, y1, z1 = high[0] + 1, high[1] + 1, high[2] + 1
        # Blocks on the box's surface lie in the same planes as its faces and
        # lines, which flickered (z-fighting): draw the box a hair outside.
        eps = self._selection_inflate(x0, y0, z0, x1, y1, z1)
        inner = (range(x0 + 16, x1, 16), range(y0 + 16, y1, 16), range(z0 + 16, z1, 16))
        x0, y0, z0, x1, y1, z1 = x0 - eps, y0 - eps, z0 - eps, x1 + eps, y1 + eps, z1 + eps
        depth_was_enabled = bool(glIsEnabled(GL_DEPTH_TEST))
        glEnable(GL_DEPTH_TEST)
        glEnable(GL_BLEND)
        glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)
        glDepthMask(GL_FALSE)
        # The Chunk tool's whole-chunk selection is tinted amber, so it is
        # never mistaken for a block selection.
        chunks = self.active_tool == "chunk"
        tint = (1.0, 0.72, 0.22) if chunks else (1.0, 1.0, 1.0)
        glColor4f(*tint, self._selection_alpha(chunks))  # Select / Chunk panel: Box shading
        faces = (
            ((x0,y0,z0),(x1,y0,z0),(x1,y1,z0),(x0,y1,z0)),
            ((x1,y0,z1),(x0,y0,z1),(x0,y1,z1),(x1,y1,z1)),
            ((x0,y0,z1),(x0,y0,z0),(x0,y1,z0),(x0,y1,z1)),
            ((x1,y0,z0),(x1,y0,z1),(x1,y1,z1),(x1,y1,z0)),
            ((x0,y1,z0),(x1,y1,z0),(x1,y1,z1),(x0,y1,z1)),
            ((x0,y0,z1),(x1,y0,z1),(x1,y0,z0),(x0,y0,z0)),
        )
        glBegin(GL_QUADS)
        for face in faces:
            for vertex in face:
                glVertex3f(*vertex)
        glEnd()
        if self.active_tool == "fill" and not self.selection_creating:
            self._draw_fill_marker(low, high, eps * 0.5)
        # Major grid only: one white division per 16 blocks.
        xs = [x0, *inner[0], x1]
        ys = [y0, *inner[1], y1]
        zs = [z0, *inner[2], z1]
        glLineWidth(1.6)
        glColor4f(*tint, 0.88)
        glBegin(GL_LINES)
        for yy in (y0, y1):
            for xx in xs:
                glVertex3f(xx, yy, z0); glVertex3f(xx, yy, z1)
            for zz in zs:
                glVertex3f(x0, yy, zz); glVertex3f(x1, yy, zz)
        for xx in (x0, x1):
            for yy in ys:
                glVertex3f(xx, yy, z0); glVertex3f(xx, yy, z1)
            for zz in zs:
                glVertex3f(xx, y0, zz); glVertex3f(xx, y1, zz)
        for zz in (z0, z1):
            for yy in ys:
                glVertex3f(x0, yy, zz); glVertex3f(x1, yy, zz)
            for xx in xs:
                glVertex3f(xx, y0, zz); glVertex3f(xx, y1, zz)
        glEnd()

        # Hidden surfaces suppress their 16-block grid. Keep only a faint
        # outer silhouette visible through terrain to show the full extent.
        glDisable(GL_DEPTH_TEST)
        glLineWidth(1.4)
        glColor4f(*tint, 0.24)
        glBegin(GL_LINES)
        for xx in (x0, x1):
            for yy in (y0, y1):
                glVertex3f(xx, yy, z0); glVertex3f(xx, yy, z1)
        for xx in (x0, x1):
            for zz in (z0, z1):
                glVertex3f(xx, y0, zz); glVertex3f(xx, y1, zz)
        for yy in (y0, y1):
            for zz in (z0, z1):
                glVertex3f(x0, yy, zz); glVertex3f(x1, yy, zz)
        glEnd()
        glDepthMask(GL_TRUE)

        if self.selection_hover_face and not self.selection_creating:
            self._draw_selection_face_highlight(x0, y0, z0, x1, y1, z1, self.selection_hover_face)
        if self.selection_anchor is not None:
            self._draw_block_marker(self.selection_anchor, (0.20, 0.55, 1.0, 1.0))
        if self.selection_end is not None:
            self._draw_block_marker(self.selection_end, (1.0, 0.88, 0.12, 1.0))
        if depth_was_enabled:
            glEnable(GL_DEPTH_TEST)
        else:
            glDisable(GL_DEPTH_TEST)

    def _selection_inflate(self, x0, y0, z0, x1, y1, z1):
        """How far outside the blocks to draw the selection box: enough for
        the depth buffer to tell them apart at this distance."""
        cx, cy, cz = self.camera_pos
        dx = max(x0 - cx, 0.0, cx - x1)
        dy = max(y0 - cy, 0.0, cy - y1)
        dz = max(z0 - cz, 0.0, cz - z1)
        return 0.008 + 0.0015 * math.sqrt(dx * dx + dy * dy + dz * dz)

    def _draw_fill_marker(self, low, high, inflate=0.0):
        """MCEdit's drawToolMarkers for Fill: the selection drawn as a cube of
        the block it will become (the Replace-with block when replacing), one
        texture per block face, at 35% opacity. Kept in a display list."""
        state = self.replace_block if self.fill_replacing else self.fill_block
        tex = self.minecraft_textures
        if tex.atlas_id is None or state.name in AIR_NAMES or not tex.block_faces.get(state.name):
            return
        key = (low, high, state.name, self.options["selection_opacity"])
        if key != self.fill_marker_key or not self.fill_marker_list:
            if not self.fill_marker_list:
                self.fill_marker_list = glGenLists(1)
            glNewList(self.fill_marker_list, GL_COMPILE)
            self._emit_fill_marker(low, high, state.name)
            glEndList()
            self.fill_marker_key = key
        glEnable(GL_TEXTURE_2D)
        glBindTexture(GL_TEXTURE_2D, tex.atlas_id)
        glEnable(GL_POLYGON_OFFSET_FILL)
        glPolygonOffset(-1.0, -1.0)
        # Grown by ``inflate`` on every side about the box centre, so it does
        # not flicker against the blocks on its surface (the list stays as built).
        x0, y0, z0 = low
        x1, y1, z1 = high[0] + 1, high[1] + 1, high[2] + 1
        centre = ((x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2)
        glPushMatrix()
        glTranslatef(*centre)
        glScalef(*((size + 2 * inflate) / size for size in (x1 - x0, y1 - y0, z1 - z0)))
        glTranslatef(*(-c for c in centre))
        glCallList(self.fill_marker_list)
        glPopMatrix()
        glDisable(GL_POLYGON_OFFSET_FILL)
        glDisable(GL_TEXTURE_2D)

    def _emit_fill_marker(self, low, high, name):
        x0, y0, z0 = low
        x1, y1, z1 = high[0] + 1, high[1] + 1, high[2] + 1
        # (face, origin = image top-left, U = image right, V = image down, U count, V count)
        faces = (
            ("top", (x0, y1, z0), (1, 0, 0), (0, 0, 1), x1 - x0, z1 - z0),
            ("bottom", (x0, y0, z1), (1, 0, 0), (0, 0, -1), x1 - x0, z1 - z0),
            ("north", (x1, y1, z0), (-1, 0, 0), (0, -1, 0), x1 - x0, y1 - y0),
            ("south", (x0, y1, z1), (1, 0, 0), (0, -1, 0), x1 - x0, y1 - y0),
            ("west", (x0, y1, z0), (0, 0, 1), (0, -1, 0), z1 - z0, y1 - y0),
            ("east", (x1, y1, z1), (0, 0, -1), (0, -1, 0), z1 - z0, y1 - y0),
        )

        def cuts(count):
            # One texture per block; very large faces stretch a texture over
            # several blocks so the list stays small.
            step = max(1, math.ceil(count / 96))
            return list(range(0, count, step)) + [count]

        glBegin(GL_QUADS)
        for face, origin, u_axis, v_axis, u_count, v_count in faces:
            icon = self._icon_face(name, face)
            if icon is None:
                continue
            (r0, s0, r1, s1), tint = icon
            # 35% at the default shading (25%), following the Box shading slider.
            glColor4f(*tint, min(0.9, 0.35 * self.options["selection_opacity"] / 25.0))
            us, vs = cuts(u_count), cuts(v_count)
            for a, b in zip(us, us[1:]):
                for c, d in zip(vs, vs[1:]):
                    for (i, j), (tu, tv) in zip(((a, c), (b, c), (b, d), (a, d)),
                                                ((r0, s1), (r1, s1), (r1, s0), (r0, s0))):
                        glTexCoord2f(tu, tv)
                        glVertex3f(origin[0] + u_axis[0] * i + v_axis[0] * j,
                                   origin[1] + u_axis[1] * i + v_axis[1] * j,
                                   origin[2] + u_axis[2] * i + v_axis[2] * j)
        glEnd()

    def _selection_face_vertices(self, bounds, face):
        low, high = bounds
        x0, y0, z0 = low
        x1, y1, z1 = high[0] + 1, high[1] + 1, high[2] + 1
        axis, side = face
        if axis == 0:
            x = x0 if side == 0 else x1
            return ((x,y0,z0),(x,y0,z1),(x,y1,z1),(x,y1,z0))
        if axis == 1:
            y = y0 if side == 0 else y1
            return ((x0,y,z0),(x0,y,z1),(x1,y,z1),(x1,y,z0))
        z = z0 if side == 0 else z1
        return ((x0,y0,z),(x1,y0,z),(x1,y1,z),(x0,y1,z))

    def _draw_selection_face_highlight(self, x0, y0, z0, x1, y1, z1, face):
        vertices = self._selection_face_vertices(((x0,y0,z0),(x1-1,y1-1,z1-1)), face)
        glLineWidth(3.0)
        glColor4f(1.0, 0.42, 0.08, 1.0)
        glBegin(GL_LINE_LOOP)
        for vertex in vertices:
            glVertex3f(*vertex)
        glEnd()

    @staticmethod
    def _draw_block_marker(block, color):
        x, y, z = block
        corners = [(x + dx, y + dy, z + dz)
                   for dx in (0, 1) for dy in (0, 1) for dz in (0, 1)]
        edges = ((0,1),(0,2),(0,4),(1,3),(1,5),(2,3),
                 (2,6),(3,7),(4,5),(4,6),(5,7),(6,7))
        glLineWidth(2.5)
        glColor4f(*color)
        glBegin(GL_LINES)
        for first, second in edges:
            glVertex3f(*corners[first])
            glVertex3f(*corners[second])
        glEnd()

    def _draw_center_block_highlight(self):
        center = (self.size[0] // 2, self.size[1] // 2)
        cache_key = (tuple(round(value, 2) for value in self.camera_pos),
                     round(self.yaw, 2), round(self.pitch, 2), self.top_view,
                     self.dimension, self.edit_revision)
        if cache_key != self.aim_cache_key:
            self.aim_air_block = self._find_air_target(center)
            self.aim_cache_key = cache_key
        block = self.aim_air_block
        if block is None:
            return
        x, y, z = block
        corners = [(x+dx, y+dy, z+dz) for dx in (0,1) for dy in (0,1) for dz in (0,1)]
        edges = ((0,1),(0,2),(0,4),(1,3),(1,5),(2,3),(2,6),(3,7),(4,5),(4,6),(5,7),(6,7))
        glLineWidth(2.0)
        glColor3f(1.0, 1.0, 1.0)
        glBegin(GL_LINES)
        for a, b in edges:
            glVertex3f(*corners[a]); glVertex3f(*corners[b])
        glEnd()

    def _cached_chunk_for_block(self, x, z):
        chunk_x, local_x = divmod(x, 16)
        chunk_z, local_z = divmod(z, 16)
        key = (self.dimension, chunk_x, chunk_z)
        chunk = self._edit_chunks.get(key)
        if chunk is None:
            chunk = self.world.open_chunk(chunk_x, chunk_z, self.dimension)
            if chunk is not None:
                self._edit_chunks[key] = chunk
        return chunk, local_x, local_z

    def _is_air_block(self, block):
        x, y, z = block
        chunk, local_x, local_z = self._cached_chunk_for_block(x, z)
        if chunk is None:
            return True
        return chunk.get_block(local_x, y, local_z).name in (
            "minecraft:air", "minecraft:cave_air", "minecraft:void_air")

    def _find_air_target(self, screen_pos):
        origin, direction = self._screen_ray(screen_pos)
        # Keep the target near the reticle at a stable distance. If the exact
        # 10-block point is occupied, choose the nearest air voxel nearby.
        distances = [10.0]
        for step in range(1, 17):
            delta = step * 0.25
            if 10.0 - delta > 0.25:
                distances.append(10.0 - delta)
            distances.append(10.0 + delta)
        checked = set()
        for distance in distances:
            block = tuple(math.floor(origin[i] + direction[i] * distance) for i in range(3))
            if block in checked:
                continue
            checked.add(block)
            if self._is_air_block(block):
                return block
        # Never substitute a solid hit for an air target. Keeping the exact
        # reticle voxel as a fallback would reintroduce ground-block selection.
        return None

    def _draw_selection_nudge_panel(self):
        width, height = self.size
        x, y = width / 2 - 100, height - 218
        self._rect(x, y, 200, 124, (12, 18, 14, 200), border=(90, 100, 88))
        low, high = self.selection_world
        size_x = high[0] - low[0] + 1
        size_y = high[1] - low[1] + 1
        size_z = high[2] - low[2] + 1
        self._text(f"X{size_x}   Y{size_y}   Z{size_z}", width / 2, y + 6,
                   WHITE, 13, True, "center")
        chunks = self.active_tool == "chunk"
        self._text("Move selection · 1 chunk" if chunks else "Move selection · 1 block",
                   width / 2, y + 24, MUTED, 11, False, "center")
        controls = (("−X", -1, 0, 0), ("+X", 1, 0, 0),
                    ("−Y", 0, -1, 0), ("+Y", 0, 1, 0),
                    ("−Z", 0, 0, -1), ("+Z", 0, 0, 1))
        for index, (label, _dx, dy, _dz) in enumerate(controls):
            col, row = index % 2, index // 2
            # Whole chunks run bottom to top: no Y moves in the Chunk tool.
            self._button(label, (x + 10 + col * 94, y + 44 + row * 25, 84, 23), not (chunks and dy))

    def _click_selection_nudge(self, pos):
        width, height = self.size
        x, y = width / 2 - 100, height - 218
        controls = (("−X", -1, 0, 0), ("+X", 1, 0, 0),
                    ("−Y", 0, -1, 0), ("+Y", 0, 1, 0),
                    ("−Z", 0, 0, -1), ("+Z", 0, 0, 1))
        for index, (label, dx, dy, dz) in enumerate(controls):
            col, row = index % 2, index // 2
            rect = (x + 10 + col * 94, y + 44 + row * 25, 84, 23)
            if self._inside(rect, pos):
                chunks = self.active_tool == "chunk"
                if chunks and dy:
                    return True
                low, high = self.selection_world
                step = 16 if chunks else 1
                delta = (dx * step, dy, dz * step)
                self.selection_world = (
                    tuple(low[axis] + delta[axis] for axis in range(3)),
                    tuple(high[axis] + delta[axis] for axis in range(3)),
                )
                self._update_selection_size()
                self._commit_selection()
                self.status = (f"Selection moved {label} by 1 chunk" if chunks
                               else f"Selection moved {label} by 1 block")
                return True
        return False

    @staticmethod
    def _box_quads(x0, y0, z0, x1, y1, z1):
        return (((x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0)),
                ((x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)),
                ((x0, y0, z0), (x0, y0, z1), (x0, y1, z1), (x0, y1, z0)),
                ((x1, y0, z0), (x1, y0, z1), (x1, y1, z1), (x1, y1, z0)),
                ((x0, y1, z0), (x1, y1, z0), (x1, y1, z1), (x0, y1, z1)),
                ((x0, y0, z0), (x1, y0, z0), (x1, y0, z1), (x0, y0, z1)))

    def _draw_figure_box(self, low, high, fill, outline):
        quads = self._box_quads(*low, *high)
        glColor4f(*fill)
        glBegin(GL_QUADS)
        for quad in quads:
            for vertex in quad:
                glVertex3f(*vertex)
        glEnd()
        glColor4f(*outline)
        for quad in quads:
            glBegin(GL_LINE_LOOP)
            for vertex in quad:
                glVertex3f(*vertex)
            glEnd()

    def _draw_players(self):
        """MCEdit's player markers: a figure standing on each player's place
        (body, head, and a line for the way it faces), and the world spawn
        while the Spawn tool is in use. Seen through blocks, faintly."""
        if self.world is None:
            return
        self._draw_player_models()
        glDisable(GL_TEXTURE_2D)
        glEnable(GL_BLEND)
        glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)
        glDepthMask(GL_FALSE)
        for depth_pass in (False, True):
            # First the hidden parts faintly (no depth test), then the visible ones.
            (glEnable if depth_pass else glDisable)(GL_DEPTH_TEST)
            fade = 1.0 if depth_pass else 0.35
            for name, place in self.player_list:
                if place.dimension != self.dimension:
                    continue
                x, y, z = place.pos
                chosen = name == self.player_selected and self.active_tool == "player"
                edge = (1.0, 0.88, 0.12, fade) if chosen else (1.0, 1.0, 1.0, 0.5 * fade)
                glLineWidth(2.5 if chosen else 1.0)
                if not depth_pass:
                    # Behind blocks: the figure's outline, faintly.
                    self._draw_figure_box((x - 0.3, y, z - 0.3), (x + 0.3, y + 1.8, z + 0.3),
                                          (1.0, 1.0, 1.0, 0.0), edge)
                elif chosen:
                    self._draw_figure_box((x - 0.35, y, z - 0.35), (x + 0.35, y + 1.85, z + 0.35),
                                          (1.0, 0.88, 0.12, 0.0), edge)
                # Where the player looks: from the eyes, along yaw and pitch.
                yaw, pitch = math.radians(place.yaw), math.radians(place.pitch)
                look = (-math.sin(yaw) * math.cos(pitch), -math.sin(pitch), math.cos(yaw) * math.cos(pitch))
                eye = (x, y + self.EYE_HEIGHT, z)
                glLineWidth(2.0)
                glBegin(GL_LINES)
                glColor4f(1.0, 0.3, 0.2, fade)
                glVertex3f(*eye)
                glColor4f(1.0, 0.3, 0.2, 0.0)
                glVertex3f(*(eye[i] + look[i] * 4.0 for i in range(3)))
                glEnd()
            if self.active_tool == "spawn" and self.spawn_place and self.spawn_place.dimension == self.dimension:
                sx, sy, sz = self.spawn_place.pos
                glLineWidth(2.5)
                self._draw_figure_box((sx, sy, sz), (sx + 1, sy + 1, sz + 1),
                                      (0.25, 1.0, 0.45, 0.25 * fade), (0.25, 1.0, 0.45, fade))
                glBegin(GL_LINES)
                glVertex3f(sx + 0.5, sy, sz + 0.5); glVertex3f(sx + 0.5, sy + 3.0, sz + 0.5)
                glEnd()
        glLineWidth(1.0)
        glDepthMask(GL_TRUE)
        glEnable(GL_DEPTH_TEST)

    def _draw_player_models(self):
        """Each player as the game draws one without a skin of their own: the
        default skin chosen from the UUID (textures in the game's jar), the
        head turned up or down by the pitch."""
        from daiku.render import entity_models
        skins = self.__dict__.setdefault("_player_skins", {})
        shown = []
        for name, place in self.player_list:
            if place.dimension != self.dimension:
                continue
            if name not in skins:
                skins[name] = entity_models.default_skin(self.world.players.uuid_ints(name))
            shown.append((skins[name], tuple(place.pos), place.yaw, place.pitch))
        if not shown:
            return
        # The figures change only when a player is moved or turned: their
        # corners are built then and kept, not built again for every frame.
        shown = tuple(shown)
        kept = self.__dict__.get("_player_quads")
        if kept is None or kept[0] != shown:
            groups = {}
            for skin, pos, yaw, pitch in shown:
                groups.setdefault(skin, []).append((pos, yaw, pitch))
            built = []
            for (path, slim), places in groups.items():
                positions = np.array([p[0] for p in places], dtype=np.float64)
                yaws = np.array([p[1] for p in places], dtype=np.float32)
                pitches = np.array([p[2] for p in places], dtype=np.float32)
                parts = entity_models.PLAYER_SLIM if slim else entity_models.PLAYER_WIDE
                xyz, uv = entity_models.model_quads(parts, (64, 64), positions, yaws, pitches, np.ones(len(places)))
                rgba = np.ones((len(xyz), 4), dtype=np.float32)
                rgba[:, :3] *= entity_models.shade(xyz)[:, None]
                built.append((path, np.ascontiguousarray(xyz), np.ascontiguousarray(uv), rgba))
            kept = self._player_quads = (shown, built)
        glEnable(GL_DEPTH_TEST)
        glDepthMask(GL_TRUE)
        glDisable(GL_BLEND)
        glEnable(GL_TEXTURE_2D)
        glEnable(GL_ALPHA_TEST)
        glAlphaFunc(GL_GREATER, 0.1)
        glBindBuffer(GL_ARRAY_BUFFER, 0)
        glEnableClientState(GL_VERTEX_ARRAY)
        glEnableClientState(GL_TEXTURE_COORD_ARRAY)
        glEnableClientState(GL_COLOR_ARRAY)
        for path, xyz, uv, rgba in kept[1]:
            texture = self._entity_texture(path)
            if not texture:
                continue
            glBindTexture(GL_TEXTURE_2D, texture)
            glVertexPointer(3, GL_FLOAT, 0, xyz)
            glTexCoordPointer(2, GL_FLOAT, 0, uv)
            glColorPointer(4, GL_FLOAT, 0, rgba)
            glDrawArrays(GL_QUADS, 0, len(xyz))
        glDisableClientState(GL_TEXTURE_COORD_ARRAY)
        glDisableClientState(GL_COLOR_ARRAY)
        glDisableClientState(GL_VERTEX_ARRAY)
        glDisable(GL_ALPHA_TEST)
        glDisable(GL_TEXTURE_2D)

    def _request_nearby_meshes(self):
        if self.world is None:
            return
        if self.mesh_pool is not None:
            self.mesh_pool.tick()  # stops the extra workers after a while with nothing to read
        self.last_mesh_request = pygame.time.get_ticks()
        radius = self._fine_radius()
        now = pygame.time.get_ticks()
        # MCEdit's loadVisibleChunks: rescan from the camera when it has moved
        # more than 32 blocks on any axis (and then drop chunks outside the
        # view distance), and every 0.5 s while it turns, since loading
        # only picks chunks inside the view frustum.
        scan_key = (radius, self.dimension, self.top_view, self._full_detail_radius())
        view_key = (round(self.yaw, 1), round(self.pitch, 1))
        last_pos = self.mesh_scan_position
        old_key = self.mesh_candidate_cache_key
        travelled = (last_pos is None or old_key is None or scan_key[1] != old_key[1]
                     or any(abs(a - b) > 32.0 for a, b in zip(self.camera_pos, last_pos)))
        # A new radius or a switch between Chunk View and Camera View rescans
        # but is no move: what the map loaded stays drawn in Camera View until
        # the camera travels (MCEdit's Tab back from the overhead map).
        moved = travelled or scan_key != old_key
        turned = view_key != self.mesh_scan_view and now - self.mesh_scan_time >= 500
        if moved or turned:
            if moved:
                self.mesh_scan_position = tuple(self.camera_pos)
            self.mesh_candidate_cache_key = scan_key
            self.mesh_scan_view = view_key
            self.mesh_scan_time = now
            # loadNearbyChunks: spiral out from where the camera is now.
            self.mesh_candidate_iterator = self._chunk_spiral(
                math.floor(self.camera_pos[0] / 16), math.floor(self.camera_pos[2] / 16), radius)
        center_x = math.floor(self.mesh_scan_position[0] / 16)
        center_z = math.floor(self.mesh_scan_position[2] / 16)
        if travelled and not self.top_view:
            # discardChunksOutsideViewDistance; MCEdit skips it in overhead
            # mode, where only the vertex-memory cap evicts (farthest first).
            keep_radius = radius + 1
            for key in tuple(self.mesh_cache):
                if max(abs(key[0] - center_x), abs(key[1] - center_z)) > keep_radius:
                    self._evict_mesh(key)
            for key, future in tuple(self.mesh_jobs.items()):
                distance = max(abs(key[0] - center_x), abs(key[1] - center_z))
                if distance > keep_radius:
                    if future.cancel():
                        del self.mesh_jobs[key]
                        self.mesh_job_revisions.pop(key, None)
                        self.mesh_job_detail.pop(key, None)

        # (Overhead mode draws every chunk at MCEdit's detail level 2, surface:
        # see _mesh_detail.)
        # Keep every worker busy with a short queue behind it, so a rescan
        # (camera turned or moved) reorders work quickly. A block of surface
        # tiles is one job that takes as long as several (see _tile_block).
        workers = self.mesh_pool.workers if self.mesh_pool is not None else 2
        pooled = self.mesh_pool is not None and self.mesh_pool.ready.is_set()
        jobs = {}
        for future in self.mesh_jobs.values():
            job = getattr(future, "job", future)
            jobs[job] = jobs.get(job, 0) + 1
        available = max(0, workers * 3 + 4 - sum(self._job_weight(chunks) for chunks in jobs.values()))
        if not pooled:
            # Until the worker processes are up, meshing runs on threads that
            # share the GIL with the UI: one job at a time keeps frames smooth.
            available = max(0, 1 - len(self.mesh_jobs))
        changed_regions = {(rx, rz) for (dim, rx, rz), region in self.world._regions.items()
                           if dim == self.dimension and region.changed}
        submitted = 0
        for _ in range(len(self.mesh_priority_queue)):
            if submitted >= available:
                break
            key = self.mesh_priority_queue.popleft()
            self.mesh_priority_keys.discard(key)
            distance = max(abs(key[0] - center_x), abs(key[1] - center_z))
            if distance > radius + 4:
                continue
            if key in self.mesh_jobs:
                self.mesh_priority_queue.append(key)
                self.mesh_priority_keys.add(key)
                continue
            if key in self.mesh_cache or key in self.empty_meshes:
                continue
            self._submit_mesh_job(key, self._mesh_detail(distance), changed_regions)
            submitted += 1
        examined = 0
        frustum_planes = self._frustum_planes()
        top_box = None
        if self.top_view:
            # The orthographic map's visible rectangle, from this frame's
            # position and zoom (last frame's matrices may still be the
            # perspective camera's right after Tab), plus the same margin.
            top_box = (self.camera_pos[0], self.camera_pos[2],
                       0.5 * self.size[0] / self.chunk_view_scale + 24.0,
                       0.5 * self.size[1] / self.chunk_view_scale + 24.0)

        def in_sight(chunk_x, chunk_z) -> bool:
            if top_box is not None:
                return (abs(chunk_x * 16 + 8 - top_box[0]) <= top_box[2]
                        and abs(chunk_z * 16 + 8 - top_box[1]) <= top_box[3])
            return self._chunk_in_view(chunk_x, chunk_z, frustum_planes)  # MCEdit workOnChunk: only what the camera can see

        while (self.mesh_candidate_iterator is not None and submitted < available
               and examined < 1024):
            try:
                chunk_x, chunk_z, ring = next(self.mesh_candidate_iterator)
            except StopIteration:
                self.mesh_candidate_iterator = None
                break
            examined += 1
            key = (chunk_x, chunk_z)
            detail = self._mesh_detail(ring)
            # Cheap dictionary checks first: after a rescan most chunks are
            # already loaded. A mesh that holds less than its place now asks
            # for (a surface tile within the view distance) is rebuilt; it
            # stays drawn until the new mesh replaces it.
            shrink = False
            if key in self.mesh_cache:
                held = self.mesh_detail_cache.get(key, DETAIL_FULL)
                # The trial: a full mesh the camera has left behind is made
                # small again (two chunks of slack, so a step back is no work).
                shrink = (held == DETAIL_FULL and detail == DETAIL_OUTSIDE
                          and ring > self.outside_from + 2)
                if not shrink and self._MESH_HOLDS[held] >= self._MESH_HOLDS[detail]:
                    continue
            if key in self.mesh_jobs or key in self.empty_meshes:
                continue
            if not shrink and not in_sight(chunk_x, chunk_z):  # (shrinking, seen or not: it is memory that is given back)
                continue
            if detail == DETAIL_SURFACE and pooled:
                block = self._tile_block(key, center_x, center_z, radius, in_sight)
                self._submit_tiles(block, changed_regions)
                submitted += self._job_weight(len(block))
            else:
                self._submit_mesh_job(key, detail, changed_regions)
                submitted += 1
        if not self.top_view:
            # Region meshes past the surface tiles. Chunk View neither loads
            # nor drops them, so Tab back finds them still there.
            if self.lod_colors is None:
                self.lod_colors = LodColors(*self._lod_args())
            self.far_terrain.update(self.world, self.dimension, self.camera_pos[0],
                                    self.camera_pos[2], self._load_radius(), radius, self.mesh_pool,
                                    self.mesh_executor, changed_regions, self.lod_colors)

    def _texture_args(self) -> tuple:
        textures = self.minecraft_textures
        return (textures.block_faces, textures.regions, textures.white_uv, textures.block_shapes,
                textures.biome_colors, textures.grass_colormap, textures.block_tints,
                textures.foliage_colormap, textures.block_models)

    def _resource_pack_paths(self) -> list:
        pack = self.options.get("resource_pack", "")
        return [pack] if pack else []

    def _use_default_states(self):
        """Blocks are written with their whole state: what is left out (a
        block picked with its state "not set") gets the game's default."""
        from daiku.render.block_models import choose_defaults
        from daiku.world.chunk import set_default_states
        values = getattr(self.minecraft_textures, "block_property_values", None) or {}
        defaults_of = {}

        def fill(state):
            known = values.get(state.name)
            if not known:
                return state
            defaults = defaults_of.get(state.name)
            if defaults is None:
                defaults = defaults_of[state.name] = {key: value for key, value in
                                                      choose_defaults(state.name, known).items()
                                                      if value is not None}
            props = dict(state.properties)
            missing = {key: value for key, value in defaults.items() if key not in props}
            if not missing:
                return state
            props.update(missing)
            return BlockState(state.name, tuple(sorted(props.items())))
        set_default_states(fill)

    def _reload_textures(self):
        """Read the block textures again (a resource pack was chosen or
        removed) and rebuild every chunk mesh with them."""
        self.minecraft_textures.close()
        self.minecraft_textures = MinecraftTextures(BLOCK_CATALOG, self._resource_pack_paths())
        self._use_default_states()
        self.lod_colors = None
        if self.world is not None:
            for future in self.mesh_jobs.values():
                future.cancel()
            for batches in self.mesh_cache.values():
                self._delete_mesh_batches(batches)
            self.far_terrain.clear()
            self.mesh_cache.clear()
            self.mesh_sizes.clear()
            self.mesh_bytes = 0
            self.master_lists = None
            self.mesh_candidate_cache_key = None
            self.mesh_candidate_iterator = None
            self.mesh_priority_queue.clear()
            self.mesh_priority_keys.clear()
            self.empty_meshes.clear()
            self.mesh_detail_cache.clear()
            self.mesh_jobs.clear()
            self.mesh_job_revisions.clear()
            self.mesh_job_detail.clear()
        # Worker processes were started with the old textures' tables.
        if self.mesh_pool is not None:
            self.mesh_pool.shutdown()
            self._start_mesh_pool()
        textures = self.minecraft_textures
        if textures.pack_problems:
            self.status = "Resource pack not used: " + "; ".join(textures.pack_problems)
        elif textures.pack_names:
            self.status = "Resource pack: " + ", ".join(textures.pack_names)
        else:
            self.status = "Resource pack: none (the game's textures)"

    def _start_mesh_pool(self) -> None:
        """Start the mesh workers: for the open world, or (no world open) for
        the one that is opened next (MeshWorkerPool.retarget)."""
        self.mesh_pool = MeshWorkerPool(self.world_path if self.world is not None else "",
                                        self._texture_args(), lod_args=self._lod_args())

    def _lod_args(self) -> tuple:
        """LodColors arguments for the far terrain (see region_lod)."""
        textures = self.minecraft_textures
        return (textures.block_faces, textures.texture_colors, textures.block_tints,
                textures.block_shapes, textures.biome_colors, textures.grass_colormap,
                textures.foliage_colormap)

    def _fine_radius(self) -> int:
        """Chunk radius of the chunk meshes; past it the far terrain takes over."""
        radius = self._load_radius()
        return radius if self.top_view else min(radius, max(SURFACE_LIMIT, self.detail_distance))

    def _full_detail_radius(self) -> int:
        """Chunks drawn in full detail around the camera (none on the map)."""
        return -1 if self.top_view else min(self.detail_distance, self._load_radius())

    # How much each kind of mesh holds: one that holds less than its place asks for is rebuilt.
    _MESH_HOLDS = {DETAIL_SURFACE: 0, DETAIL_OUTSIDE: 1, DETAIL_FULL: 2}

    def _mesh_detail(self, ring: int) -> int:
        """The kind of mesh (chunk_mesh's DETAIL_ levels) for a chunk this many
        chunks from the camera."""
        if ring > self._full_detail_radius():
            return DETAIL_SURFACE
        if self.outside_from is not None and ring > self.outside_from:
            return DETAIL_OUTSIDE  # the trial: see outside_from
        return DETAIL_FULL

    @staticmethod
    def _detail_memory_mb(radius) -> int:
        """Rough memory for a full-detail square of this radius (~0.4 MB a chunk)."""
        side = 2 * radius + 1
        return int(side * side * 0.4 + 100)

    _total_memory_mb = None

    @classmethod
    def _detail_limit(cls) -> int:
        """The largest detail distance this PC's memory allows: its meshes
        may take up to 40% of the installed memory (24 at the least)."""
        if cls._total_memory_mb is None:
            total = 8 * 1024
            try:
                class Status(ctypes.Structure):
                    _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong),
                                ("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong),
                                ("page_total", ctypes.c_ulonglong), ("page_free", ctypes.c_ulonglong),
                                ("virtual_total", ctypes.c_ulonglong), ("virtual_free", ctypes.c_ulonglong),
                                ("extended", ctypes.c_ulonglong)]
                status = Status()
                status.length = ctypes.sizeof(Status)
                if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                    total = status.total // (1024 * 1024)
            except (AttributeError, OSError):
                pass
            cls._total_memory_mb = total
        _low, high = preferences.LIMITS["detail_distance"]
        fits = next((r for r in range(high, 24, -1) if cls._detail_memory_mb(r) <= cls._total_memory_mb * 0.4), 24)
        return max(24, min(high, fits))

    def _mesh_memory_limit(self) -> int:
        """384 MB, or room for the full-detail square (~0.4 MB a chunk) and the
        surface tiles around it, so a large detail distance does not thrash."""
        side = 2 * self.detail_distance + 1
        return max(384 * 1024 * 1024, int((side * side * 0.4 + 100) * 1024 * 1024))

    def _submit_mesh_job(self, key, detail: int, changed_regions: set):
        """Worker processes read region files from disk, so a chunk whose own or
        neighbouring region holds unsaved edits is meshed in-process instead.
        `detail` is one of chunk_mesh's DETAIL_ levels."""
        detail = int(detail)
        chunk_x, chunk_z = key
        if self._meshed_here(key, changed_regions):
            future = self.mesh_executor.submit(self._load_chunk_vertices, self.world, self.dimension,
                                               chunk_x, chunk_z, *self._texture_args(), detail)
        else:
            future = self.mesh_pool.submit(self.dimension, chunk_x, chunk_z, detail)
        self._mesh_job_started(key, future, detail)

    def _meshed_here(self, key, changed_regions: set) -> bool:
        """Whether a chunk's mesh is built in this process (see _submit_mesh_job)."""
        chunk_x, chunk_z = key
        live = any(((chunk_x + dx) >> 5, (chunk_z + dz) >> 5) in changed_regions
                   for dx, dz in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1)))
        return live or self.mesh_pool is None or not self.mesh_pool.ready.is_set()

    def _mesh_job_started(self, key, future, detail: int) -> None:
        self.mesh_jobs[key] = future
        self.mesh_job_revisions[key] = self.mesh_revisions.get(key, 0)
        self.mesh_job_detail[key] = detail

    TILE_BLOCK = 4  # surface tiles are built this many chunks square at a time

    @classmethod
    def _job_weight(cls, chunks: int) -> int:
        """What a mesh job of this many chunks counts for among the jobs handed
        out at a time: a whole block of tiles as three, so that about one of
        them waits behind the workers and a chunk next to the camera, asked
        for when it moves, is not kept waiting by tiles far away."""
        return max(1, (chunks * 3 + cls.TILE_BLOCK ** 2 // 2) // cls.TILE_BLOCK ** 2)

    def _tile_block(self, key, center_x: int, center_z: int, radius: int, in_sight) -> list:
        """The chunks to build surface tiles for along with chunk `key`'s: those
        of its block of TILE_BLOCK x TILE_BLOCK chunks that are to be loaded
        now as well (within `radius` of the scan's centre, tiles there, nothing
        loaded or asked for yet, and in_sight(chunk x, chunk z)). One worker
        builds them as one job, so that the chunks between them are read once
        (see MeshWorkerPool.submit_tiles); the scan passes over them later."""
        size = self.TILE_BLOCK
        first_x, first_z = key[0] // size * size, key[1] // size * size
        block = []
        for chunk_z in range(first_z, first_z + size):
            for chunk_x in range(first_x, first_x + size):
                mate = (chunk_x, chunk_z)
                if mate != key:
                    ring = max(abs(chunk_x - center_x), abs(chunk_z - center_z))
                    if (ring > radius or self._mesh_detail(ring) != DETAIL_SURFACE
                            or mate in self.mesh_cache or mate in self.mesh_jobs or mate in self.empty_meshes
                            or not in_sight(chunk_x, chunk_z)):
                        continue
                block.append(mate)
        return block

    def _submit_tiles(self, keys, changed_regions: set) -> None:
        """Surface tiles for these chunks (see _tile_block) as one job of a
        mesh worker; those with unsaved edits around them one by one, here."""
        pooled = []
        for key in keys:
            if self._meshed_here(key, changed_regions):
                self._submit_mesh_job(key, DETAIL_SURFACE, changed_regions)
            else:
                pooled.append(key)
        if pooled:
            for key, future in zip(pooled, self.mesh_pool.submit_tiles(self.dimension, pooled, DETAIL_SURFACE)):
                self._mesh_job_started(key, future, DETAIL_SURFACE)

    def _frustum_planes(self):
        """Clip planes of last frame's camera as rows (a, b, c, d), normalized."""
        if self.scene_projection is None or self.scene_modelview is None:
            return None
        # glGetDoublev gives column-major arrays, i.e. the transposes; the
        # clip matrix is therefore (MV^T P^T)^T.
        clip = (np.asarray(self.scene_modelview, dtype=np.float64).reshape(4, 4)
                @ np.asarray(self.scene_projection, dtype=np.float64).reshape(4, 4)).T
        planes = np.array((clip[3] + clip[0], clip[3] - clip[0],
                           clip[3] + clip[1], clip[3] - clip[1],
                           clip[3] + clip[2], clip[3] - clip[2]))
        planes /= np.linalg.norm(planes[:, :3], axis=1)[:, None]
        return planes

    @staticmethod
    def _chunk_in_view(chunk_x, chunk_z, planes) -> bool:
        """MCEdit's viewingFrustum.visible1 test: a sphere at the chunk's centre,
        half the build height across, so chunks just off-screen still load."""
        if planes is None:
            return True
        center = (chunk_x * 16 + 8.0, 128.0, chunk_z * 16 + 8.0, 1.0)
        return bool(np.all(planes @ center > -192.0))

    def _load_radius(self) -> int:
        """Chunk radius to scan. Camera view: MCEdit's effectiveViewDistance
        (2x view distance). Chunk view: MCEdit's spiral never stops; only
        frustum-visible chunks load, so scanning stops past the screen edge
        plus a chunk and a half."""
        if self.top_view:
            half_blocks = 0.5 * max(self.size) / self.chunk_view_scale
            return int(math.ceil((half_blocks + 24.0) / 16.0)) + 1
        return self.view_distance * 2

    def _top_view_span(self) -> float:
        """Half-height in blocks of the Chunk View (MCEdit's ChunkViewport:
        an orthographic map at chunk_view_scale pixels per block)."""
        return 0.5 * self.size[1] / self.chunk_view_scale

    def _toggle_chunk_view(self):
        """MCEdit's swapViewports (Tab / "Chunk View" button)."""
        if self.camera_locked:
            self._set_camera_lock(False)
        self.top_view = not self.top_view
        if self.top_view:
            self.status = "Chunk View · right-drag to pan, wheel to zoom"
        else:
            # Coming back, MCEdit lifts the camera clear of the ground below it.
            x, z = math.floor(self.camera_pos[0]), math.floor(self.camera_pos[2])
            ground = self._column_top(x, z)
            if ground is not None:
                self.camera_pos[1] = max(self.camera_pos[1], ground + 2.0)
            self.status = "Camera View"

    def _column_top(self, x, z):
        """Y of the highest non-air block in a column, or None if unloaded/empty."""
        if self.world is None:
            return None
        chunk, local_x, local_z = self._cached_chunk_for_block(x, z)
        if chunk is None or not chunk._sections_by_y:
            return None
        top = (max(chunk._sections_by_y) + 1) * 16 - 1
        bottom = min(chunk._sections_by_y) * 16
        for y in range(top, bottom - 1, -1):
            if chunk.get_block(local_x, y, local_z).name not in (
                    "minecraft:air", "minecraft:cave_air", "minecraft:void_air"):
                return y
        return None

    def _zoom_chunk_view(self, direction, mouse_pos):
        """MCEdit ChunkViewport.zoom: x1.4 per wheel step between 1/16 and 4
        pixels per block, keeping the block under the cursor in place."""
        old = self.chunk_view_scale
        scale = old * 1.4 if direction > 0 else old / 1.4
        scale = min(4.0, max(1.0 / 16.0, scale))
        if scale == old:
            return
        origin, _direction = self._screen_ray(mouse_pos)
        mx, mz = origin[0], origin[2]
        self.chunk_view_scale = scale
        shift = 1.0 - old / scale
        self.camera_pos[0] += (mx - self.camera_pos[0]) * shift
        self.camera_pos[2] += (mz - self.camera_pos[2]) * shift
        self.status = f"Chunk View zoom: {scale:g} px/block"

    # MCEdit's 2..32 in steps of 2, then far terrain distances.
    VIEW_DISTANCES = tuple(range(2, 33, 2)) + (48, 64, 96, 128)

    def _swap_view_distance(self, step=1):
        """MCEdit's swapViewDistance (Ctrl+F): the next distance, wrapping from
        128 back to 2; Ctrl+Shift+F steps back."""
        choices = self.VIEW_DISTANCES
        # From a slider value between two steps, go to the next step that way.
        if step > 0:
            index = next((i - 1 for i, c in enumerate(choices) if c > self.view_distance), len(choices) - 1)
        else:
            index = next((i + 1 for i in range(len(choices) - 1, -1, -1)
                          if choices[i] < self.view_distance), 0)
        self._set_view_setting("view_distance", choices[(index + step) % len(choices)], save=True)

    @staticmethod
    def _chunk_spiral(center_x, center_z, radius):
        """Yield chunk coordinates from the camera outwards without allocating a radius² list."""
        yield center_x, center_z, 0
        for ring in range(1, radius + 1):
            for dx in range(-ring, ring + 1):
                yield center_x + dx, center_z - ring, ring
                yield center_x + dx, center_z + ring, ring
            for dz in range(-ring + 1, ring):
                yield center_x - ring, center_z + dz, ring
                yield center_x + ring, center_z + dz, ring

    @staticmethod
    def _load_chunk_geometry(world, dimension, chunk_x: int, chunk_z: int,
                             block_textures=None, texture_regions=None, white_uv=None,
                             block_shapes=None, biome_colors=None, grass_colormap=None,
                             block_tints=None, foliage_colormap=None, block_models=None,
                             detail=DETAIL_FULL):
        return load_chunk_geometry(world, dimension, chunk_x, chunk_z, block_textures,
                                   texture_regions, white_uv, block_shapes, biome_colors,
                                   grass_colormap, block_tints, foliage_colormap, block_models,
                                   detail)

    @classmethod
    def _load_chunk_vertices(cls, *args):
        """Thread-pool job for chunks with unsaved edits: same output as a worker process."""
        return chunk_vertices(cls._load_chunk_geometry(*args))

    # Display-list compiles run on the UI thread; cap them per frame (MCEdit
    # caps its list rebuilds at 80 chunks per frame) so loading never stalls
    # the camera. Finished jobs over budget wait for the next frame.
    MESH_COMPILE_BUDGET = 0.008  # seconds per frame

    def _collect_meshes(self):
        deadline = time.perf_counter() + self.MESH_COMPILE_BUDGET
        for key, future in tuple(self.mesh_jobs.items()):
            if time.perf_counter() > deadline:
                break
            if not future.done():
                continue
            del self.mesh_jobs[key]
            revision = self.mesh_job_revisions.pop(key, 0)
            detail = self.mesh_job_detail.pop(key, False)
            try:
                vertex_data = future.result()
            except Exception as error:
                self.status = f"Chunk {key[0]},{key[1]} could not be rendered: {error}"
                continue
            if revision != self.mesh_revisions.get(key, 0):
                continue
            if vertex_data is None:
                self._evict_mesh(key)
                self.empty_meshes.add(key)
                continue
            self._evict_mesh(key)  # a full-detail rebuild replaces its surface tile
            vertex_data, ends = vertex_data
            vertex_count = vertex_data.shape[0]
            list_id = self._compile_chunk_list(vertex_data, ends)
            # (lists, vertices, has water, has glass, has models, the list of mod blocks' rims or 0)
            self.mesh_cache[key] = (list_id, vertex_count, ends[2] < ends[3], ends[1] < ends[2],
                                    ends[0] < ends[1], self._compile_mod_rims(vertex_data))
            self.master_lists = None
            self.mesh_sizes[key] = int(vertex_data.nbytes)
            self.mesh_bytes += int(vertex_data.nbytes)
            self.mesh_detail_cache[key] = detail
            self.mesh_cache.move_to_end(key)
            limit = max(self.mesh_memory_limit, self._mesh_memory_limit())
            while self.mesh_bytes > limit or len(self.mesh_cache) > self.mesh_limit:
                center_x = math.floor(self.camera_pos[0] / 16)
                center_z = math.floor(self.camera_pos[2] / 16)
                # The map draws only surfaces, so there the 3-8x larger
                # full-detail meshes left from the camera view go first.
                top = self.top_view
                old_key = max(self.mesh_cache, key=lambda point: (
                    top and not self.mesh_detail_cache.get(point, False),
                    (point[0] - center_x) ** 2 + (point[1] - center_z) ** 2))
                # A full mesh dropped near the middle of the map comes back
                # as a surface tile; the spiral has already passed it.
                requeue = top and not self.mesh_detail_cache.get(old_key, False)
                self._evict_mesh(old_key, requeue=requeue)

    def _evict_mesh(self, key, requeue=False):
        batches = self.mesh_cache.pop(key, None)
        if batches is not None:
            self._delete_mesh_batches(batches)
            self.master_lists = None
        self.mesh_bytes = max(0, self.mesh_bytes - self.mesh_sizes.pop(key, 0))
        self.mesh_detail_cache.pop(key, None)
        if requeue and key not in self.mesh_priority_keys:
            self.mesh_priority_queue.append(key)
            self.mesh_priority_keys.add(key)

    @staticmethod
    def _compile_chunk_list(vertex_data: np.ndarray, ends) -> int:
        """Compile interleaved [xyz uv rgb] float32 quads into four display lists
        from chunk_vertices' runs (ends): list_id the cube faces, list_id + 1
        the water, list_id + 2 the glass and ice, list_id + 3 models and plants.

        Vertex-array pointers are client state, so glDrawArrays copies the
        vertices into the list at compile time; nothing else needs to stay alive.
        """
        base = vertex_data.ctypes.data
        stride = 8 * 4
        glBindBuffer(GL_ARRAY_BUFFER, 0)
        glEnableClientState(GL_VERTEX_ARRAY)
        glEnableClientState(GL_TEXTURE_COORD_ARRAY)
        glEnableClientState(GL_COLOR_ARRAY)
        glVertexPointer(3, GL_FLOAT, stride, ctypes.c_void_p(base))
        glTexCoordPointer(2, GL_FLOAT, stride, ctypes.c_void_p(base + 3 * 4))
        glColorPointer(3, GL_FLOAT, stride, ctypes.c_void_p(base + 5 * 4))
        cubes, models, glass, water = ends
        list_id = glGenLists(4)
        for offset, (first, last) in enumerate(((0, cubes), (glass, water), (models, glass), (cubes, models))):
            glNewList(list_id + offset, GL_COMPILE)
            if last > first:
                glDrawArrays(GL_QUADS, first, last - first)
            glEndList()
        glDisableClientState(GL_COLOR_ARRAY)
        glDisableClientState(GL_TEXTURE_COORD_ARRAY)
        glDisableClientState(GL_VERTEX_ARRAY)
        return list_id

    @staticmethod
    def _delete_mesh_batches(mesh):
        glDeleteLists(mesh[0], 4)
        if len(mesh) > 5 and mesh[5]:
            glDeleteLists(mesh[5], 1)

    # ---- Show > Mod Block Outlines: a thin glowing rim round mod blocks ----

    MOD_RIM = (1.0, 0.9, 0.3)        # light yellow
    MOD_RIM_LIFT = 0.012             # blocks off the face, so the rim does not flicker against it

    def _mod_rim_lines(self, vertex_data):
        """Line segments [x y z] * 2 round every face in a mesh that shows the
        missing texture (a mod's block), or None. The faces are found by their
        place in the atlas, so every kind of mesh has them for nothing."""
        region = self.minecraft_textures.regions.get(MISSING_TEXTURE)
        if region is None or not len(vertex_data):
            return None
        u0, v0, u1, v1 = region
        quads = vertex_data.reshape(-1, 4, 8)
        eps = 1e-5
        inside = ((quads[:, :, 3] > u0 - eps) & (quads[:, :, 3] < u1 + eps)
                  & (quads[:, :, 4] > v0 - eps) & (quads[:, :, 4] < v1 + eps)).all(axis=1)
        if not inside.any():
            return None
        corners = quads[inside][:, :, :3].astype(np.float32)
        normals = np.cross(corners[:, 1] - corners[:, 0], corners[:, 3] - corners[:, 0])
        length = np.linalg.norm(normals, axis=1, keepdims=True)
        normals = normals / np.where(length > 0, length, 1.0)
        # (cube faces are wound clockwise seen from outside: the cross product points inward)
        corners = corners - normals[:, None, :] * self.MOD_RIM_LIFT
        lines = np.stack((corners, np.roll(corners, -1, axis=1)), axis=2)  # (n, 4 edges, 2 ends, 3)
        return np.ascontiguousarray(lines.reshape(-1, 3), dtype=np.float32)

    def _compile_mod_rims(self, vertex_data) -> int:
        lines = self._mod_rim_lines(vertex_data)
        if lines is None:
            return 0
        glBindBuffer(GL_ARRAY_BUFFER, 0)
        glEnableClientState(GL_VERTEX_ARRAY)
        glVertexPointer(3, GL_FLOAT, 0, ctypes.c_void_p(lines.ctypes.data))
        list_id = glGenLists(1)
        glNewList(list_id, GL_COMPILE)
        glDrawArrays(GL_LINES, 0, len(lines))
        glEndList()
        glDisableClientState(GL_VERTEX_ARRAY)
        return list_id

    def _draw_mod_rims(self):
        """A wide faint line under a thin bright one: a soft glow, like the
        rim of a selection."""
        if not self.mod_block_outline or not len(self.master_rim_lists):
            return
        glDisable(GL_TEXTURE_2D)
        glEnable(GL_BLEND)
        glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)
        glEnable(GL_LINE_SMOOTH)
        glDepthMask(GL_FALSE)
        for width, alpha in ((5.0, 0.22), (1.6, 0.85)):
            glLineWidth(width)
            glColor4f(*self.MOD_RIM, alpha)
            glCallLists(self.master_rim_lists)
        glDepthMask(GL_TRUE)
        glDisable(GL_LINE_SMOOTH)
        glLineWidth(1.0)
        glColor4f(1.0, 1.0, 1.0, 1.0)
        glDisable(GL_BLEND)

    def _compile_grid_lists(self):
        if self.grid_list:
            glDeleteLists(self.grid_list, 1)
        if self.chunk_list:
            glDeleteLists(self.chunk_list, 1)
        self.grid_list = glGenLists(1)
        glNewList(self.grid_list, GL_COMPILE)
        self._draw_grid()
        glEndList()
        self.chunk_list = glGenLists(1)
        glNewList(self.chunk_list, GL_COMPILE)
        self._draw_chunk_grid()
        glEndList()

    _marker_reading = None  # (key, [chunks once read]) while the markers' chunks are being read

    def _marker_chunks(self, key):
        """The chunks the dimension holds, for the markers of `key` (see
        _draw_generated_markers); None while they are still being read.

        Every region file's table is read for that (a fifth of a second for
        a thousand regions). While the first chunks of a world just opened
        are on their way it is done on a thread of its own, so the frames
        that are to show them do not wait for it; an edit that adds or
        removes chunks is answered at once, as before."""
        reading = self._marker_reading
        if reading is None or reading[0] != key:
            world, dimension, found = self.world, self.dimension, []

            def read():
                try:
                    found.append(world.chunk_positions(dimension))
                except Exception:
                    found.append(np.zeros((0, 2), dtype=np.int32))
            reading = self._marker_reading = (key, found)
            if not self.mesh_cache and self.mesh_jobs:
                import threading
                threading.Thread(target=read, name="chunk-markers", daemon=True).start()
            else:
                read()
        if not reading[1]:
            return None
        self._marker_reading = None
        return reading[1][0]

    def _draw_generated_markers(self):
        """MCEdit's loadable chunk markers: a floor under every chunk the world
        holds, checkered white at alpha 0x22/0x44 per chunk (its 2x2 floor
        texture at one texel per chunk). Rendered terrain hides it by depth,
        so it marks generated chunks not drawn yet, and how far the world goes."""
        key = (id(self.world), self.dimension, self.generated_marker_version)
        if key != self.generated_marker_key:
            chunks = self._marker_chunks(key)
            if chunks is None:
                return  # being read (a world just opened): the floor comes a few frames later
            if self.generated_marker_list:
                glDeleteLists(self.generated_marker_list, 1)
                self.generated_marker_list = 0
            self.generated_marker_key = key
            self.generated_chunk_count = len(chunks)
            if len(chunks):
                quads = self._chunk_runs(chunks)  # (n, 3): z, x_start, x_end (exclusive)
                y = float(WORLD_HEIGHT.get(self.dimension, (0, 255))[0])
                x0, x1 = quads[:, 1].astype(np.float32), quads[:, 2].astype(np.float32)
                z0 = quads[:, 0].astype(np.float32)
                z1 = z0 + 1.0
                xs = np.stack((x0, x0, x1, x1), axis=1)
                zs = np.stack((z0, z1, z1, z0), axis=1)
                positions = np.stack((xs * 16.0, np.full_like(xs, y), zs * 16.0), axis=2)
                # One texel per chunk on the 2x2 repeating checker texture.
                uvs = np.stack((xs * 0.5, zs * 0.5), axis=2)
                positions = np.ascontiguousarray(positions.reshape(-1, 3), dtype=np.float32)
                uvs = np.ascontiguousarray(uvs.reshape(-1, 2), dtype=np.float32)
                self.generated_marker_list = glGenLists(1)
                glNewList(self.generated_marker_list, GL_COMPILE)
                glEnableClientState(GL_VERTEX_ARRAY)
                glEnableClientState(GL_TEXTURE_COORD_ARRAY)
                glVertexPointer(3, GL_FLOAT, 0, positions)
                glTexCoordPointer(2, GL_FLOAT, 0, uvs)
                glDrawArrays(GL_QUADS, 0, len(positions))
                glDisableClientState(GL_TEXTURE_COORD_ARRAY)
                glDisableClientState(GL_VERTEX_ARRAY)
                glEndList()
        if not self.generated_marker_list:
            return
        if not self.floor_texture:
            # MCEdit's makeFloorTex: white at alpha 0x22 / 0x44, nearest, repeating.
            texels = np.array(((255, 255, 255, 0x22), (255, 255, 255, 0x44),
                               (255, 255, 255, 0x44), (255, 255, 255, 0x22)), dtype=np.uint8)
            self.floor_texture = glGenTextures(1)
            glBindTexture(GL_TEXTURE_2D, self.floor_texture)
            glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_NEAREST)
            glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_NEAREST)
            glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_REPEAT)
            glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_REPEAT)
            glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, 2, 2, 0, GL_RGBA, GL_UNSIGNED_BYTE, texels.tobytes())
        glEnable(GL_TEXTURE_2D)
        glBindTexture(GL_TEXTURE_2D, self.floor_texture)
        glColor4f(1.0, 1.0, 1.0, 1.0)
        glEnable(GL_BLEND)
        glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)
        glEnable(GL_POLYGON_OFFSET_FILL)
        glPolygonOffset(2.0, 2.0)  # DepthOffset.ChunkMarkers: behind coplanar terrain
        glDepthMask(GL_FALSE)
        glCallList(self.generated_marker_list)
        glDepthMask(GL_TRUE)
        glDisable(GL_POLYGON_OFFSET_FILL)
        glDisable(GL_BLEND)
        glDisable(GL_TEXTURE_2D)

    @staticmethod
    def _chunk_runs(chunks):
        """Merge chunks into runs along x per z row (MCEdit merges into squares);
        the checker comes from the texture, so a run needs only one quad."""
        order = np.lexsort((chunks[:, 0], chunks[:, 1]))
        z, x = chunks[order, 1].astype(np.int64), chunks[order, 0].astype(np.int64)
        starts = np.ones(len(x), dtype=bool)
        starts[1:] = (z[1:] != z[:-1]) | (x[1:] != x[:-1] + 1)
        start_index = np.flatnonzero(starts)
        end_index = np.append(start_index[1:], len(x)) - 1
        return np.column_stack((z[start_index], x[start_index], x[end_index] + 1))

    def _draw_grid(self):
        glLineWidth(1.0)
        glColor3f(0.28, 0.39, 0.25)
        glBegin(GL_LINES)
        for i in range(-self.view_distance * 16, self.view_distance * 16 + 1, 16):
            glVertex3f(i, 0.015, -self.view_distance * 16); glVertex3f(i, 0.015, self.view_distance * 16)
            glVertex3f(-self.view_distance * 16, 0.015, i); glVertex3f(self.view_distance * 16, 0.015, i)
        glEnd()

    def _build_preview_terrain(self):
        glBegin(GL_QUADS)
        for x in range(-8, 9):
            for z in range(-8, 9):
                h = 1 + int((math.sin(x * 0.6) + math.cos(z * 0.7) + 2) * 0.55)
                top_color = (0.29 + (x % 3) * 0.025, 0.43 + (z % 3) * 0.02, 0.21)
                for y in range(h):
                    x0, y0, z0 = x, y, z
                    x1, y1, z1 = x + 1, y + 1, z + 1
                    if y == h - 1:
                        glColor3f(*top_color)
                        glVertex3f(x0,y1,z0); glVertex3f(x0,y1,z1); glVertex3f(x1,y1,z1); glVertex3f(x1,y1,z0)
                    shade = 0.8 if (x + z) % 2 else 0.67
                    glColor3f(top_color[0]*shade, top_color[1]*shade, top_color[2]*shade)
                    glVertex3f(x0,y0,z0); glVertex3f(x1,y0,z0); glVertex3f(x1,y1,z0); glVertex3f(x0,y1,z0)
                    glVertex3f(x1,y0,z1); glVertex3f(x0,y0,z1); glVertex3f(x0,y1,z1); glVertex3f(x1,y1,z1)
                    glVertex3f(x0,y0,z1); glVertex3f(x0,y0,z0); glVertex3f(x0,y1,z0); glVertex3f(x0,y1,z1)
                    glVertex3f(x1,y0,z0); glVertex3f(x1,y0,z1); glVertex3f(x1,y1,z1); glVertex3f(x1,y1,z0)
        glEnd()

    def _draw_chunk_grid(self):
        glLineWidth(2.0)
        glColor3f(0.08, 0.08, 0.08)
        glBegin(GL_LINES)
        span = self.view_distance * 16
        for i in range(-span, span + 1, 16):
            glVertex3f(i, 0.04, -span); glVertex3f(i, 0.04, span)
            glVertex3f(-span, 0.04, i); glVertex3f(span, 0.04, i)
        glEnd()

    def _begin_ui(self):
        glMatrixMode(GL_PROJECTION)
        glLoadIdentity()
        glOrtho(0, self.size[0], self.size[1], 0, -1, 1)
        glMatrixMode(GL_MODELVIEW)
        glLoadIdentity()
        glDisable(GL_DEPTH_TEST)
        glEnable(GL_BLEND)
        glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)

    def _rect(self, x, y, w, h, color, border=None, width=1):
        rgba = (*color, 255) if len(color) == 3 else color
        glColor4ub(*rgba)
        glBegin(GL_QUADS)
        glVertex2f(x, y); glVertex2f(x + w, y); glVertex2f(x + w, y + h); glVertex2f(x, y + h)
        glEnd()
        if border:
            glLineWidth(width)
            glColor4ub(*border, 255)
            glBegin(GL_LINE_LOOP)
            glVertex2f(x, y); glVertex2f(x + w, y); glVertex2f(x + w, y + h); glVertex2f(x, y + h)
            glEnd()

    text_right_limit = None  # while a panel is drawn: left-aligned text stops at its right edge

    def _text(self, text, x, y, color=WHITE, size=14, bold=False, align="left", max_width=None):
        text = mask_home(tr(text))  # language; no Windows user name on screen (screenshots)
        if max_width is None and self.text_right_limit is not None and align == "left":
            max_width = self.text_right_limit - x
        if max_width is not None and max_width > 16:
            fitted, fitted_size = self._shrink_text(text, max_width, size, bold)
            if fitted_size != size:
                y += (size - fitted_size) / 2  # keep the line's middle where it was
            text, size = fitted, fitted_size
        texture, tw, th = self._text_texture(text, color, size, bold)
        if align == "center":
            x -= tw / 2
        elif align == "right":
            x -= tw
        # Whole pixels: a texel drawn between pixels is smeared by the linear filter.
        x, y = round(x), round(y)
        glEnable(GL_TEXTURE_2D)
        glBindTexture(GL_TEXTURE_2D, texture)
        glColor4f(1, 1, 1, 1)
        glBegin(GL_QUADS)
        glTexCoord2f(0, 1); glVertex2f(x, y)
        glTexCoord2f(1, 1); glVertex2f(x + tw, y)
        glTexCoord2f(1, 0); glVertex2f(x + tw, y + th)
        glTexCoord2f(0, 0); glVertex2f(x, y + th)
        glEnd()
        glDisable(GL_TEXTURE_2D)
        return tw, th

    def _marquee_text(self, text, x, y, width, color=WHITE, size=14, bold=False, key=None):
        """Text in a box ``width`` wide: when it does not fit, it runs to the
        left in a loop, the start following the end after a gap (a rest at
        the start, then once round). ``key`` restarts the motion when it changes."""
        text = mask_home(tr(text))
        tw = self._text_width(text, size, bold)
        if tw <= width:
            self._text(text, x, y, color, size, bold, max_width=10 ** 6)
            return
        starts = self.__dict__.setdefault("_marquee_start", {})  # key -> (text, start time)
        now = pygame.time.get_ticks() / 1000.0
        if starts.get(key, (None,))[0] != text:
            starts[key] = (text, now)
        gap = max(24, size * 3)  # between the end and the start coming round again
        travel = tw + gap
        glide = travel / 45.0  # 45 px a second
        rest = 1.2
        t = (now - starts[key][1]) % (rest + glide)
        shift = 0.0 if t < rest else (t - rest) / glide * travel
        glPushAttrib(GL_SCISSOR_BIT)
        glEnable(GL_SCISSOR_TEST)
        glScissor(int(x), int(self.size[1] - (y + size + 8)), int(width), int(size + 10))
        self._text(text, x - shift, y, color, size, bold, max_width=10 ** 6)
        if shift > travel - width:  # the start comes in from the right
            self._text(text, x - shift + travel, y, color, size, bold, max_width=10 ** 6)
        glPopAttrib()

    def _shrink_text(self, text, width, size, bold):
        """(text, size) that fits width: the font made up to 2 px smaller
        (not below 9), then cut with "…" if it still does not fit."""
        cache = self.__dict__.setdefault("_shrink_cache", {})
        key = (text, int(width), size, bold)
        found = cache.get(key)
        if found is None:
            found = (text, size)
            if self._text_width(text, size, bold) > width:
                for smaller in range(size - 1, max(8, size - 3), -1):
                    if self._text_width(text, smaller, bold) <= width:
                        found = (text, smaller)
                        break
                else:
                    smaller = max(9, size - 2)
                    found = (self._fit_text(text, width, smaller, bold), smaller)
            if len(cache) > 4000:
                cache.clear()
            cache[key] = found
        return found

    def _fit_text(self, text, width, size=14, bold=False):
        """The text, cut with "…" so it is at most width pixels wide."""
        text = mask_home(tr(text))  # before cutting: a cut path could keep part of the name
        if self._text_width(text, size, bold) <= width:
            return text
        low, high = 0, len(text)
        while low < high:  # longest prefix that fits with the ellipsis
            mid = (low + high + 1) // 2
            if self._text_width(text[:mid] + "…", size, bold) <= width:
                low = mid
            else:
                high = mid - 1
        return text[:low] + "…"

    def _font_for(self, text, size, bold):
        # Segoe UI has no Japanese; imported file names may be Japanese.
        face = "Segoe UI"
        if any("　" <= ch <= "鿿" or "＀" <= ch <= "￯" for ch in text):
            face = "Yu Gothic UI,Meiryo,MS Gothic"
        elif any("←" <= ch <= "⯿" for ch in text):  # tool icons such as ▧ ▣
            face = "Segoe UI Symbol"
        fonts = self.__dict__.setdefault("_fonts", {})
        key = (face, size, bold)
        if key not in fonts:
            font = self._japanese_font(size, bold) if face.startswith("Yu Gothic") else None
            fonts[key] = font or pygame.font.SysFont(face, size, bold=bold)
        return fonts[key]

    @staticmethod
    def _japanese_font(size, bold):
        """Meiryo, by file: SysFont("Yu Gothic UI") resolves to Yu Gothic
        Light, whose thin strokes look faded at 11-13 px. Meiryo is drawn for
        screens and has Segoe UI's height, so mixed lines line up. Its bold is
        a real face (meiryob.ttc), not a smeared regular."""
        folder = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        names = (("meiryob.ttc", "YuGothB.ttc") if bold else ("meiryo.ttc", "YuGothM.ttc"))
        for name in names:
            path = folder / name
            if path.is_file():
                try:
                    return pygame.font.Font(str(path), size)
                except (OSError, pygame.error):
                    continue
        return None

    def _has_glyph(self, font, ch):
        """Whether the font draws ch (not its missing-glyph box)."""
        cache = self.__dict__.setdefault("_glyph_cache", {})
        key = (id(font), ch)
        if key not in cache:
            box = cache.get((id(font), None))
            if box is None:
                box = cache[(id(font), None)] = font.metrics("￿")  # a non-character: the box
            cache[key] = font.metrics(ch) != box
        return cache[key]

    def _text_runs(self, text, size, bold):
        """[(font, piece)]: Japanese text in the Japanese font, with the
        symbols that font lacks (▸ ◀ ▧ ...) taken from Segoe UI Symbol."""
        cache = self.__dict__.setdefault("_runs_cache", {})
        key = (text, size, bold)
        hit = cache.get(key)
        if hit is not None:
            return hit
        main = self._font_for(text, size, bold)
        if not any("　" <= ch <= "鿿" or "＀" <= ch <= "￯" for ch in text):
            result = [(main, text)]
        else:
            symbol = self._font_for("▧", size, bold)
            runs = []
            for ch in text:
                # Only symbols are checked: a kanji such as 中 can measure like the box.
                font = main if not " " <= ch < "　" or self._has_glyph(main, ch) else symbol
                if runs and runs[-1][0] is font:
                    runs[-1][1].append(ch)
                else:
                    runs.append((font, [ch]))
            result = [(font, "".join(chars)) for font, chars in runs]
        if len(cache) > 20000:
            cache.clear()
        cache[key] = result
        return result

    def _text_width(self, text, size=14, bold=False):
        text = mask_home(tr(text))
        return sum(font.size(piece)[0] for font, piece in self._text_runs(text, size, bold))

    def _render_text(self, text, color, size, bold):
        runs = self._text_runs(text, size, bold)
        if len(runs) == 1:
            return runs[0][0].render(text, True, color)
        pieces = [(font, font.render(piece, True, color)) for font, piece in runs]
        ascent = max(font.get_ascent() for font, _ in pieces)
        height = max(ascent - font.get_ascent() + image.get_height() for font, image in pieces)
        surface = pygame.Surface((sum(image.get_width() for _, image in pieces), height), pygame.SRCALPHA)
        x = 0
        for font, image in pieces:
            surface.blit(image, (x, ascent - font.get_ascent()))
            x += image.get_width()
        return surface

    def _text_texture(self, text, color, size, bold):
        key = (text, color, size, bold)
        if key not in self.textures:
            surface = self._render_text(text, color, size, bold)
            texture = glGenTextures(1)
            glBindTexture(GL_TEXTURE_2D, texture)
            glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR)
            glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR)
            data = pygame.image.tostring(surface, "RGBA", True)
            glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, surface.get_width(), surface.get_height(),
                         0, GL_RGBA, GL_UNSIGNED_BYTE, data)
            self.textures[key] = (texture, surface.get_width(), surface.get_height())
        return self.textures[key]

    def _button(self, text, rect, accent=False, center=True, color=None):
        x, y, w, h = rect
        self._rect(x, y, w, h, BUTTON, border=(70, 70, 70))
        self._text(text, x + (w / 2 if center else 10), y + (h - 15) / 2,
                   color or (YELLOW if accent else WHITE), 15, True, "center" if center else "left",
                   max_width=w - (10 if center else 16))

    def _home_recent_rects(self):
        """The main menu's recently opened worlds, in fixed slots 1 to 5."""
        w, h = self.size
        x, top = w * 0.29 + 105 - 170, h * 0.555 + 22
        return [((x, top + i * 44, 340, 40), entry) for i, entry in enumerate(self.recent_worlds[:5])]

    @staticmethod
    def _recent_forget_rect(row):
        """The × at the right of a recent world's row: takes it off the list."""
        rx, ry, rw, rh = row
        return (rx + rw - 26, ry + (rh - 22) / 2, 22, 22)

    HOME_LINKS = (("github", "GitHub", "https://github.com/x64mc/daiku-editor"),
                  ("kofi", "Support on Ko-fi", "https://ko-fi.com/x64mc"))

    def _home_rects(self):
        """Every main menu button, centred on its column (shared by drawing and clicks)."""
        w, h = self.size
        left = w * 0.29 + 105   # the centre of the FILE column (and the recent worlds)
        right = w * 0.64 + 95   # the centre of the FOLDERS column

        def centred(cx, y, width):
            return (cx - width / 2, y, width, 38)

        rects = {"open": centred(left, h * 0.43, 210), "quick": centred(left, h * 0.49, 170),
                 "screenshots": centred(right, h * 0.43, 190), "schematics": centred(right, h * 0.43 + 44, 190)}
        for i, key in enumerate(("controls", "options", "about", "quit")):
            rects[key] = centred(right, h * (0.55 + i * 0.052), 165)
        # Small links under the footer line: the project page and the donation page.
        widths = [self._text_width(label, 12) for _key, label, _url in self.HOME_LINKS]
        gap = 28
        x = w / 2 - (sum(widths) + gap * (len(widths) - 1)) / 2
        for (key, _label, _url), width in zip(self.HOME_LINKS, widths):
            rects[key] = (x, h * 0.925, width, 18)
            x += width + gap
        return rects

    def _home_folder_rects(self):
        """Main menu buttons that open the screenshots / schematics folders."""
        rects = self._home_rects()
        return {"screenshots": rects["screenshots"], "schematics": rects["schematics"]}

    def _open_home_link(self, key):
        url = next(url for k, _label, url in self.HOME_LINKS if k == key)
        import webbrowser
        try:
            webbrowser.open(url)
            self.status = f"Opened {url}"
        except (OSError, webbrowser.Error):
            self._show_error("Could not open the browser", url)

    def _open_folder_of(self, which):
        """Open the screenshots or schematics folder (the ones set in Options)
        in Explorer. The screenshots folder is made if it does not exist yet."""
        from daiku import reports
        if which == "screenshots":
            folder = reports.screenshot_directory(self.options.get("screenshot_folder", ""))
            try:
                folder.mkdir(parents=True, exist_ok=True)
            except OSError as problem:
                self._show_error("Screenshots folder", f"{folder}\n\n{problem}")
                return
        else:
            folder = self._configured_schematic_folder()
        self._open_in_explorer(folder)
        self.status = f"Opened {folder}"

    @staticmethod
    def _open_in_explorer(folder):
        try:
            os.startfile(str(folder))
        except (OSError, AttributeError):
            pass

    def _open_recent_world(self, entry):
        path = Path(entry["path"])
        if not (path / "level.dat").is_file():
            self._show_error("World not found", f"{path}\n\nThe world was moved or deleted.")
            return
        self._load_world(path)

    def _draw_home(self):
        w, h = self.size
        self._text("DAIKU EDITOR", w / 2, h * 0.24, YELLOW, 32, True, "center")
        self._text("Minecraft Java Edition 1.6 – 1.21.11", w / 2, h * 0.295, MUTED, 15, False, "center")
        menu = self._home_rects()
        for key, heading in (("open", "FILE"), ("screenshots", "FOLDERS")):
            x, _y, width, _h = menu[key]
            self._text(heading, x + width / 2, h * 0.405, MUTED, 12, True, "center")
        self._button("Open World…", menu["open"], True)
        self._button("Quick Load", menu["quick"])
        self._button("Screenshots…", menu["screenshots"])
        self._button("Schematics…", menu["schematics"])
        for key, label in (("controls", "Controls"), ("options", "Options"), ("about", "About"), ("quit", "Quit")):
            self._button(label, menu[key])
        mouse = pygame.mouse.get_pos()
        for key, label, _url in self.HOME_LINKS:
            x, y, width, height = menu[key]
            hover = self._inside(menu[key], mouse)
            colour = (200, 220, 255) if hover else (125, 160, 205)
            self._text(label, x, y, colour, 12)
            self._rect(x, y + height - 2, width, 1, colour)
        rows = self._home_recent_rects()
        if rows:
            first = rows[0][0]
            self._text("RECENT WORLDS", first[0] + first[2] / 2, first[1] - 22, MUTED, 12, True, "center")
        latest = last_opened(self.recent_worlds)
        for slot, ((rx, ry, rw, rh), entry) in enumerate(rows, 1):
            exists = (Path(entry["path"]) / "level.dat").is_file()
            self._rect(rx, ry, rw, rh, BUTTON, border=(70, 70, 70))
            # The slot number: a world keeps its place however often it is opened.
            self._rect(rx, ry, 26, rh, (52, 52, 52))
            self._text(str(slot), rx + 13, ry + rh / 2 - 9, YELLOW, 15, True, "center")
            name = entry["name"] if len(entry["name"]) <= 30 else entry["name"][:29] + "…"
            self._text(name, rx + 34, ry + 4, WHITE if exists else MUTED, 14, True, max_width=rw - 34 - 110)
            forget = self._recent_forget_rect((rx, ry, rw, rh))
            over = self._inside(forget, mouse)
            if over:
                self._text("Remove from list", forget[0] - 6, ry + 6, (255, 160, 120), 10, False, "right")
            elif entry is latest:
                self._text("last opened", forget[0] - 6, ry + 6, (150, 200, 120), 10, False, "right")
            self._rect(*forget, (110, 55, 50) if over else (58, 58, 58), border=(90, 90, 90))
            self._text("×", forget[0] + forget[2] / 2, forget[1] + 2, WHITE if over else MUTED, 15, True, "center")
            where = mask_home(entry["path"] if exists else "(not found) " + entry["path"])
            if len(where) > 44:
                where = "…" + where[-43:]
            self._text(where, rx + 34, ry + 23, MUTED, 10, max_width=rw - 34 - 32)
        hints = ("Ctrl+O  Open world", "Ctrl+S  Save", "Ctrl+W  Close world",
                 "Ctrl+Z/Y  Undo / Redo", "W/A/S/D  Move in facing direction",
                 "Space / Shift  Up / down", "Hold right mouse  Look", "F2  Screenshot")
        for i, line in enumerate(hints):
            self._text(line, w - 18, 48 + i * 20, WHITE, 12, False, "right")
        self._text("Unsaved edits stay in the editor until Ctrl+S. Ctrl+W closes the world.",
                   w / 2, h * 0.89, (110, 110, 110), 12, False, "center")

    def _draw_editor_ui(self):
        w, h = self.size
        self._rect(0, 0, w, 42, BAR)
        bar = self._top_bar_rects()
        self._button("Menu", bar["menu"], True)
        self._button(f"{tr(self.dimension)} ▾", bar["dimension"], True)
        self._button(f"View: {self.view_distance}", bar["view"], True)
        self._button("Show ▾", bar["show"], True)
        self._button("3D View" if self.top_view else "Map View", bar["chunk_view"], True)
        self._button("Undo", bar["undo"], True, color=None if self.undo_stack else MUTED)
        self._button("Redo", bar["redo"], True, color=None if self.redo_stack else MUTED)
        if self.air_aim:
            self._button(f"Air: {self.tool_distance} (Q)", bar["air"], True, color=(110, 225, 255))
        else:
            self._button("Air: Off (Q)", bar["air"], True, color=MUTED)
        self._button(f"Sym: {SYMMETRY_LABELS[self.symmetry]} ▾", bar["sym"], True,
                     color=(255, 140, 225) if self.symmetry else MUTED)
        unsaved = self._has_unsaved_changes()
        if bar["save"][0] - 140 > bar["sym"][0] + bar["sym"][2]:  # narrow windows: the Save button tells
            self._text("Unsaved changes" if unsaved else "All saved", bar["save"][0] - 10, 13,
                       (255, 135, 80) if unsaved else (120, 205, 135), 13, True, "right")
        self._button("Save", bar["save"], unsaved)
        self._button("World Info…", bar["world_info"], True)
        self._button("Waypoints…", bar["waypoints"], True)
        self._button("Help  F1", bar["help"], True)

        # Camera hints in the upper-right (Options can hide them).
        hints = ["Right mouse: look · W A S D: fly", "Space / Shift: up / down · C: slow",
                 "Tab: map view · F1: all keys", "F2: screenshot · F3: hide UI"]
        if self.top_view:
            hints = ["Right-drag to pan · wheel to zoom", "W A S D or arrows to move",
                     "Left: two clicks or drag to select", "Tab: 3D view · F1: all keys"]
        if not self.options.get("show_hints", True):
            hints = ["F1: keys"]
        for i, line in enumerate(hints):
            self._text(line, w - 12, 52 + i * 20, WHITE, 12, False, "right")
        if self.top_view:
            self._rect(w / 2 - 110, 54, 220, 28, (0, 0, 0, 165))
            self._text(f"CHUNK VIEW  ·  {self.chunk_view_scale:.3g} px/block", w / 2, 61,
                       YELLOW, 13, True, "center")
        if self.world_path:
            ix = self._info_bar_x()
            self._rect(ix, 50, 380, 32, (0, 0, 0, 170))
            self._text(f"{self.world.name} · DataVersion {self.world.data_version} · {self.dimension}",
                       ix + 10, 59, WHITE, 12)

        self._draw_block_info()
        self._draw_entity_labels()
        self._draw_paste_axes_2d()
        self._draw_line_axes_2d()
        self._draw_scatter_labels()
        if self.active_tool in ("select", "copy", "clone") + PANEL_TOOLS:
            self._draw_tool_panel()
        if self.selection_world:
            self._draw_selection_nudge_panel()
        self._draw_copy_panel()
        mouse = pygame.mouse.get_pos()
        hovered = None
        current = TOOL_TILE.get(self.active_tool, self.active_tool)
        for i, ((key, glyph, label), rect) in enumerate(zip(TOOLS, self._tool_tile_rects())):
            x, y, tile_w, tile_h = rect
            active = key == current
            over = self._inside(rect, mouse) and not self.camera_locked
            if over:
                hovered = (key, rect, i)
            if not active and self._tool_blocked(key):
                # Cannot be used as things are (Fill without a selection): dark.
                self._rect(x, y, tile_w, tile_h, (22, 22, 22), (58, 58, 58), 1)
                for text, ty, size in ((glyph, 6, 22), (label, 37, 12)):
                    self._text(text, x + tile_w / 2, y + ty, self.TILE_OFF, size, True, "center")
                self._text(str(i + 1), x + 6, y + 4, self.TILE_OFF, 10)
                continue
            self._rect(x, y, tile_w, tile_h, (58, 58, 46) if active else ((52, 52, 52) if over else (36, 36, 36)),
                       YELLOW if active else ((170, 170, 170) if over else (95, 95, 95)), 3 if active else 1)
            self._text(str(i + 1), x + 6, y + 4, MUTED, 10)
            self._text(glyph, x + tile_w / 2, y + 6, YELLOW if active else WHITE, 22, True, "center")
            self._text(label, x + tile_w / 2, y + 37, YELLOW if active else WHITE, 12, True, "center")
        if hovered and self.dialog is None and not self.block_picker_open:
            key, (x, y, tile_w, _th), index = hovered
            tip = f"{TOOL_NAMES[key]}  ({index + 1})  ·  {self._tool_blocked(key) or TOOL_TIPS[key]}"
            tip_w = self._text_width(tip, 12) + 20
            tx = max(6, min(w - tip_w - 6, x + tile_w / 2 - tip_w / 2))
            self._rect(tx, y - 34, tip_w, 26, (10, 10, 10, 235), border=(130, 130, 130))
            self._text(tip, tx + 10, y - 29, WHITE, 12)
        self._rect(0, h - 22, w, 22, (12, 12, 12))
        self._text(self.status, 10, h - 18, WHITE, 11)
        if self.active_tool == "chunk" and self.selection_world:
            low, high = self.selection_world
            chunks_x = (high[0] >> 4) - (low[0] >> 4) + 1
            chunks_z = (high[2] >> 4) - (low[2] >> 4) + 1
            self._text(tr("Chunk selection: {} × {} chunks").format(chunks_x, chunks_z),
                       w - 10, h - 18, (255, 190, 80), 11, True, "right")
        else:
            self._text(self.selection_size, w - 10, h - 18, WHITE, 11, False, "right")
        if self.show_fps:
            # Measured twice a second, so the number can be read.
            now = pygame.time.get_ticks()
            if now - self.fps_shown[1] > 500:
                self.fps_shown = (self.clock.get_fps(), now)
            limit = int(self.options.get("fps_limit", 60))
            cap = self._frame_rate_cap()
            note = (tr("idle") if cap and cap < (limit or 10 ** 6) else
                    tr("limit {}").format(limit) if limit else tr("no limit"))
            self._rect(w - 170, h - 40, 166, 20, (20, 20, 20, 200))
            self._text(f"{self.fps_shown[0]:.0f} FPS ({note})", w - 10, h - 37, YELLOW, 12, True, "right")
        if self.view_menu_open:
            self._draw_view_menu()
        if self.sym_menu_open:
            self._draw_sym_menu()
        if self.brush_adv_open:
            self._draw_brush_adv()
        if self.line_adv_open:
            self._draw_line_adv()
        if self.show_menu_open:
            x, y, mw, _ = self._show_item_rect(0)
            self._rect(x - 4, y - 4, mw + 8, len(self.SHOW_ITEMS) * 30 + 8, (24, 24, 24, 235),
                       border=(90, 90, 90))
            for i, (attr, label) in enumerate(self.SHOW_ITEMS):
                rx, ry, rw, rh = self._show_item_rect(i)
                on = getattr(self, attr)
                self._rect(rx + 6, ry + 7, 14, 14, (30, 30, 30), border=(170, 170, 170))
                if on:
                    self._text("✓", rx + 8, ry + 5, YELLOW, 14, True)
                self._text(label, rx + 30, ry + 7, WHITE, 13)

    # ---- View panel: view distance and detail distance sliders ----

    VIEW_SLIDERS = (("view_distance", "View distance: {} chunks",
                     "Far terrain is drawn past {} chunks"),
                    ("detail_distance", "Full detail: {} chunks",
                     "Surface only past this; uses more memory"))

    def _view_menu_rect(self):
        return (self._top_bar_rects()["view"][0], 46, 330, 168)

    def _view_slider_track(self, index):
        x, y, w, _h = self._view_menu_rect()
        return (x + 16, y + 38 + index * 70, w - 32, 20)

    def _view_slider_value(self, key, mouse_x):
        low, high = preferences.LIMITS[key]
        x, _y, w, _h = self._view_slider_track([k for k, _l, _n in self.VIEW_SLIDERS].index(key))
        return int(round(low + (high - low) * min(1.0, max(0.0, (mouse_x - x) / w))))

    def _set_view_setting(self, key, value, save=False):
        """Change the view or detail distance (chunks); the next scan picks it up."""
        low, high = preferences.LIMITS[key]
        if key == "detail_distance":
            high = self._detail_limit()
        value = max(low, min(high, int(value)))
        if getattr(self, key) != value:
            setattr(self, key, value)
            self.options[key] = value
            if key == "view_distance":
                self._compile_grid_lists()
        self.status = (f"View distance: {self.view_distance}" if key == "view_distance"
                       else f"Full detail: {self.detail_distance} chunks")
        if save:
            preferences.save_options(self.options)

    def _click_view_menu(self, pos) -> bool:
        """A click while the View panel is open; True if it was used."""
        if not self._inside(self._view_menu_rect(), pos):
            self.view_menu_open = False  # like the Show menu, the closing click does nothing else
            return True
        for index, (key, _label, _note) in enumerate(self.VIEW_SLIDERS):
            x, y, w, h = self._view_slider_track(index)
            if self._inside((x - 8, y - 4, w + 16, h + 8), pos):
                self.view_slider_drag = key
                self._set_view_setting(key, self._view_slider_value(key, pos[0]))
        return True

    def _draw_view_menu(self):
        x, y, w, h = self._view_menu_rect()
        self._rect(x, y, w, h, (24, 24, 24, 240), border=(90, 90, 90))
        for index, (key, label, note) in enumerate(self.VIEW_SLIDERS):
            tx, ty, tw, th = self._view_slider_track(index)
            low, high = preferences.LIMITS[key]
            value = getattr(self, key)
            self._text(tr(label).format(value), tx, ty - 24, WHITE, 13, True)
            mid = ty + th / 2
            filled = tw * (value - low) / (high - low)
            self._rect(tx, mid - 3, tw, 6, (22, 22, 22), border=(110, 110, 110))
            self._rect(tx, mid - 3, filled, 6, LINK)
            self._rect(tx + filled - 5, ty + 1, 10, th - 2,
                       YELLOW if self.view_slider_drag == key else (215, 215, 215), border=(50, 50, 50))
            if key == "view_distance":
                text = tr(note).format(self._fine_radius()) if self._load_radius() > self._fine_radius() \
                    else tr("Twice this many chunks are loaded around the camera")
            else:
                text, color = tr(note), MUTED
                if value > 24:
                    text = tr("About {:,} MB of memory").format(self._detail_memory_mb(value))
                    color = (255, 190, 80)
                if self._detail_limit() < high:
                    # The part of the track this PC's memory does not allow.
                    cut = tw * (self._detail_limit() - low) / (high - low)
                    self._rect(tx + cut, mid - 3, tw - cut, 6, (70, 40, 40))
                    text += "  " + tr("(max {} on this PC)").format(self._detail_limit())
                self._text(text, tx, ty + th + 4, color if value > 24 else MUTED, 11)
                continue
            self._text(text, tx, ty + th + 4, MUTED, 11)
        self._text(tr("Ctrl+F / Ctrl+Shift+F: view distance"), x + 16, y + h - 20, MUTED, 11)

    SHOW_ITEMS = (("chunk_view", "Chunk Borders"), ("show_entities", "Entities"),
                  ("show_entity_outlines", "Entity Outlines"), ("show_block_info", "Block Info"),
                  ("hide_back_faces", "Hide Back Faces"), ("mod_block_outline", "Mod Block Outlines"),
                  ("show_fps", "Frame Rate (FPS)"))

    def _show_item_rect(self, index):
        x = self._top_bar_rects()["show"][0]
        return (x + 4, 48 + index * 30, 190, 28)

    def _top_bar_rects(self):
        w = self.size[0]
        return {"menu": (4, 4, 64, 34), "dimension": (74, 4, 130, 34), "view": (210, 4, 84, 34),
                "show": (300, 4, 80, 34), "chunk_view": (386, 4, 110, 34),
                "undo": (502, 4, 66, 34), "redo": (572, 4, 66, 34), "air": (644, 4, 120, 34),
                "sym": (770, 4, 110, 34),
                "save": (w - 470, 4, 80, 34), "world_info": (w - 382, 4, 130, 34),
                "waypoints": (w - 244, 4, 130, 34), "help": (w - 106, 4, 98, 34)}

    def _tool_tile_rects(self):
        w, h = self.size
        tile_w, tile_h, gap = 96, 62, 6
        start_x = (w - (len(TOOLS) * tile_w + (len(TOOLS) - 1) * gap)) / 2
        return [(start_x + i * (tile_w + gap), h - 86, tile_w, tile_h) for i in range(len(TOOLS))]

    def _info_bar_x(self):
        """Left edge of the world-name and block-info bars: beside a tool
        panel tall enough to reach them, so they are never hidden."""
        if self.active_tool in ("select", "copy", "clone") + PANEL_TOOLS:
            x, y, w, _h = self._tool_panel_rect()
            if y < 132:
                return x + w + 8
        return 8

    def _tool_panel_rect(self):
        """The tool panel, at the middle of the left edge (between the top bar
        and the tool row)."""
        if self.active_tool == "fill":
            height = self._fill_rows()["end"] if self.fill_replacing else 244
        elif self.active_tool == "biome":
            height = self._biome_panel_height()
        elif self.active_tool == "chunk":
            height = 340
        elif self.active_tool == "line":
            height = self._line_panel_height()
        elif self.active_tool == "paste":
            height = (((612 if self.paste_clone_origin is not None else 578) + 28 + 18
                       + (126 - 72 if self.paste_free_on else 0)) if self.paste_schematic else 236)
        elif self.active_tool == "player":
            height = 352
        elif self.active_tool == "spawn":
            height = 176
        elif self.active_tool == "filter":
            height = self._filter_panel_height()
        elif self.active_tool == "brush":
            height = self._brush_panel_height()
        elif self.active_tool == "select":
            height = 42 + len(self.SELECT_ACTIONS) * 34 + 100 + self._select_shape_rows()
        else:
            height = 312
        if self._air_row_shown():
            height += self.AIR_ROW + (self.SHADE_ROW if self._shade_key() else 0)
        top, bottom = 50, self.size[1] - 92
        y = max(top, top + (bottom - top - height) / 2)
        return (8, int(y), 300, height)

    # The Select panel: the everyday actions, and the rest behind More (Select
    # Chunks is on the Chunk tool).
    SELECT_MAIN = ("Deselect", "Delete Blocks", "Copy", "Cut", "Paste", "Clone", "Export", "More ▾")
    SELECT_MORE = ("Hollow", "Delete Entities", "Analyze", "Edit NBT…", "Edit Block…")
    SELECT_KEYS = {"Delete Blocks": "Del", "Copy": "Ctrl+C", "Cut": "Ctrl+X", "Paste": "Ctrl+V",
                   "Clone": "Ctrl+D", "Export": "Ctrl+E", "Edit Block…": "E"}
    # Buttons that work without a selection.
    SELECT_ANYTIME = ("Paste", "Edit Block…", "More ▾", "Less ▴")

    @property
    def SELECT_ACTIONS(self):
        """The Select panel's buttons, top to bottom (More opens the rest below it)."""
        if not getattr(self, "select_more_open", False):
            return self.SELECT_MAIN
        return self.SELECT_MAIN[:-1] + ("Less ▴",) + self.SELECT_MORE

    def _toggle_select_more(self):
        self.select_more_open = not getattr(self, "select_more_open", False)
        self.status = ("More: Hollow, Delete Entities, Analyze, Edit NBT, Edit Block" if self.select_more_open
                       else "Fewer buttons")

    def _select_action(self, name):
        {"Deselect": self._deselect, "More ▾": self._toggle_select_more, "Less ▴": self._toggle_select_more,
         "Delete Blocks": lambda: self._fill_selection(BlockState("minecraft:air")),
         "Hollow": self._hollow_selection,
         "Delete Entities": self._delete_entities, "Copy": self._copy_selection, "Cut": self._cut_selection,
         "Paste": self._start_paste, "Clone": self._clone_selection, "Export": self._export_selection,
         "Analyze": self._analyze_selection, "Edit NBT…": self._edit_nbt_in_selection,
         "Edit Block…": lambda: self._arm_click("edit")}[name]()

    def _deselect(self):
        self._set_selection(None)
        self.selection_polygon = []
        self._commit_selection()
        self.status = "Selection cleared · Ctrl+Z brings it back"

    def _select_button_rect(self, index):
        x, y, _w, _h = self._tool_panel_rect()
        return (x + 12, y + 42 + index * 34, 165, 29)

    # ---- the selection's shape (WorldEdit's //sel cuboid / ellipsoid / cyl / poly) ----

    PART_LABELS = {"all": "All", "walls": "Walls", "faces": "Faces", "edges": "Edges"}

    def _set_fill_part(self, part):
        self.fill_part = part
        self.status = {"all": "Fill / Replace the whole selection",
                       "walls": "Only the walls (the sides, open at the top and bottom), like //walls",
                       "faces": "Only the outside faces (a hollow shell), like //faces",
                       "edges": "Only the edges of the box (a frame)"}[part]

    SHAPE_LABELS = {"box": "Box", "ellipsoid": "Ellipsoid", "cylinder": "Cylinder", "polygon": "Polygon"}

    def _select_shape_rows(self):
        return 64 if self.selection_shape == "polygon" else 34

    def _select_shape_controls(self):
        """[(rect, action, label, active)] of the Select panel's shape rows."""
        x, y, _w, _h = self._tool_panel_rect()
        top = y + 42 + len(self.SELECT_ACTIONS) * 34 + 2
        controls = [((x + 12 + i * 70, top, 66, 25), (lambda s=shape: self._set_selection_shape(s)),
                     self.SHAPE_LABELS[shape], self.selection_shape == shape)
                    for i, shape in enumerate(regions.SHAPES)]
        if self.selection_shape == "polygon":
            controls += [((x + 150, top + 31, 32, 24), lambda: self._set_polygon_height(-1), "−", False),
                         ((x + 186, top + 31, 32, 24), lambda: self._set_polygon_height(1), "+", False),
                         ((x + 224, top + 31, 64, 24), self._clear_polygon, "Clear", False)]
        return controls

    def _draw_selection_shape(self):
        """The shape inside a non-box selection: rings of the ellipsoid or
        cylinder, the polygon's prism and corners."""
        if self.selection_shape == "box" or self.top_view and self.selection_shape != "polygon":
            return
        box = self.selection_world or self.selection_preview
        if box is None and not self.selection_polygon:
            return
        glDisable(GL_TEXTURE_2D)
        glDisable(GL_DEPTH_TEST)
        glLineWidth(2.0)
        glColor3f(0.45, 0.95, 1.0)

        def strip(points, closed=True):
            glBegin(GL_LINE_LOOP if closed else GL_LINE_STRIP)
            for point in points:
                glVertex3f(*point)
            glEnd()
        if self.selection_shape == "polygon":
            points = self.selection_polygon
            if points:
                y0 = min(p[1] for p in points)
                y1 = y0 + self.selection_polygon_height
                for y in (y0, y1):
                    strip([(p[0] + 0.5, y, p[2] + 0.5) for p in points], closed=len(points) >= 3)
                glBegin(GL_LINES)
                for p in points:
                    glVertex3f(p[0] + 0.5, y0, p[2] + 0.5); glVertex3f(p[0] + 0.5, y1, p[2] + 0.5)
                glEnd()
                glColor3f(1.0, 1.0, 0.3)
                for p in points:
                    self._draw_box_outline(p, (p[0] + 1, p[1] + 1, p[2] + 1))
        elif box is not None:
            low, high = box
            c = [(low[i] + high[i] + 1) / 2.0 for i in range(3)]
            r = [(high[i] - low[i] + 1) / 2.0 for i in range(3)]
            steps = [k * math.tau / 64 for k in range(64)]
            if self.selection_shape == "cylinder":
                for y in (low[1], c[1], high[1] + 1):
                    strip([(c[0] + math.cos(a) * r[0], y, c[2] + math.sin(a) * r[2]) for a in steps])
                glBegin(GL_LINES)
                for sx, sz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    glVertex3f(c[0] + sx * r[0], low[1], c[2] + sz * r[2])
                    glVertex3f(c[0] + sx * r[0], high[1] + 1, c[2] + sz * r[2])
                glEnd()
            else:
                for t in (-0.7, 0.0, 0.7):  # three rings of latitude
                    k = math.sqrt(1 - t * t)
                    strip([(c[0] + math.cos(a) * r[0] * k, c[1] + t * r[1], c[2] + math.sin(a) * r[2] * k)
                           for a in steps])
                strip([(c[0] + math.cos(a) * r[0], c[1] + math.sin(a) * r[1], c[2]) for a in steps])
                strip([(c[0], c[1] + math.sin(a) * r[1], c[2] + math.cos(a) * r[2]) for a in steps])
        glLineWidth(1.0)
        glEnable(GL_DEPTH_TEST)

    def _draw_box_outline(self, low, high):
        x0, y0, z0 = low
        x1, y1, z1 = high
        corners = [(x, y, z) for x in (x0, x1) for y in (y0, y1) for z in (z0, z1)]
        glBegin(GL_LINES)
        for a, b in ((0, 1), (0, 2), (0, 4), (1, 3), (1, 5), (2, 3), (2, 6), (3, 7), (4, 5), (4, 6), (5, 7), (6, 7)):
            glVertex3f(*corners[a]); glVertex3f(*corners[b])
        glEnd()

    def _set_selection_shape(self, shape):
        self.selection_shape = shape
        if shape == "polygon":
            self.selection_polygon = []
            self.status = "Polygon: click the corners one by one (on the map too); the panel sets the height"
        else:
            self.status = {"box": "Box selection",
                           "ellipsoid": "Ellipsoid selection: the ball (or egg) that fits the box",
                           "cylinder": "Cylinder selection: the upright cylinder that fits the box"}[shape]

    def _add_polygon_point(self, pos):
        point = self._pick_select_point(pos)
        if point is None:
            self.status = "No block hit at this position"
            return
        if not self.selection_polygon:
            self.selection_polygon_height = 1
        self.selection_polygon.append(tuple(int(v) for v in point))
        self._update_polygon_box()
        self.status = (f"Polygon: {len(self.selection_polygon)} corners · click more, "
                       f"Height in the panel · Fill / Copy... use the shape")

    def _update_polygon_box(self):
        points = self.selection_polygon
        if not points:
            self._set_selection(None)
            self._commit_selection()
            return
        bottom = min(p[1] for p in points)
        top = max(max(p[1] for p in points), bottom + self.selection_polygon_height - 1)
        self.selection_polygon_height = top - bottom + 1
        self._set_selection(((min(p[0] for p in points), bottom, min(p[2] for p in points)),
                             (max(p[0] for p in points), top, max(p[2] for p in points))))
        self._commit_selection()

    def _set_polygon_height(self, step):
        if not self.selection_polygon:
            self.status = "Click the polygon's corners first"
            return
        points = self.selection_polygon
        least = max(p[1] for p in points) - min(p[1] for p in points) + 1
        self.selection_polygon_height = max(least, min(384, self.selection_polygon_height + step))
        self._update_polygon_box()
        self.status = f"Polygon height: {self.selection_polygon_height} blocks"

    def _clear_polygon(self):
        self.selection_polygon = []
        self._update_polygon_box()
        self.status = "Polygon cleared: click the corners again"

    def _selection_inside(self, part="all"):
        """inside(xs, ys, zs) for edits of the selection (None: the whole box)."""
        if not self.selection_world:
            return None
        if self.selection_shape == "box" and part == "all":
            return None
        low, high = self.selection_world
        inside = regions.shape_inside(self.selection_shape, low, high, self.selection_polygon)
        return regions.part_inside(inside, part)

    def _hollow_selection(self):
        """WorldEdit's //hollow: empty the inside of the selection's shape,
        keeping a shell one block thick."""
        if not self.selection_world:
            self.status = "Select a region first"
            return
        low, high = self.selection_world
        inside = regions.shape_inside(self.selection_shape, low, high, self.selection_polygon)
        air = BlockState("minecraft:air")
        self._box_edit(lambda _block: air, "Hollow", inside=regions.core_inside(inside, 1))

    def _mask_copy(self, schematic):
        """A copy of a shaped selection: blocks outside the shape become air."""
        inside = self._selection_inside()
        if schematic is None or inside is None:
            return schematic
        schematic.blocks = regions.mask_schematic(schematic, inside, 0)
        schematic.block_entities = [(pos, tag) for pos, tag in schematic.block_entities
                                    if schematic.blocks[pos[1], pos[2], pos[0]] != 0]
        return schematic

    def _draw_tool_panel(self):
        """The tool panel; no line of its text runs past its right edge (long
        translations get a slightly smaller font, then "…")."""
        x, _y, width, _h = self._tool_panel_rect()
        self.text_right_limit = x + width - 6
        try:
            self._draw_tool_panel_body()
        finally:
            self.text_right_limit = None

    def _draw_tool_panel_body(self):
        x, y, width, height = self._tool_panel_rect()
        self._rect(x, y, width, height, (14, 20, 14, 215), border=(80, 80, 80))
        label = TOOL_NAMES[self.active_tool]
        if self.active_tool == "paste" and self.paste_clone_origin is not None:
            label = "Clone"
        if self.active_tool != "fill":  # Fill draws its own title: a Fill / Replace switch
            self._text(label, x + 12, y + 10, YELLOW, 15, True)
        if self.active_tool == "select":
            has = bool(self.selection_world)
            for i, name in enumerate(self.SELECT_ACTIONS):
                rect = self._select_button_rect(i)
                usable = has or name in self.SELECT_ANYTIME
                armed = name == "Edit Block…" and self.pick_armed == "edit"
                extra = name in self.SELECT_MORE
                if extra:  # the More buttons sit a little in, under More
                    rect = (rect[0] + 10, rect[1], rect[2] - 10, rect[3])
                self._button("Click a block…" if armed else name, rect, (i == 0 and has) or armed,
                             color=None if usable else MUTED)
                key = self.SELECT_KEYS.get(name)
                if key:
                    self._text(key, rect[0] + rect[2] + 10, rect[1] + 7, MUTED, 11)
            for rect, _action, text, active in self._select_shape_controls():
                self._small_button(text, rect, active)
            if self.selection_shape == "polygon":
                shape_top = y + 42 + len(self.SELECT_ACTIONS) * 34 + 2
                self._text(tr("{} corners · height {}").format(len(self.selection_polygon),
                                                               self.selection_polygon_height),
                           x + 12, shape_top + 36, WHITE, 12)
            top = y + 42 + len(self.SELECT_ACTIONS) * 34 + 8 + self._select_shape_rows()
            tips = (("Click a block, then another: a box", "Drag a face of the box to resize it",
                     "Right mouse + click: start in the air") if not has else
                    ("Drag a face of the box to resize it", "Wheel: switch between overlapping faces",
                     "±X ±Y ±Z at the bottom move the box"))
            for i, line in enumerate(tips):
                self._text(line, x + 12, top + i * 18, MUTED, 11)
        elif self.active_tool in ("fill", "paste", "player", "spawn", "filter", "biome", "chunk", "line"):
            for _rect, _action, draw in self._tool_panel_controls():
                draw()
        elif self.active_tool == "brush":
            for _rect, _action, draw in self._tool_panel_controls():
                draw()
        else:
            self._text("Select an area, then choose a destination.", x + 12, y + 50, WHITE, 12)
            self._button("Apply", (x + 12, y + 88, 160, 30), True)
        for _rect, _action, draw in self._air_row_controls():
            draw()

    # ---- Fill / Brush panel: pattern and mask fields, brush settings ----

    def _mode_tab(self, text, rect, active):
        """The Fill panel's big Fill / Replace tabs."""
        x, y, w, h = rect
        hot = not active and self._inside(rect, pygame.mouse.get_pos())
        self._rect(x, y, w, h, (70, 70, 40) if active else ((50, 50, 50) if hot else BUTTON),
                   border=YELLOW if active else ((130, 130, 130) if hot else (80, 80, 80)))
        self._text(text, x + w / 2, y + (h - 17) / 2, YELLOW if active else WHITE, 15, True, "center",
                   max_width=w - 10)

    def _small_button(self, text, rect, active=False):
        x, y, w, h = rect
        self._rect(x, y, w, h, (70, 70, 40) if active else BUTTON,
                   border=YELLOW if active else (80, 80, 80))
        self._text(text, x + w / 2, y + (h - 15) / 2 + 1, YELLOW if active else WHITE, 12,
                   active, "center", max_width=w - 6)

    def _text_field(self, field, rect, placeholder):
        x, y, w, h = rect
        focused = self.block_field_focus == field
        self._rect(x, y, w, h, (28, 28, 28), border=YELLOW if focused else (110, 110, 110))
        value = getattr(self, field)
        shown = value + ("|" if focused and pygame.time.get_ticks() // 500 % 2 == 0 else "")
        if value or focused:
            # Show the end of long text, where typing happens.
            self._text(shown[-40:] if len(shown) > 40 else shown, x + 6, y + 5, WHITE, 12)
        else:
            self._text(placeholder, x + 6, y + 5, MUTED, 12)

    def _tool_panel_controls(self):
        """(rect, action, draw) for each control of the Fill/Brush panel; action
        is a field name to focus or a callable. Drawing and clicks share it."""
        x, y, _w, _h = self._tool_panel_rect()
        controls = []

        def field(name, rect, placeholder):
            controls.append((rect, name, lambda: self._text_field(name, rect, placeholder)))

        def button(text, rect, action, active=False, big=False, color=None):
            draw = ((lambda: self._button(text, rect, True, color=color)) if big
                    else (lambda: self._small_button(text, rect, active)))
            controls.append((rect, action, draw))

        def label(text, ty):
            controls.append(((0, 0, 0, 0), None, lambda: self._text(text, x + 12, ty, WHITE, 12)))

        if self.active_tool in TOOL_TABS:
            # Players and the world spawn share one tool, filters and biomes
            # another: two tabs each.
            for i, (tool, text) in enumerate(TOOL_TABS[self.active_tool]):
                button(text, (x + 150 + i * 70, y + 7, 66, 22), (lambda t=tool: self._set_tool(t)),
                       active=self.active_tool == tool)

        if self.active_tool == "player":
            # MCEdit's PlayerPositionPanel: the player list, Move, Align to
            # Camera, Goto and Goto View.
            for i, (name, place) in enumerate(self.player_list[:5]):
                rect = (x + 12, y + 36 + i * 28, 276, 26)
                text = self._player_label(name) + ("" if place.dimension == "Overworld" else f" · {place.dimension}")
                button(text, rect, (lambda n=name: setattr(self, "player_selected", n)),
                       active=name == self.player_selected)
            if not self.player_list:
                label("No players in this world yet", y + 40)
            elif len(self.player_list) > 5:
                label(f"+{len(self.player_list) - 5} more (click a figure to choose)", y + 178)
            place = dict(self.player_list).get(self.player_selected)
            if place is not None:
                px, py, pz = place.pos
                info = (f"Pos  {px:.1f}, {py:.1f}, {pz:.1f}",
                        f"{place.dimension} · yaw {place.yaw:.0f}° · pitch {place.pitch:.0f}°")
                for i, line in enumerate(info):
                    controls.append(((0, 0, 0, 0), None,
                                     lambda t=line, ty=y + 196 + i * 18, c=YELLOW if i == 0 else MUTED:
                                     self._text(t, x + 12, ty, c, 12)))
            button("Move: click a block" if self.player_moving else "Move", (x + 12, y + 236, 134, 30),
                   self._player_move_button, active=self.player_moving)
            button("Align to Camera", (x + 154, y + 236, 134, 30), self._player_to_camera)
            button("Goto", (x + 12, y + 272, 134, 30), self._goto_player)
            button("Goto View", (x + 154, y + 272, 134, 30), lambda: self._goto_player(view=True))
            for i, line in enumerate(("Click a figure to choose · Esc cancels Move",
                                      "Ctrl+Z undo · Ctrl+S writes level.dat / playerdata")):
                controls.append(((0, 0, 0, 0), None,
                                 lambda t=line, ty=y + 312 + i * 18: self._text(t, x + 12, ty, MUTED, 11)))
            return controls

        if self.active_tool == "filter":
            return self._filter_tool_controls(x, y, button, label, controls)

        if self.active_tool == "biome":
            return self._biome_tool_controls(x, y, button, label, field, controls)
        if self.active_tool == "chunk":
            return self._chunk_tool_controls(x, y, button, label, controls)
        if self.active_tool == "line":
            return self._line_tool_controls(x, y, button, label, field, controls)

        if self.active_tool == "spawn":
            # MCEdit's Spawn tool: a click in the world moves the spawn point.
            spawn = self.spawn_place
            if spawn is not None:
                sx, sy, sz = spawn.pos
                label(f"Spawn  {sx}, {sy}, {sz}  ({spawn.dimension})", y + 40)
            button("Goto Spawn", (x + 12, y + 70, 134, 30),
                   lambda: spawn and self._goto_place(PlayerPlace(
                       (spawn.pos[0] + 0.5, spawn.pos[1], spawn.pos[2] + 0.5), 0.0, 0.0, spawn.dimension), False))
            button("Spawn to Camera", (x + 154, y + 70, 134, 30), self._spawn_to_camera)
            for i, line in enumerate(("Click a block: the spawn moves onto it",
                                      "Ctrl+Z undo · Ctrl+S writes level.dat")):
                controls.append(((0, 0, 0, 0), None,
                                 lambda t=line, ty=y + 116 + i * 18: self._text(t, x + 12, ty, MUTED, 11)))
            return controls

        if self.active_tool == "paste" and self.paste_schematic is None:
            # Nothing picked up yet: the three ways to get something to place.
            label("What do you want to place?", y + 38)
            button("Clone Selection   Ctrl+D", (x + 12, y + 62, 276, 34), self._clone_selection, big=True,
                   color=WHITE if self.selection_world else MUTED)
            button("Paste Last Copy   Ctrl+V", (x + 12, y + 104, 276, 34), self._start_paste, big=True,
                   color=WHITE if self.copy_stack else MUTED)
            button("Import a File…   Ctrl+I", (x + 12, y + 146, 276, 34), self._open_library, big=True,
                   color=WHITE)
            for i, line in enumerate(("Copies (Ctrl+C) are listed on the right:", "click one to place it")):
                controls.append(((0, 0, 0, 0), None,
                                 lambda t=line, ty=y + 192 + i * 16: self._text(t, x + 12, ty, MUTED, 11)))
            return controls

        if self.active_tool == "paste":
            # MCEdit's clone/import panel: Rotate / Roll / Flip / Mirror, nudge,
            # Copy Air / Copy Water, and the confirm button.
            schematic = self.paste_schematic
            if schematic is not None:
                width, height, length = schematic.size
                number = next((i + 1 for i, s in enumerate(self.copy_stack) if s is self.paste_source), 0)
                which = f"#{number} · " if number else ""
                label(f"{which}{width}W × {length}L × {height}H · {schematic.volume:,} blocks", y + 36)
            where = (f"Placed at {self.paste_dest[0]}, {self.paste_dest[1]}, {self.paste_dest[2]}"
                     if self.paste_dest else "Click in the world to place it")
            controls.append(((0, 0, 0, 0), None,
                             lambda: self._text(where, x + 12, y + 56, YELLOW if self.paste_dest else MUTED, 11)))
            # Each turn names its axis; hovering shows the axis and the way it
            # turns on the object itself (red X, green Y, blue Z).
            self.paste_axis_rects = {}

            def turn_button(text, hint, kind, rect, color):
                self.paste_axis_rects[kind] = rect

                def draw():
                    rx, ry, rw, rh = rect
                    hover = self._inside(rect, pygame.mouse.get_pos())
                    self._rect(rx, ry, rw, rh, (62, 62, 62) if hover else BUTTON,
                               border=color if hover else (70, 70, 70))
                    self._text(text, rx + rw / 2, ry + 3, color, 14, True, "center")
                    self._text(hint, rx + rw / 2, ry + 20, MUTED, 10, False, "center")
                controls.append((rect, lambda: self._transform_paste(kind), draw))
            for i, (text, hint, kind, color) in enumerate((
                    ("Turn  Y", "up axis · E", "rotate", (150, 235, 150)),
                    ("Roll  X", "E-W axis · R", "roll", (255, 150, 150)),
                    ("Roll  Z", "N-S axis · T", "roll_z", (150, 185, 255)))):
                turn_button(text, hint, kind, (x + 12 + i * 93, y + 76, 89, 34), color)
            turn_button("Flip", "upside down · F", "flip", (x + 12, y + 114, 134, 34), WHITE)
            turn_button("Mirror", "left ↔ right on screen · G", "mirror", (x + 154, y + 114, 134, 34), WHITE)
            # Advanced: any angle around Y, for buildings along a slanted road.
            free_box = (x + 12, y + 154, 276, 22)
            controls.append((free_box, self._toggle_free_angle,
                             lambda: self._draw_checkbox("Any angle (advanced)", free_box, self.paste_free_on)))
            y2 = y + 28
            if self.paste_free_on:
                # Which angle the buttons change: Y turns, X and Z tilt.
                for i, axis in enumerate(self.FREE_AXES):
                    mark = " •" if self._free_value(axis) else ""
                    button(axis.upper() + mark, (x + 12 + i * 30, y + 180, 28, 26),
                           (lambda a=axis: self._set_free_axis(a)), active=self.paste_free_axis == axis)
                controls.append(((0, 0, 0, 0), None,
                                 lambda: self._text(f"{self._signed_angle(self._free_value()):g}°", x + 162,
                                                    y + 185, YELLOW, 14, True, "right")))
                button("−", (x + 166, y + 180, 36, 26), lambda: self._step_free_angle(-1))
                button("+", (x + 206, y + 180, 36, 26), lambda: self._step_free_angle(1))
                button("0°", (x + 246, y + 180, 42, 26), lambda: self._set_free_angle(0))
                # Two ways to pick: plain degrees, or a ratio (blocks along :
                # across) that makes evenly repeating steps.
                for i, angle in enumerate((15, 22.5, 30, 45, 60, 75)):
                    button(f"{angle:g}°", (x + 12 + i * 46, y + 212, 42, 24),
                           (lambda a=angle: self._set_free_angle(a)), active=self._free_value() == angle)
                controls.append(((0, 0, 0, 0), None,
                                 lambda: self._text("Ratio", x + 12, y + 246, (150, 200, 255), 12, True)))
                for i, (along, across) in enumerate(self.FREE_RATIOS):
                    button(f"{along}:{across}", (x + 58 + i * 46, y + 242, 42, 24),
                           (lambda a=along, c=across: self._set_free_ratio(a, c)),
                           active=self._ratio_matches(self._free_value(), along, across))
                # Line the copy up with a road: click two points on it.
                button("Align to 2 points…" if self.paste_align is None else "Click on the road… (Esc)",
                       (x + 12, y + 272, 170, 26), self._start_align, active=self.paste_align is not None)
                slope = (x + 190, y + 274, 98, 22)
                controls.append((slope, lambda: setattr(self, "paste_align_slope", not self.paste_align_slope),
                                 lambda: self._draw_checkbox("Slope", slope, self.paste_align_slope)))
                y2 = y + 154
            # MCEdit's NudgeButton: hold it and use W/A/S/D/Space/Shift.
            nudge_text = ("Nudge: W A S D / Space / Shift" if self.paste_nudge_held
                          else "Nudge  (hold + W A S D / Space / Shift)")
            button(nudge_text, (x + 12, y2 + 156, 276, 26),
                   lambda: setattr(self, "paste_nudge_held", True), active=self.paste_nudge_held)
            for i, (text, axis, step) in enumerate((("−X", 0, -1), ("+X", 0, 1), ("−Y", 1, -1),
                                                    ("+Y", 1, 1), ("−Z", 2, -1), ("+Z", 2, 1))):
                button(text, (x + 12 + i * 46, y2 + 188, 42, 26),
                       (lambda a=axis, d=step: self._nudge_paste(a, d)))
            air = (x + 12, y2 + 226, 130, 22)
            water = (x + 154, y2 + 226, 130, 22)
            controls.append((air, lambda: self._toggle_paste_option("air"),
                             lambda: self._draw_checkbox("Copy Air", air, self.paste_copy_air)))
            controls.append((water, lambda: self._toggle_paste_option("water"),
                             lambda: self._draw_checkbox("Copy Water", water, self.paste_copy_water)))
            # Swap one block for another in this copy before pasting.
            label("Replace in this copy:", y2 + 256)
            for slot, rect in (("paste_find", (x + 12, y2 + 276, 276, 64)), ("paste_with", (x + 12, y2 + 360, 276, 64))):
                controls.append((rect, lambda s=slot, r=rect: self._click_block_button(s, r),
                                 lambda s=slot, r=rect: self._draw_block_button(s, r)))
            controls.append(((0, 0, 0, 0), None, lambda: self._text("↓", x + 150, y2 + 340, YELLOW, 15, True, "center")))
            button("Replace in Copy", (x + 12, y2 + 430, 276, 30), self._replace_in_paste, big=True, color=LINK)
            extra = 0
            if self.paste_clone_origin is not None:
                # MCEdit's Repeat: more copies, each one step further.
                extra = 34
                label(f"Repeat: {self.paste_repeat} cop{'y' if self.paste_repeat == 1 else 'ies'}", y2 + 474)
                button("−", (x + 200, y2 + 470, 40, 26), lambda: self._set_paste_repeat(self.paste_repeat - 1))
                button("+", (x + 246, y2 + 470, 40, 26), lambda: self._set_paste_repeat(self.paste_repeat + 1))
            button("Paste" if not extra or self.paste_repeat == 1 else f"Paste {self.paste_repeat} Copies",
                   (x + 12, y2 + 472 + extra, 186, 34), self._confirm_paste, big=True)
            button("Pick Up", (x + 204, y2 + 472 + extra, 84, 34), self._pick_up_paste, big=True,
                   color=WHITE if self.paste_dest is not None else MUTED)
            note_lines = () if self.paste_free_on else ("Click: set down · drag a face: move in its plane",
                          "Wheel while dragging: 3rd axis · Ctrl: one axis",
                          "Double-click / Esc: pick up · Enter: paste",
                          "Right mouse + click: set it at the reticle (air)")
            for i, line in enumerate(note_lines):
                controls.append(((0, 0, 0, 0), None,
                                 lambda t=line, ty=y2 + 516 + extra + i * 18: self._text(t, x + 12, ty, MUTED, 11)))
            return controls

        if self.active_tool == "fill":
            # MCEdit's FillToolPanel: "Fill with:" block, Replace link, Fill; in
            # replace mode Find / "Replace with:" / Keep Data Intact / Swap /
            # Replace, plus the replace chance (0-100%) below Replace.
            def block_button(slot, rect):
                controls.append((rect, lambda: self._click_block_button(slot, rect),
                                 lambda: self._draw_block_button(slot, rect)))

            def note(text, ty):
                controls.append(((0, 0, 0, 0), None, lambda: self._text(text, x + 12, ty, MUTED, 11)))

            def pick_button(kind, ty):
                button("Pick from World", (x + 178, ty, 110, 22), lambda: self._arm_click(kind),
                       active=self.pick_armed == kind)

            def where_row(ty):
                # WorldEdit's //walls, //faces (//outline) and the box's edges.
                label("Where:", ty + 4)
                for i, part in enumerate(regions.PARTS):
                    button(self.PART_LABELS[part], (x + 70 + i * 55, ty, 53, 24),
                           (lambda p=part: self._set_fill_part(p)), active=self.fill_part == part)

            # Two big tabs across the top switch Fill <-> Replace (R does too).
            for i, (replacing, text) in enumerate(((False, "Fill"), (True, "Replace"))):
                rect = (x + 12 + i * 140, y + 4, 136, 28)
                controls.append((rect, (lambda r=replacing: self._set_replacing(r)),
                                 (lambda t=text, r=rect, on=self.fill_replacing == replacing:
                                  self._mode_tab(t, r, on))))
            rows = self._fill_rows()
            if not self.fill_replacing:
                label("Fill with:", y + 38)
                pick_button("fill", y + 34)
                block_button("fill", (x + 12, y + 58, 276, 64))
                where_row(y + 130)
                button("Fill", (x + 12, y + 166, 276, 34), self._confirm_fill, big=True)
                note("Enter: Fill · R: Replace", y + 208)
                note("Alt+click: pick a block", y + 224)
                return controls
            label("Find:", y + 38)
            pick_button("fill", y + 34)
            block_button("fill", (x + 12, y + 58, 276, 64))
            # What Find finds: the block, its whole family (all colours / woods) or a list.
            label("Match:", y + 132)
            for i, (match, text) in enumerate(self.FILL_MATCHES):
                button(text, (x + 70 + i * 73, y + 128, 70, 24), (lambda m=match: self._set_fill_match(m)),
                       active=self.fill_match == match)
            if self.fill_match == "list":
                field("find_list_text", (x + 12, y + 158, 190, 26), "e.g. white_wool,*_carpet")
                button("Choose…", (x + 206, y + 158, 82, 26), self._choose_find_list)
            if self.fill_match != "exact":
                summary, error = self._find_summary()
                controls.append(((0, 0, 0, 0), None, lambda t=y + rows["summary"], s=summary, e=error: self._text(
                    e or s, x + 12, t, (255, 140, 100) if e else (150, 215, 150), 11)))
            r = y + rows["with"]
            label("Replace with:", r + 4)
            pick_button("replace", r)
            block_button("replace", (x + 12, r + 26, 276, 64))
            label("Share of the found blocks:" if self.replace_more else "Replace chance:", r + 96)
            track = self.percent_track_rect = (x + 12, r + 114, 196, 24)
            controls.append(((track[0] - 6, track[1], track[2] + 12, track[3]), self._begin_percent_drag,
                             lambda: self._draw_percent_slider(track)))
            field("percent_text", (x + 218, r + 113, 52, 26), f"{self.replace_percent:g}")

            def scale_labels():
                self._text("%", x + 275, r + 117, WHITE, 13)
                self._text("0%", track[0], r + 139, MUTED, 10)
                self._text("100%", track[0] + track[2], r + 139, MUTED, 10, False, "right")
            controls.append(((0, 0, 0, 0), None, scale_labels))
            # More Replace-with blocks, each with its own share.
            for i, (state, percent) in enumerate(self.replace_more):
                ry = y + rows["more"] + i * 30
                rect = (x + 12, ry, 176, 26)
                controls.append((rect, (lambda s=f"more:{i}": self._open_block_picker(s)),
                                 (lambda st=state, rc=rect: self._draw_small_block_button(st, rc))))
                name = f"num_more_{i}"
                self.num_fields[name] = ((lambda p=percent: p), (lambda v, n=i: self._set_more_percent(n, v)))
                if self.block_field_focus != name:
                    setattr(self, name, f"{percent:g}")
                field(name, (x + 194, ry, 50, 26), f"{percent:g}")
                controls.append(((0, 0, 0, 0), None, lambda t=ry: self._text("%", x + 248, t + 5, WHITE, 13)))
                button("×", (x + 264, ry, 24, 26), (lambda n=i: self._remove_replace_more(n)))
            a = y + rows["add"]
            if len(self.replace_more) < self.MAX_REPLACE_MORE:
                button("+ Add blocks (each its own %)…", (x + 12, a, 276, 24),
                       lambda: self._open_block_picker("replace_more", multi=True))
            if self.replace_more:
                total = self.replace_percent + sum(p for _s, p in self.replace_more)
                text = (tr("Total {:g}% · the rest stays as it is").format(total) if total <= 100
                        else tr("Total {:g}%: lower the shares to 100% or less").format(total))
                controls.append(((0, 0, 0, 0), None, lambda t=a + 28, s=text, bad=total > 100: self._text(
                    s, x + 12, t, (255, 140, 100) if bad else (150, 215, 150), 11)))
            k = y + rows["options"]
            checkbox = (x + 12, k + 4, 160, 22)
            controls.append((checkbox, self._toggle_keep_data,
                             lambda: self._draw_checkbox("Keep Data Intact", checkbox, self.fill_keep_data)))
            button("Swap", (x + 178, k, 110, 28), self._swap_fill_blocks, big=True, color=WHITE)
            keep_colour = (x + 12, k + 32, 276, 22)
            controls.append((keep_colour, self._toggle_keep_variant,
                             lambda: self._draw_checkbox("Keep colour / wood", keep_colour, self.fill_keep_variant)))
            controls.append(((0, 0, 0, 0), None, lambda: self._text(
                "red wool → red terracotta", x + 36, k + 54, MUTED, 11)))
            button("Replace", (x + 12, k + 74, 276, 32), self._confirm_fill, big=True)
            everywhere = (x + 12, k + 112, 276, 22)
            controls.append((everywhere, self._toggle_world_replace,
                             lambda: self._draw_checkbox(f"Whole {self.dimension} (every chunk)", everywhere,
                                                         self.world_replace_all)))
            where_row(k + 140)
            note("Enter: Replace · X: Swap · R: Fill", k + 172)
            note("Alt+click: pick a block", k + 188)
            return controls

        self._brush_panel(x, y, button, label, field, controls)
        return controls

    def _focus_field(self, field):
        if self.camera_locked:
            self._set_camera_lock(False)
        self.block_field_focus = field
        if field == "percent_text" or field.startswith("num_"):
            setattr(self, field, "")  # typing replaces the number; empty keeps it
        pygame.key.start_text_input()

    def _unfocus_field(self):
        field = self.block_field_focus
        if not field:
            return
        self.block_field_focus = None
        pygame.key.stop_text_input()
        if field == "percent_text":
            try:
                self._set_replace_percent(float(self.percent_text))
            except ValueError:
                self.percent_text = f"{self.replace_percent:g}"
            self.status = f"Replace chance: {self.replace_percent:g}%"
            return
        if field.startswith("create_"):
            return
        if field == "find_list_text":
            summary, error = self._find_summary()
            self.status = f"Find list: {error or summary}"
            return
        if field.startswith("num_"):
            self._commit_number_field(field)
            return
        _pattern, _mask, error = self._read_pattern_and_mask(quiet=True)
        self.status = error or "Pattern and mask saved"

    # ---- Fill panel widgets ----

    def _block_button_icon_rects(self, slot, rect):
        x, y, _w, _h = rect
        return [((x + 62 + i * 20, y + 42, 18, 18), state)
                for i, state in enumerate(self.recent_blocks[slot])]

    def _draw_block_button(self, slot, rect):
        """MCEdit's BlockButton: cube thumbnail, name, and recent blocks."""
        x, y, w, h = rect
        state = self._slot_block(slot)
        wildcard = slot == "fill" and self.fill_wildcard
        self._rect(x, y, w, h, (30, 30, 30), border=(120, 120, 120))
        self._draw_block_cube(state.name, x + 30, y + h / 2, 40, state.properties)
        name = self._block_display_name(state.name)
        self._text(name if len(name) <= 24 else name[:23] + "…", x + 62, y + 5, WHITE, 13, True)
        detail = "Any Subtype" if wildcard else ",".join(f"{k}={v}" for k, v in state.properties)
        detail = detail or state.name
        self._text(detail if len(detail) <= 36 else detail[:35] + "…", x + 62, y + 24, MUTED, 10)
        for (ix, iy, iw, ih), recent in self._block_button_icon_rects(slot, rect):
            self._rect(ix - 1, iy - 1, iw + 2, ih + 2, (50, 50, 50))
            if recent.name in AIR_NAMES:
                self._text("Air", ix + iw / 2, iy + 3, MUTED, 9, False, "center")
            else:
                self._draw_block_icon(recent.name, ix + 1, iy + 1, iw - 2)

    def _click_block_button(self, slot, rect):
        for icon, state in self._block_button_icon_rects(slot, rect):
            if self._inside(icon, self.last_click_pos):
                self._set_slot_block(slot, state)
                return
        self._open_block_picker(slot)

    @staticmethod
    def _check_mark(x, y):
        """A tick inside a 16px box (the UI font has no check glyph)."""
        glColor4ub(*YELLOW, 255)
        glLineWidth(2.5)
        glBegin(GL_LINE_STRIP)
        glVertex2f(x + 3.5, y + 8.5); glVertex2f(x + 7, y + 12); glVertex2f(x + 13, y + 4)
        glEnd()
        glLineWidth(1.0)

    def _toggle_world_replace(self):
        self.world_replace_all = not self.world_replace_all
        self.status = (f"Replace searches every chunk of the {self.dimension} (no selection needed)"
                       if self.world_replace_all else "Replace works on the selection")

    def _draw_checkbox(self, text, rect, checked):
        x, y, _w, _h = rect
        self._rect(x, y + 3, 16, 16, (22, 22, 22), border=(170, 170, 170))
        if checked:
            self._check_mark(x, y + 3)
        self._text(text, x + 24, y + 2, WHITE, 12)

    def _draw_percent_slider(self, rect):
        x, y, w, h = rect
        mid = y + h / 2
        filled = w * self.replace_percent / 100.0
        self._rect(x, mid - 3, w, 6, (22, 22, 22), border=(110, 110, 110))
        self._rect(x, mid - 3, filled, 6, LINK)
        self._rect(x + filled - 5, y + 2, 10, h - 4,
                   YELLOW if self.percent_dragging else (215, 215, 215), border=(50, 50, 50))

    def _read_pattern_and_mask(self, quiet=False):
        """(pattern, mask, error). The pattern may be None when only a mask is needed."""
        known = self._world_block_set()
        key = (self.pattern_text, self.mask_text, id(known))
        cached = getattr(self, "_pattern_cache", None)
        if cached is None or cached[0] != key:
            pattern = mask = None
            error = ""
            try:
                pattern = parse_pattern(self.pattern_text, known)
            except PatternError as problem:
                error = f"Pattern: {problem}"
            try:
                mask = parse_mask(self.mask_text, known)
            except PatternError as problem:
                error = error or f"Mask: {problem}"
            cached = self._pattern_cache = (key, (pattern, mask, error))
        pattern, mask, error = cached[1]
        if error and not quiet:
            self.status = error
        return pattern, mask, error

    def _set_brush_mode(self, mode):
        self.brush_mode = mode
        self.status = {
            "fill": "Brush: fill the shape with the pattern (mask limits it)",
            "paint": "Brush: paint the surface (blocks touching air) with the pattern",
            "replace": "Brush: replace non-air blocks (or the mask) with the pattern",
            "smooth": "Brush: smooth the terrain height (WorldEdit //smooth)",
            "erase": "Brush: remove blocks (mask limits it)",
            "topsoil": "Brush: cover the ground's top layer (Depth blocks deep) with the block",
            "flood": "Brush: the clicked block and all the same blocks touching it take the block",
            "raise": "Brush: raise the ground in a round hill (Height = how far in the middle)",
            "lower": "Brush: lower the ground in a round dip",
            "erode": "Brush: wear away corners and spikes (blocks with 3+ open sides)",
            "grow": "Brush: fill dents and holes (air with 4+ solid sides)",
            "scatter": "Brush: scatter trees, plants or ores (Density = how many)",
        }[mode]
        # Each mode keeps the strength in its own range (scatter starts at 10%).
        _what, low, high, _step = self.BRUSH_STRENGTH.get(mode, ("", 1, 10, 1))
        if mode == "scatter" and self.brush_strength < 5:
            self.brush_strength = 10
        self.brush_strength = max(low, min(high, self.brush_strength))

    def _set_brush_shape(self, shape):
        self.brush_shape = shape
        self.status = f"Brush shape: {shape}"
        if shape == "stamp" and self.brush_stamp_source is None:
            self.status = "Stamp: take one from the selection or the newest copy"

    def _set_brush_size(self, size):
        """Every axis takes this radius (the shape becomes round again)."""
        size = max(0, min(brushes.MAX_RADIUS, int(size)))
        self.brush_radii = [size, size, size]
        self.brush_size = size
        self.status = f"Brush radius: {self.brush_size}"

    def _set_brush_radius(self, axis, value):
        self.brush_radii[axis] = max(0, min(brushes.MAX_RADIUS, int(value)))
        self.brush_size = max(self.brush_radii)
        rx, ry, rz = self.brush_radii
        self.status = f"Brush radii: X {rx} · Y {ry} · Z {rz}"

    def _grow_brush(self, step):
        """The wheel: every axis grows or shrinks by one, keeping the proportions' steps."""
        if step < 0 and min(self.brush_radii) == 0 and max(self.brush_radii) == 0:
            return
        self.brush_radii = [max(0, min(brushes.MAX_RADIUS, r + step)) for r in self.brush_radii]
        self.brush_size = max(self.brush_radii)
        rx, ry, rz = self.brush_radii
        self.status = (f"Brush radius: {rx}" if rx == ry == rz
                       else f"Brush radii: X {rx} · Y {ry} · Z {rz}")

    def _set_brush_hollow(self, value):
        self.brush_hollow = max(0, min(16, int(value)))
        self.status = (f"Hollow brush: a shell {self.brush_hollow} blocks thick" if self.brush_hollow
                       else "Solid brush")

    def _set_brush_cut(self, cut):
        self.brush_cut = cut
        self.status = ("The brush keeps the whole shape" if cut == "none"
                       else f"The brush keeps the {cut.upper()} half of the shape")

    def _turn_brush(self, yaw=0, pitch=0):
        self.brush_yaw = (self.brush_yaw + yaw) % 360
        self.brush_pitch = max(-90, min(90, self.brush_pitch + pitch))
        self.status = f"Brush rotation: yaw {self.brush_yaw}° · pitch {self.brush_pitch}°"

    # ---- Stamp brush: a copied build as the brush ----

    def _brush_stamping(self):
        return (self.brush_shape == "stamp"
                and self.brush_mode not in brushes.COLUMN_MODES + ("erode", "grow"))

    def _brush_stamp(self, turn=None):
        """The stamp turned ``turn`` quarter turns (default: the chosen turn), or None."""
        source = self.brush_stamp_source
        if source is None:
            return None
        turn = self.brush_stamp_turn if turn is None else turn % 4
        cache = self.brush_stamp_cache
        if cache.get("source") is not source:
            cache.clear()
            cache["source"] = source
        if turn not in cache:
            turned = source
            for _ in range(turn):
                turned = transform(turned, "rotate")
            cache[turn] = brushes.Stamp.from_schematic(turned)
        return cache[turn]

    def _set_brush_stamp(self, schematic, where):
        if schematic is None:
            return
        stamp = brushes.Stamp.from_schematic(schematic)
        if not stamp.states:
            self.status = "That build is all air: nothing to stamp"
            return
        if len(stamp.states) > brushes.MAX_STAMP_BLOCKS:
            self.status = (f"Too big for a stamp ({len(stamp.states):,} blocks; "
                           f"limit {brushes.MAX_STAMP_BLOCKS:,})")
            return
        self.brush_stamp_source = schematic
        self.brush_stamp_turn = 0
        self.brush_stamp_cache = {"source": schematic, 0: stamp}
        self.brush_shape = "stamp"
        width, height, length = stamp.size
        self.status = f"Stamp from {where}: {width}×{height}×{length}, {len(stamp.states):,} blocks"

    def _stamp_from_selection(self):
        if not self.world or not self.selection_world:
            self.status = "Select a region first"
            return
        low, high = self.selection_world
        volume = (high[0] - low[0] + 1) * (high[1] - low[1] + 1) * (high[2] - low[2] + 1)
        if volume > self.MAX_COPY_BLOCKS:
            self.status = f"Selection is too large to copy ({volume:,} blocks; limit {self.MAX_COPY_BLOCKS:,})"
            return
        schematic = self._mask_copy(self._extract_blocks(low, high, f"Copying {volume:,} blocks..."))
        self._set_brush_stamp(schematic, "the selection")

    def _stamp_from_copy(self):
        if not self.copy_stack:
            self.status = "Nothing copied yet: Ctrl+C copies the selection"
            return
        self._set_brush_stamp(self.copy_stack[0], "the newest copy")

    def _turn_stamp(self):
        self.brush_stamp_turn = (self.brush_stamp_turn + 1) % 4
        self.status = f"Stamp turned {self.brush_stamp_turn * 90}°"

    def _set_stamp_option(self, name, value):
        setattr(self, name, value)
        self.status = {
            ("brush_stamp_own", True): "Fill places the stamp's own blocks, standing on the clicked block",
            ("brush_stamp_own", False): "Fill puts the pattern where the stamp has blocks",
            ("brush_stamp_random", True): "Every dab turns the stamp a random quarter turn",
            ("brush_stamp_random", False): "The stamp keeps its turn",
        }[(name, value)]

    def _brush_stamp_controls(self, controls, button, x, row):
        button("From Selection", (x + 12, row, 134, 24), self._stamp_from_selection)
        button("From Copy", (x + 154, row, 134, 24), self._stamp_from_copy)
        button("Its own blocks", (x + 12, row + 28, 134, 24),
               lambda: self._set_stamp_option("brush_stamp_own", True), self.brush_stamp_own)
        button("The pattern", (x + 154, row + 28, 134, 24),
               lambda: self._set_stamp_option("brush_stamp_own", False), not self.brush_stamp_own)
        button(f"Turn 90° ({self.brush_stamp_turn * 90}°)", (x + 12, row + 56, 134, 24), self._turn_stamp)
        button("Random turn", (x + 154, row + 56, 134, 24),
               lambda: self._set_stamp_option("brush_stamp_random", not self.brush_stamp_random),
               self.brush_stamp_random)
        hint = ("Fill: it stands on the clicked block" if self.brush_mode == "fill" and self.brush_stamp_own
                else "Its middle goes on the clicked block")
        controls.append(((0, 0, 0, 0), None, lambda: self._text(hint, x + 12, row + 88, MUTED, 11)))

    def _brush_spec(self):
        """The brushes.BrushShape (or Stamp) the brush paints with."""
        if self._brush_stamping():
            return self._brush_stamp()
        return brushes.BrushShape(self.brush_shape, tuple(self.brush_radii), self.brush_hollow,
                                  self.brush_cut, float(self.brush_yaw), float(self.brush_pitch))

    def _brush_view_key(self):
        pattern, _mask, _error = self._read_pattern_and_mask(quiet=True)
        stamping = self._brush_stamping()
        stamp = self._brush_stamp() if stamping else None
        return (self.brush_mode, None if stamping else self._brush_spec(), id(stamp), self.brush_stamp_turn,
                self.brush_stamp_own, self.brush_size, self.brush_strength, self.brush_scatter_kind,
                pattern.states if pattern else None, pattern.weights if pattern else None), pattern, stamp

    def _brush_view_schematic(self):
        """The brush as blocks (rebuilt when the brush or pattern changes)."""
        key, pattern, stamp = self._brush_view_key()
        if self.brush_view is not None and self.brush_view[0] == key:
            return self.brush_view[1]
        if self._brush_stamping() and stamp is None:
            schematic = None
        else:
            schematic = brush_preview.preview_schematic(
                self.brush_mode, self._brush_spec(), self.brush_size, self.brush_strength, pattern, stamp,
                self.brush_stamp_own, self.brush_scatter_kind)
        if self.brush_view is not None and self.brush_view[1] is not None:
            self._drop_schematic_list(self.brush_view[1])
        self.brush_view = (key, schematic)
        return schematic

    def _draw_brush_view(self, rect):
        """The brush as real blocks, turned with the mouse (any angle)."""
        x, y, w, h = (int(v) for v in rect)
        self._rect(x, y, w, h, (24, 30, 40), border=YELLOW if self.brush_view_drag else (80, 80, 80))
        schematic = self._brush_view_schematic()
        buffers = self._schematic_list(schematic) if schematic is not None else None
        if buffers is None:
            self._text("No stamp yet" if schematic is None else "Building the preview...",
                       x + w / 2, y + h / 2 - 8, MUTED, 12, False, "center")
        else:
            width, height, length = schematic.size
            sx, sy = self.size
            glViewport(x, sy - y - h, w, h)
            glEnable(GL_SCISSOR_TEST)
            glScissor(x + 1, sy - y - h + 1, w - 2, h - 2)
            glClear(GL_DEPTH_BUFFER_BIT)
            radius = (0.5 * math.sqrt(width * width + height * height + length * length) + 0.5) \
                / self.brush_view_zoom
            aspect = w / max(1, h)
            glMatrixMode(GL_PROJECTION)
            glLoadIdentity()
            glOrtho(-radius * aspect, radius * aspect, -radius, radius, -4 * radius - 10, 4 * radius + 10)
            glMatrixMode(GL_MODELVIEW)
            glLoadIdentity()
            yaw, pitch = self.brush_view_angles
            glRotatef(pitch, 1.0, 0.0, 0.0)
            glRotatef(yaw, 0.0, 1.0, 0.0)
            glTranslatef(-width / 2, -height / 2, -length / 2)
            glEnable(GL_DEPTH_TEST)
            glDisable(GL_BLEND)
            self._call_schematic_list(buffers)
            glDisable(GL_DEPTH_TEST)
            glDisable(GL_SCISSOR_TEST)
            glViewport(0, 0, sx, sy)
            self._begin_ui()
            count = getattr(schematic, "preview_total", None) or schematic.non_air_count()
            self._text(tr("{} blocks").format(f"{count:,}"), x + 6, y + 4, MUTED, 10)
        self._text("Drag to turn it all the way round · wheel = zoom", x, y + h + 4, MUTED, 10)

    def _begin_brush_view_drag(self):
        self.brush_view_drag = self.last_click_pos

    def _turn_brush_view(self, pos):
        last = self.brush_view_drag
        self.brush_view_drag = pos
        yaw, pitch = self.brush_view_angles
        self.brush_view_angles = [(yaw + (pos[0] - last[0]) * 0.8) % 360.0,
                                  max(-89.0, min(89.0, pitch + (pos[1] - last[1]) * 0.8))]

    # mode: (label, low, high, step) of the strength row
    BRUSH_STRENGTH = {"smooth": ("Strength", 1, 10, 1), "topsoil": ("Depth", 1, 10, 1),
                      "raise": ("Height", 1, 32, 1), "lower": ("Depth", 1, 32, 1),
                      "erode": ("Passes", 1, 10, 1), "grow": ("Passes", 1, 10, 1),
                      "scatter": ("Density", 1, 100, 1)}

    def _set_scatter_kind(self, kind):
        self.brush_scatter_kind = kind
        self.status = {"trees": "Scatter: trees on the ground under the brush",
                       "plants": "Scatter: grass and flowers on the grass under the brush",
                       "ores": "Scatter: ores (the pattern) here and there in the stone"}[kind]

    def _set_scatter_tree(self, tree):
        self.brush_scatter_tree = tree
        self.status = f"Trees: {tree}"


    def _set_brush_strength(self, strength):
        what, low, high, _step = self.BRUSH_STRENGTH.get(self.brush_mode, ("Strength", 1, 10, 1))
        self.brush_strength = max(low, min(high, int(strength)))
        self.status = f"{what}: {self.brush_strength}{'%' if self.brush_mode == 'scatter' else ''}"

    def _is_scene_point(self, pos):
        x, y = pos
        if not (42 <= y < self.size[1] - 80):
            return False
        if (self.view_menu_open or self.show_menu_open or self.sym_menu_open or self.brush_adv_open
                or self.line_adv_open):
            return False  # the click closes the open menu
        if self._inside(self._tool_panel_rect(), pos):
            return False
        copy_panel = self._copy_panel_layout()
        if copy_panel is not None and self._inside(copy_panel["panel"], pos):
            return False
        ix = self._info_bar_x()
        if ix <= x <= ix + 380 and 50 <= y <= 82:  # world name bar
            return False
        if self.selection_world:
            nx, ny = self.size[0] / 2 - 100, self.size[1] - 218
            if nx <= x <= nx + 200 and ny <= y <= ny + 124:  # selection nudge panel
                return False
        return True

    # ---- Brush strokes ----

    def _brush_target(self, pos):
        """The block the brush centres on. During a stroke the brush stays at
        the height where the stroke began (the cursor ray meets that level), so
        dragging a fill brush does not climb onto the blocks it just placed."""
        if not self._is_scene_point(pos):
            return None
        if self.air_aim and not self.top_view:
            # In the air a stroke follows the cursor in 3D; the distance is to
            # the brush's near side, so a big brush never swallows the camera.
            return self._air_point(pos, self._brush_reach() + 1)
        stroke_y = self.brush_stroke_y if self.brush_stroke is not None else None
        if stroke_y is None:
            return self._aim_point(pos, through_water=True)
        origin, direction = self._screen_ray(pos)
        if self.top_view:
            return (math.floor(origin[0]), stroke_y, math.floor(origin[2]))
        if abs(direction[1]) < 1e-4:
            return None
        distance = (stroke_y + 0.5 - origin[1]) / direction[1]
        if not 0 < distance < 512:
            return None
        return (math.floor(origin[0] + direction[0] * distance), stroke_y,
                math.floor(origin[2] + direction[2] * distance))

    def _brush_hover(self, pos):
        self.brush_hover = self._brush_target(pos)
        if self.brush_stroke is not None and self.brush_hover is not None:
            last = self.brush_last_center
            if self._brush_stamping():
                stamp = self._brush_stamp()
                spacing = max(1.0, max(stamp.size[0], stamp.size[2]) if stamp else 1.0)
            else:
                spacing = max(1.0, self.brush_size * (0.8 if self.brush_mode == "scatter" else 0.5)
                              if self.brush_mode in brushes.COLUMN_MODES
                              else min(self.brush_radii) * 0.5)
            if last is None or math.dist(last, self.brush_hover) >= spacing:
                self._brush_apply(self.brush_hover)

    def _brush_begin(self, pos, target=None):
        """Start a stroke under the cursor, or at ``target`` (the air block
        at the reticle while the right mouse is held)."""
        if target is None:
            target = self._brush_target(pos)
        if target is None:
            self.status = "Aim the brush at a block"
            return
        pattern, _mask, error = self._read_pattern_and_mask(quiet=True)
        needs_pattern = (self.brush_mode in ("fill", "paint", "replace", "topsoil", "flood")
                         or (self.brush_mode == "scatter" and self.brush_scatter_kind == "ores"))
        if self._brush_stamping():
            if self._brush_stamp() is None:
                self.status = "Stamp: take one from the selection or the newest copy"
                return
            if self.brush_mode == "fill" and self.brush_stamp_own:
                needs_pattern = False
        if (needs_pattern and pattern is None) or error.startswith("Mask"):
            self.status = error
            return
        self.brush_stroke = EditSession(self.world, self.dimension, self._edit_chunks)
        self.brush_stroke_y = target[1]
        self.brush_hover = target
        self._brush_apply(target)

    def _brush_apply(self, center):
        session = self.brush_stroke
        pattern, mask, _error = self._read_pattern_and_mask(quiet=True)
        self.brush_last_center = center
        shape = self._brush_spec()
        if self._brush_stamping() and self.brush_stamp_random:
            shape = self._brush_stamp(self.rng.randrange(4))
        if shape is None:
            return
        before = self._symmetry_session_snapshot(session)
        brushes.apply_brush(session, self.brush_mode, shape, center, self.brush_size,
                            pattern, mask, self.rng, self.brush_strength, self.brush_stamp_own,
                            {"kind": self.brush_scatter_kind, "tree": self.brush_scatter_tree})
        self._symmetry_apply(session, before)
        self._commit_touched(session)

    def _brush_end(self):
        session, self.brush_stroke = self.brush_stroke, None
        self.brush_last_center = None
        changes = session.changes()
        if changes:
            self.undo_stack.append(self._settled(changes))
            self.redo_stack.clear()
            self.status = f"Brush ({self.brush_mode}) changed {len(changes):,} blocks · Ctrl+Z to undo"
        else:
            self.status = "The brush changed nothing here"

    def _commit_touched(self, session):
        """Write changed chunks back to their regions and rebuild their meshes."""
        for chunk in session.take_touched():
            chunk.save()
            self._invalidate_chunk_mesh((chunk.chunk_x, chunk.chunk_z))

    def _settled(self, change):
        """``change`` (an edit's undo record) with the stairs, fences, panes,
        walls, doors and redstone around it updated as the game would on a
        neighbour change, joined into the same undo step. A world of 1.13 or
        newer stores those shapes; an old one has them worked out when drawn,
        and gets only the other half of a lone door, bed or tall plant."""
        from daiku.world.legacy_chunks import NumericCodec
        if not change or self.world is None:
            return change
        old_world = isinstance(getattr(self.world, "codec", None), NumericCodec)
        from daiku.editing.settle import changed_columns, settle_iter
        columns = changed_columns(change)
        if not columns:
            return change
        session = EditSession(self.world, self.dimension, self._edit_chunks)
        operation = settle_iter(session, columns,
                                self.minecraft_textures.block_shapes if self.minecraft_textures else None,
                                WORLD_HEIGHT.get(self.dimension, (-64, 319)), pairs_only=old_world)
        try:
            if len(columns) > 256:
                self._run_with_progress("Updating stair and fence shapes...", operation)
            else:
                for _ in operation:
                    pass
        except Exception as problem:  # the edit itself stands; only the shapes are left
            print(f"Shape update failed: {type(problem).__name__}: {problem}", flush=True)
        extra = session.changes()
        self._save_edited_chunks(session.take_touched())
        if not extra:
            return change
        if isinstance(change, CombinedChange):
            change.parts.append(extra)
            return change
        return CombinedChange([change, extra])

    def _draw_brush_preview(self):
        if self.active_tool != "brush" or self.brush_hover is None or self.camera_locked:
            return
        cx, cy, cz = (value + 0.5 for value in self.brush_hover)
        r = self.brush_size + 0.5
        glDisable(GL_TEXTURE_2D)
        glDisable(GL_DEPTH_TEST)  # the outline shows through terrain, like MCEdit's brush box
        glLineWidth(2.0)
        glColor3f(1.0, 0.92, 0.2)
        circle = [(math.cos(a) * r, math.sin(a) * r)
                  for a in (i * math.tau / 48 for i in range(48))]
        # Symmetry: the outline is drawn again, mirrored across each plane.
        px, pz = (value + 0.5 for value in self.symmetry_centre)
        flips = [(False, False)] + ([(True, False)] if self.symmetry and "x" in self.symmetry else []) \
            + ([(False, True)] if self.symmetry and "z" in self.symmetry else []) \
            + ([(True, True)] if self.symmetry == "xz" else [])
        flip = [False, False]

        def vertex(x, y, z):
            glVertex3f(2 * px - x if flip[0] else x, y, 2 * pz - z if flip[1] else z)

        def loop(points):
            glBegin(GL_LINE_LOOP)
            for point in points:
                vertex(*point)
            glEnd()

        for index, (flip[0], flip[1]) in enumerate(flips):
            glColor3f(1.0, 0.92, 0.2) if index == 0 else glColor3f(1.0, 0.5, 0.88)
            self._draw_brush_outline(cx, cy, cz, r, circle, loop, vertex)
        glLineWidth(1.0)
        glEnable(GL_DEPTH_TEST)

    def _draw_brush_outline(self, cx, cy, cz, r, circle, loop, vertex):
        main = glGetFloatv(GL_CURRENT_COLOR)[:3]
        if self.brush_mode in brushes.COLUMN_MODES:
            for y in (cy - r, cy + r):
                loop([(cx + a, y, cz + b) for a, b in circle])
        elif self._brush_stamping():
            stamp = self._brush_stamp()
            if stamp is not None:
                standing = self.brush_mode == "fill" and self.brush_stamp_own
                (x0, y0, z0), (x1, y1, z1) = stamp.box(self.brush_hover, standing)
                x1, y1, z1 = x1 + 1, y1 + 1, z1 + 1
                for y in (y0, y1):
                    loop(((x0, y, z0), (x1, y, z0), (x1, y, z1), (x0, y, z1)))
                glBegin(GL_LINES)
                for x, z in ((x0, z0), (x1, z0), (x1, z1), (x0, z1)):
                    vertex(x, y0, z); vertex(x, y1, z)
                glEnd()
            else:
                loop([(cx + a, cy, cz + b) for a, b in circle])
        else:
            for points, inner in brushes.shape_wireframe(self._brush_spec()):
                if inner:
                    glColor3f(main[0] * 0.75, main[1] * 0.6, main[2] * 0.6)
                glBegin(GL_LINE_STRIP)
                for px, py, pz in points:
                    vertex(cx + px, cy + py, cz + pz)
                glEnd()
                glColor3f(*main)

    def _switch_dimension(self, target=None):
        for future in self.mesh_jobs.values():
            future.cancel()
            try:
                future.result()
            except Exception:
                pass
        for batches in self.mesh_cache.values():
            self._delete_mesh_batches(batches)
        self.far_terrain.clear()
        self.mesh_cache.clear()
        self.mesh_sizes.clear()
        self.mesh_bytes = 0
        self.mesh_candidate_cache_key = None
        self.mesh_candidate_iterator = None
        self.mesh_priority_queue.clear()
        self.mesh_priority_keys.clear()
        self.empty_meshes.clear()
        self.mesh_detail_cache.clear()
        self.mesh_jobs.clear()
        self.mesh_job_detail.clear()
        self.mesh_revisions.clear()
        self.mesh_job_revisions.clear()
        self._edit_chunks.clear()
        self.selection_world = None
        self.selection_preview = None
        self.selection_anchor = None
        self.selection_end = None
        self.selection_creating = False
        self.selection_resize = None
        self.selection_hover_face = None
        self.selection_size = "No selection"
        self.undo_stack.clear()
        self.redo_stack.clear()
        self.selection_committed = None
        self.dimension = target or {"Overworld": "Nether", "Nether": "End", "End": "Overworld"}[self.dimension]
        self._reset_entities()
        self.status = f"Dimension: {self.dimension}"

    def _screen_ray(self, mouse_pos):
        width, height = self.size
        nx = 2.0 * mouse_pos[0] / width - 1.0
        ny = 1.0 - 2.0 * mouse_pos[1] / height
        if self.top_view:
            world_x = self.camera_pos[0] + nx * 0.5 * width / self.chunk_view_scale
            world_z = self.camera_pos[2] - ny * 0.5 * height / self.chunk_view_scale
            return (world_x, CHUNK_VIEW_EYE_Y, world_z), (0.0, -1.0, 0.0)
        aspect = width / float(height)
        scale = math.tan(math.radians(self._fov()) / 2.0)
        yaw, pitch = math.radians(self.yaw), math.radians(self.pitch)
        forward = (math.sin(yaw) * math.cos(pitch), math.sin(pitch), -math.cos(yaw) * math.cos(pitch))
        right = (math.cos(yaw), 0.0, math.sin(yaw))
        up = (-math.sin(yaw) * math.sin(pitch), math.cos(pitch), math.cos(yaw) * math.sin(pitch))
        direction = tuple(forward[i] + nx * aspect * scale * right[i] + ny * scale * up[i] for i in range(3))
        length = math.sqrt(sum(value * value for value in direction))
        return tuple(self.camera_pos), tuple(value / length for value in direction)

    # Tools that can aim in the air (Air aim, or the cursor on empty sky).
    AIR_TOOLS = ("select", "chunk", "brush", "line", "paste")

    def _set_air_distance(self, distance):
        self.tool_distance = max(1, min(128, int(round(distance))))
        self.status = (f"Air aim distance: {self.tool_distance} blocks"
                       + (" (to the brush's near side)" if self.active_tool == "brush" else ""))
        pos = pygame.mouse.get_pos()
        if self.active_tool == "brush" and not self.camera_locked and self.world:
            self._brush_hover(pos)
        elif self.active_tool == "paste" and self.paste_schematic and self.paste_dest is None:
            self.paste_hover = self._paste_reticle(pos)

    # ---- the tool panel's Air row: on/off and the distance slider ----

    AIR_ROW = 58
    AIR_MAX = 128

    def _air_row_shown(self):
        return self.active_tool in self.AIR_TOOLS and self.world is not None

    # ---- Select / Chunk: how strongly the selection box is shaded ----

    SHADE_ROW = 34

    def _shade_key(self):
        """The option the shading slider sets in this tool, or None."""
        return {"select": "selection_opacity", "chunk": "chunk_selection_opacity"}.get(self.active_tool)

    def _set_selection_opacity(self, key, value, save=False):
        value = max(0, min(80, int(round(value))))
        self.options[key] = value
        self.fill_marker_key = None  # the Fill marker is drawn at this strength too
        self.status = tr("Selection shading: {}%").format(value)
        if save:
            preferences.save_options(self.options)

    def _shade_row_controls(self, x, top):
        key = self._shade_key()
        value = self.options[key]
        track = (x + 116, top + 7, 120, 20)

        def draw():
            self._rect(x + 12, top, 276, 1, (80, 80, 80))
            self._text("Box shading", x + 12, top + 9, WHITE, 12, max_width=100)
            self._draw_slider(track, value, 0, 80)
            self._text(f"{value}%", x + 288, top + 9, YELLOW, 12, True, "right")

        def begin():
            self._begin_slider(track, 0, 80, lambda v: self._set_selection_opacity(key, v))
        self.panel_wheel_rows = [((x + 12, top, 276, self.SHADE_ROW),
                                  lambda d: self._set_selection_opacity(key, value + d * 2, save=True))]
        return [((track[0] - 6, track[1], track[2] + 12, track[3]), begin, draw)]

    def _selection_alpha(self, chunks=False):
        return self.options["chunk_selection_opacity" if chunks else "selection_opacity"] / 100.0

    def _air_row_controls(self):
        """[(rect, action, draw)] of the Air row at the panel's bottom (and
        the Select / Chunk shading row above it)."""
        if not self._air_row_shown():
            return []
        x, y, _w, h = self._tool_panel_rect()
        top = y + h - self.AIR_ROW
        shade = self._shade_row_controls(x, top - self.SHADE_ROW) if self._shade_key() else []
        track = self.air_track_rect = (x + 116, top + 30, 166, 20)

        def draw():
            self._rect(x + 12, top, 276, 1, (80, 80, 80))
            label = tr("Air aim") if self.active_tool != "brush" else tr("Air aim (brush)")
            self._text(label, x + 12, top + 8, WHITE, 12)
            self._text("Ctrl+wheel", x + 20 + self._text_width(label, 12), top + 10, MUTED, 10)
            self._text(tr("{} blocks").format(self.tool_distance), x + 288, top + 7, YELLOW, 12, True, "right")
            self._draw_air_slider(track)
        return shade + [((x + 12, top + 28, 90, 24), self._toggle_air_aim,
                         lambda: self._small_button("On (Q)" if self.air_aim else "Off (Q)", (x + 12, top + 28, 90, 24),
                                                    self.air_aim)),
                        ((track[0] - 8, track[1] - 2, track[2] + 16, track[3] + 4), self._begin_air_drag, draw)]

    def _air_slider_value(self, mouse_x):
        x, _y, w, _h = self.air_track_rect
        t = max(0.0, min(1.0, (mouse_x - x) / w))
        return 1 + (self.AIR_MAX - 1) * t * t  # finer steps near the camera

    def _air_slider_fraction(self):
        return math.sqrt((self.tool_distance - 1) / (self.AIR_MAX - 1))

    def _begin_air_drag(self):
        self._unfocus_field()
        self.air_dragging = True
        if not self.air_aim:
            self.air_aim = True
        self._set_air_distance(self._air_slider_value(self.last_click_pos[0]))

    def _draw_air_slider(self, rect):
        x, y, w, h = rect
        mid = y + h / 2
        filled = w * self._air_slider_fraction()
        self._rect(x, mid - 3, w, 6, (22, 22, 22), border=(110, 110, 110))
        self._rect(x, mid - 3, filled, 6, (110, 225, 255) if self.air_aim else (90, 90, 90))
        self._rect(x + filled - 5, y + 1, 10, h - 2,
                   YELLOW if self.air_dragging else (215, 215, 215), border=(50, 50, 50))

    def _brush_reach(self):
        """How far the brush reaches from its centre toward the camera."""
        if self.brush_mode in brushes.COLUMN_MODES:
            return self.brush_size
        if self._brush_stamping():
            stamp = self._brush_stamp()
            return max(stamp.size) // 2 if stamp else 0
        return max(self.brush_radii)

    def _air_point(self, mouse_pos, extra=0):
        """The block ``tool_distance`` (+ ``extra``) blocks along the cursor
        ray (kept inside the world's height)."""
        origin, direction = self._screen_ray(mouse_pos)
        distance = float(self.tool_distance + extra)
        block = [math.floor(origin[i] + direction[i] * distance) for i in range(3)]
        low, high = WORLD_HEIGHT.get(self.dimension, (-64, 319))
        block[1] = max(low, min(high, block[1]))
        return tuple(block)

    def _aim_point(self, mouse_pos, select_air=False, through_water=False):
        """What a tool aims at: the block under the cursor; with Air aim on,
        or nothing under the cursor (sky), the block ``tool_distance`` away."""
        if not self.world:
            return None
        if self.air_aim and not self.top_view:
            return self._air_point(mouse_pos)
        hit = self._pick_block(mouse_pos, select_air, through_water)
        if hit is None and not self.top_view:
            return self._air_point(mouse_pos)
        return hit

    def _toggle_air_aim(self):
        self.air_aim = not self.air_aim
        self.status = (f"Air aim on: tools aim {self.tool_distance} blocks in front of the camera "
                       f"(Ctrl+wheel: distance · Q: off)" if self.air_aim
                       else "Air aim off: tools aim at the block under the cursor")

    def _draw_air_cursor(self):
        """The block a click would take in the air (Air aim)."""
        if (not self.air_aim or self.top_view or self.camera_locked or not self.world
                or self.active_tool not in ("select", "chunk", "line")):
            return
        pos = pygame.mouse.get_pos()
        if not self._is_scene_point(pos):
            return
        x, y, z = self._air_point(pos)
        corners = [(x + dx, y + dy, z + dz) for dx in (0, 1) for dy in (0, 1) for dz in (0, 1)]
        edges = ((0, 1), (0, 2), (0, 4), (1, 3), (1, 5), (2, 3), (2, 6), (3, 7), (4, 5), (4, 6), (5, 7), (6, 7))
        glDisable(GL_TEXTURE_2D)
        glDisable(GL_DEPTH_TEST)
        glLineWidth(2.0)
        glColor3f(0.35, 0.9, 1.0)
        glBegin(GL_LINES)
        for a, b in edges:
            glVertex3f(*corners[a]); glVertex3f(*corners[b])
        glEnd()
        glLineWidth(1.0)
        glEnable(GL_DEPTH_TEST)

    def _pick_select_point(self, mouse_pos):
        """A selection corner under the cursor. On the map every point counts,
        ungenerated ground too (at the other corner's height, or sea level).
        In 3D, Air aim (or empty sky) gives a corner in the air."""
        hit = self._aim_point(mouse_pos)
        if hit is not None or not self.top_view or not self.world:
            return hit
        origin, _direction = self._screen_ray(mouse_pos)
        y = self.selection_anchor[1] if self.selection_creating and self.selection_anchor else 63
        return (math.floor(origin[0]), y, math.floor(origin[2]))

    def _pick_block(self, mouse_pos, select_air=False, through_water=False):
        """The block under the cursor; through_water looks through translucent
        water to the bed below, as the brush does."""
        if not self.world:
            return None
        passable = ("minecraft:air", "minecraft:cave_air", "minecraft:void_air")
        if through_water:
            passable += ("minecraft:water", "minecraft:bubble_column")
        origin, direction = self._screen_ray(mouse_pos)
        if self.top_view:
            x, z = math.floor(origin[0]), math.floor(origin[2])
            chunk_x, local_x = divmod(x, 16)
            chunk_z, local_z = divmod(z, 16)
            key = (self.dimension, chunk_x, chunk_z)
            chunk = self._edit_chunks.get(key)
            if chunk is None:
                chunk = self.world.open_chunk(chunk_x, chunk_z, self.dimension)
                if chunk is None:
                    return None
                self._edit_chunks[key] = chunk
            for y in range(383, -65, -1):
                if chunk.get_block(local_x, y, local_z).name not in passable:
                    return (x, y + 1, z) if select_air else (x, y, z)
            return None
        y_min, y_max = WORLD_HEIGHT.get(self.dimension, (-64, 319))
        previous_empty = None
        missing = set()
        chunk_key, chunk = None, None
        for block in self._ray_voxels(origin, direction, self.PICK_DISTANCE):
            x, y, z = block
            if (y > y_max and direction[1] >= 0) or (y < y_min and direction[1] <= 0):
                break  # left the world and moving away from it
            if not y_min <= y <= y_max:
                previous_empty = block
                continue
            key = (x >> 4, z >> 4)
            if key != chunk_key:
                chunk_key = key
                chunk = None if key in missing else self._edit_chunk(*key)
                if chunk is None:
                    missing.add(key)
            if chunk is None:
                previous_empty = block
                continue
            if chunk.get_block(x & 15, y, z & 15).name not in passable:
                return (previous_empty or block) if select_air else block
            previous_empty = block
        return None

    # MCEdit picks blocks out to its far plane; the view itself reaches at
    # most 32 chunks (512 blocks) from the camera.
    PICK_DISTANCE = 1024.0

    @staticmethod
    def _ray_voxels(origin, direction, max_distance):
        """Every block a ray passes through, in order (Amanatides & Woo), so
        no block is skipped at any distance or angle."""
        position = [math.floor(value) for value in origin]
        step, next_t, delta = [0, 0, 0], [math.inf] * 3, [math.inf] * 3
        for axis in range(3):
            d = direction[axis]
            if d > 0:
                step[axis] = 1
                delta[axis] = 1.0 / d
                next_t[axis] = (position[axis] + 1 - origin[axis]) / d
            elif d < 0:
                step[axis] = -1
                delta[axis] = -1.0 / d
                next_t[axis] = (origin[axis] - position[axis]) / -d
        yield tuple(position)
        while True:
            axis = 0 if next_t[0] <= next_t[1] and next_t[0] <= next_t[2] else (1 if next_t[1] <= next_t[2] else 2)
            if next_t[axis] > max_distance:
                return
            position[axis] += step[axis]
            next_t[axis] += delta[axis]
            yield tuple(position)

    @staticmethod
    def _bounds_from_points(first, second):
        return (tuple(min(a, b) for a, b in zip(first, second)),
                tuple(max(a, b) for a, b in zip(first, second)))

    def _pick_selection_face(self, mouse_pos):
        if not self.selection_world:
            self.selection_face_candidates = ()
            return None
        origin, direction = self._screen_ray(mouse_pos)
        low, high = self.selection_world
        # Pick from every projected face, including faces behind the front
        # surface. The selection box is transparent, so these faces remain
        # visible and can be resized without orbiting the camera.
        projected_faces = []
        # On the map the top face covers the whole box and the sides are
        # edge-on lines: pick the sides by the box's edges instead (below).
        for axis in (() if self.top_view else range(3)):
            for side in range(2):
                face = (axis, side)
                polygon = [self._project_world(vertex)
                           for vertex in self._selection_face_vertices(self.selection_world, face)]
                if any(point is None for point in polygon):
                    continue
                if self._point_in_polygon(mouse_pos, polygon):
                    center_x = sum(point[0] for point in polygon) / 4.0
                    center_y = sum(point[1] for point in polygon) / 4.0
                    distance = (center_x - mouse_pos[0]) ** 2 + (center_y - mouse_pos[1]) ** 2
                    projected_faces.append((distance, face))
        if projected_faces:
            projected_faces.sort(key=lambda item: item[0])
            self.selection_face_candidates = tuple(face for _distance, face in projected_faces)
            return self.selection_face_candidates[0]

        if self.top_view:
            x, z = origin[0], origin[2]
            edges = ((abs(x - low[0]), (0, 0)),
                     (abs(x - (high[0] + 1)), (0, 1)),
                     (abs(z - low[2]), (2, 0)),
                     (abs(z - (high[2] + 1)), (2, 1)))
            distance, face = min(edges, key=lambda item: item[0])
            if distance <= max(1.0, 8.0 / self.chunk_view_scale):  # within ~8 px of an edge
                self.selection_face_candidates = (face,)
                return face
            self.selection_face_candidates = ()
            return None
        mins = low
        maxs = tuple(value + 1 for value in high)
        enter, leave = -float("inf"), float("inf")
        enter_face = leave_face = None
        for axis in range(3):
            o, d = origin[axis], direction[axis]
            if abs(d) < 1e-9:
                if o < mins[axis] or o > maxs[axis]:
                    return None
                continue
            near = (mins[axis] - o) / d
            far = (maxs[axis] - o) / d
            near_side, far_side = 0, 1
            if near > far:
                near, far = far, near
                near_side, far_side = far_side, near_side
            if near > enter:
                enter, enter_face = near, (axis, near_side)
            if far < leave:
                leave, leave_face = far, (axis, far_side)
        if leave < max(enter, 0.0):
            self.selection_face_candidates = ()
            return None
        inside = all(mins[axis] <= origin[axis] <= maxs[axis] for axis in range(3))
        if inside:
            # When the camera is inside the selection, the ray entry plane is
            # behind it. Use the closest face to the camera for normal drag.
            faces = []
            for axis in range(3):
                faces.append((abs(origin[axis] - mins[axis]), (axis, 0)))
                faces.append((abs(maxs[axis] - origin[axis]), (axis, 1)))
            face = min(faces, key=lambda item: item[0])[1]
            self.selection_face_candidates = (face,)
            return face
        face = enter_face if enter >= 0 else leave_face
        self.selection_face_candidates = (face,) if face is not None else ()
        return face

    @staticmethod
    def _point_in_polygon(point, polygon):
        x, y = point
        inside = False
        previous = polygon[-1]
        for current in polygon:
            x1, y1 = previous
            x2, y2 = current
            if (y1 > y) != (y2 > y):
                crossing_x = (x2 - x1) * (y - y1) / (y2 - y1) + x1
                if x < crossing_x:
                    inside = not inside
            previous = current
        return inside

    def _project_world(self, point):
        if self.scene_projection is None:
            return None
        x, y, _depth = gluProject(*point, self.scene_modelview,
                                  self.scene_projection, self.scene_viewport)
        return x, self.size[1] - y

    def _selection_axis_screen_vector(self, face):
        axis, side = face
        low, high = self.selection_world
        if self.top_view:
            # The map: +X is right, +Z is down, chunk_view_scale pixels a block.
            scale = self.chunk_view_scale
            return (scale, 0.0) if axis == 0 else ((0.0, scale) if axis == 2 else (0.0, 0.0))
        center = [(low[i] + high[i] + 1) / 2.0 for i in range(3)]
        center[axis] = low[axis] if side == 0 else high[axis] + 1
        first = self._project_world(center)
        next_point = list(center)
        next_point[axis] += 1.0
        second = self._project_world(next_point)
        if first is None or second is None:
            return (0.0, 0.0)
        vector = (second[0] - first[0], second[1] - first[1])
        if vector[0] * vector[0] + vector[1] * vector[1] < 0.25:
            yaw = math.radians(self.yaw)
            axis_world = (1.0, 0.0, 0.0) if axis == 0 else ((0.0, 1.0, 0.0) if axis == 1 else (0.0, 0.0, 1.0))
            camera_right = (math.cos(yaw), 0.0, math.sin(yaw))
            sign = 1.0 if sum(axis_world[i] * camera_right[i] for i in range(3)) >= 0 else -1.0
            return (sign * 8.0, 0.0)
        return vector

    def _update_selection_resize(self, mouse_pos):
        drag = self.selection_resize
        if not drag:
            return
        axis, side = drag["face"]
        vx, vy = drag["axis_screen"]
        norm = vx * vx + vy * vy
        if norm < (1e-6 if self.top_view else 0.04):  # zoomed-out maps: under a pixel a block
            return
        dx = mouse_pos[0] - drag["mouse"][0]
        dy = mouse_pos[1] - drag["mouse"][1]
        steps = round((dx * vx + dy * vy) / norm)
        chunks = self.active_tool == "chunk"
        if chunks:
            if axis == 1:
                return  # whole chunks always run bottom to top
            steps = round(steps / 16) * 16  # a chunk at a time
        base_low, base_high = drag["bounds"]
        low, high = list(base_low), list(base_high)
        if side == 0:
            low[axis] = min(base_high[axis], base_low[axis] + steps)
        else:
            high[axis] = max(base_low[axis], base_high[axis] + steps)
        self.selection_world = (tuple(low), tuple(high))
        if chunks:
            self.selection_world = self._chunk_bounds(self.selection_world)
        self._update_selection_size()

    def _finish_world_selection(self, end_block):
        start = getattr(self, "selection_anchor", None)
        if start is None:
            return
        self.selection_world = self._bounds_from_points(start, end_block)
        if self.active_tool == "chunk":
            self.selection_world = self._chunk_bounds(self.selection_world)
        self.selection_end = end_block
        self.selection_preview = None
        self.selection_creating = False
        self.selection_resize = None
        self.selection_hover_face = None
        self._update_selection_size()
        self._commit_selection()

    def _set_selection(self, box):
        """Show ``box`` ((low, high) or None) as the selection, ending any
        selection being drawn or resized."""
        self.selection_world = box
        self.selection_preview = None
        self.selection_anchor = None
        self.selection_end = None
        self.selection_creating = False
        self.selection_resize = None
        self.selection_hover_face = None
        self._update_selection_size()

    def _commit_selection(self):
        """Record a finished selection change as its own Undo step (MCEdit)."""
        if self.selection_world == self.selection_committed:
            return
        self.undo_stack.append(SelectionChange(self.selection_committed, self.selection_world))
        self.redo_stack.clear()
        self.selection_committed = self.selection_world

    def _chunk_bounds(self, bounds):
        """A box grown to the whole chunks it touches, bottom to top."""
        low, high = bounds
        bottom, top = WORLD_HEIGHT.get(self.dimension, (-64, 319))
        return ((low[0] & ~15, bottom, low[2] & ~15), (high[0] | 15, top, high[2] | 15))

    def _select_chunks(self):
        """MCEdit's Select Chunks: grow the selection to whole chunks, top to bottom."""
        if not self.selection_world:
            self.status = "Select a region first"
            return
        self._set_selection(self._chunk_bounds(self.selection_world))
        self._commit_selection()
        self.status = f"Selected whole chunks · {self.selection_size}"

    def _update_selection_size(self):
        if not self.selection_world:
            self.selection_size = "No selection"
            return
        low, high = self.selection_world
        sx, sy, sz = (high[0] - low[0] + 1, high[1] - low[1] + 1, high[2] - low[2] + 1)
        self.selection_size = f"{sx}W × {sz}L × {sy}H"
        self.status = f"Selected {sx * sy * sz:,} blocks"

    MAX_EDIT_BLOCKS = 128_000_000

    _SHAPE = object()

    def _box_edit(self, mapper, verb, chance=100.0, inside=_SHAPE, steps=None):
        """Delete / Fill / Replace over the selection, a chunk section at a
        time with a progress bar (Esc stops it; what was done stays undoable).
        mapper(state) gives the new state or None. ``inside`` limits it to
        part of the box (default: the selection's shape). ``steps``, a list of
        (mapper, inside), runs several passes as one undo step (inside is
        then used as given). Returns True on a change."""
        if not self.world or not self.selection_world:
            self.status = "Select a region first"
            return False
        if inside is self._SHAPE:
            inside = self._selection_inside()
        low, high = self.selection_world
        volume = (high[0] - low[0] + 1) * (high[1] - low[1] + 1) * (high[2] - low[2] + 1)
        if volume > self.MAX_EDIT_BLOCKS:
            self.status = f"Selection is too large ({volume:,} blocks; limit {self.MAX_EDIT_BLOCKS:,})"
            return False
        self._unfocus_field()
        changes, touched = BulkChanges(), set()
        y_range = WORLD_HEIGHT.get(self.dimension, (-64, 319))
        steps = steps if steps is not None else [(mapper, inside)]

        def passes():
            skipped = 0
            for index, (step_mapper, step_inside, *step_chance) in enumerate(steps):
                # A step may carry its own chance (Replace with several blocks).
                step = box_edit_iter(self._edit_chunk, low, high, step_mapper, y_range, changes,
                                     touched, step_chance[0] if step_chance else chance, self.rng, step_inside)
                try:
                    while True:
                        done, total = next(step)
                        yield index * total + done, len(steps) * total
                except StopIteration as finished:
                    skipped += finished.value[2]
            return changes, touched, skipped
        operation = passes()
        error = None
        result = None
        try:
            result = self._run_with_progress(f"{verb}: {volume:,} blocks...", operation, cancel=True)
        except Exception as problem:  # keep what was written undoable; never crash
            error = problem
        self._save_edited_chunks(touched)
        if changes:
            self.undo_stack.append(self._settled(changes))
            self.redo_stack.clear()
        skipped = result[2] if result else 0
        note = f" · {skipped} sections skipped (too many block types)" if skipped else ""
        if error is not None:
            self.status = (f"{verb} stopped part-way ({len(changes):,} blocks changed, Ctrl+Z undoes them): "
                           f"{type(error).__name__}: {error}")
            self._show_error(f"{verb} stopped", f"{type(error).__name__}: {error}\n\n"
                             f"{len(changes):,} blocks were changed; Ctrl+Z undoes them.")
        elif result is None:
            self.status = f"{verb} cancelled · {len(changes):,} blocks changed so far (Ctrl+Z undoes them)"
        elif changes:
            self.status = f"{verb}: changed {len(changes):,} blocks · Ctrl+Z to undo{note}"
        else:
            self.status = f"{verb}: no blocks changed{note}"
        return bool(changes)

    def _save_edited_chunks(self, chunks, text="Saving changes..."):
        """Write edited chunks back to their regions and rebuild their meshes;
        a progress bar when there are many."""
        chunks = list(chunks)

        def saved(chunk):
            self._invalidate_chunk_mesh((chunk.chunk_x, chunk.chunk_z))
        operation = save_iter(chunks, saved)
        if len(chunks) > 64:
            self._run_with_progress(text, operation)
        else:
            for _ in operation:
                pass

    def _fill_selection(self, state):
        verb = "Delete" if state.name in AIR_NAMES else "Fill"
        self._box_edit(lambda _block: state, verb)

    def _invalidate_chunk_mesh(self, key):
        self.mesh_revisions[key] = self.mesh_revisions.get(key, 0) + 1
        self.edit_revision += 1
        self.aim_cache_key = None
        self.empty_meshes.discard(key)
        if self.world is not None:
            with self.world._regions_lock:
                self.world._render_boundary_cache.pop((self.dimension, key[0], key[1]), None)
        self._evict_mesh(key, requeue=True)
        self.far_terrain.invalidate_chunk(self.dimension, key[0], key[1])
        for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            neighbor = (key[0] + dx, key[1] + dz)
            if neighbor in self.mesh_cache:
                self._evict_mesh(neighbor, requeue=True)
            elif neighbor in self.mesh_jobs:
                self.mesh_revisions[neighbor] = self.mesh_revisions.get(neighbor, 0) + 1
                if neighbor not in self.mesh_priority_keys:
                    self.mesh_priority_queue.append(neighbor)
                    self.mesh_priority_keys.add(neighbor)

    # ---- Copy (MCEdit's copySelection: progress, then the copy stack) ----

    MAX_COPY_BLOCKS = 16_000_000

    def _edit_chunk(self, chunk_x, chunk_z):
        key = (self.dimension, chunk_x, chunk_z)
        chunk = self._edit_chunks.get(key)
        if chunk is None:
            chunk = self.world.open_chunk(chunk_x, chunk_z, self.dimension)
            if chunk is not None:
                self._edit_chunks[key] = chunk
        return chunk

    def _run_with_progress(self, text, iterator, cancel=False):
        """MCEdit's showProgress: run a long operation while the window keeps
        drawing a message with a percentage bar. Esc cancels when allowed
        (returns None). The operation's result is the generator's return value."""
        self._release_camera_capture()
        last_draw = 0.0
        kept_events = []
        self.progress = (text, 0.0, cancel)
        try:
            while True:
                try:
                    done, total = next(iterator)
                except StopIteration as stop:
                    return stop.value
                now = time.perf_counter()
                if now - last_draw >= 0.05:
                    last_draw = now
                    for event in pygame.event.get():
                        if cancel and event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
                            iterator.close()
                            self.status = f"{text.rstrip('.')} cancelled"
                            return None
                        if event.type not in (pygame.MOUSEMOTION, pygame.KEYDOWN, pygame.TEXTINPUT):
                            kept_events.append(event)
                    self.progress = (text, done / max(1, total), cancel)
                    self._draw()
        finally:
            self.progress = None
            for event in kept_events:
                pygame.event.post(event)

    def _draw_progress_overlay(self):
        text, fraction, cancel = self.progress
        w, h = self.size
        box_w, box_h = 460, 118
        x, y = (w - box_w) / 2, (h - box_h) / 2
        self._rect(0, 0, w, h, (0, 0, 0, 90))
        self._rect(x, y, box_w, box_h, (32, 32, 32, 245), border=(150, 150, 150))
        self._text(text, x + 20, y + 16, WHITE, 15, True)
        self._rect(x + 20, y + 52, box_w - 40, 18, (18, 18, 18), border=(110, 110, 110))
        self._rect(x + 21, y + 53, (box_w - 42) * max(0.0, min(1.0, fraction)), 16, LINK)
        self._text(f"{fraction * 100:.0f}%", x + box_w - 20, y + 80, YELLOW, 14, True, "right")
        if cancel:
            self._text("Esc to cancel", x + 20, y + 82, MUTED, 11)

    def _copy_selection(self):
        if not self.world or not self.selection_world:
            self.status = "Select a region first"
            return None
        low, high = self.selection_world
        volume = (high[0] - low[0] + 1) * (high[1] - low[1] + 1) * (high[2] - low[2] + 1)
        if volume > self.MAX_COPY_BLOCKS:
            self.status = f"Selection is too large to copy ({volume:,} blocks; limit {self.MAX_COPY_BLOCKS:,})"
            return None
        self._unfocus_field()
        schematic = self._extract(low, high, f"Copying {volume:,} blocks...")
        if schematic is None:
            return None
        self._add_copied_schematic(schematic)
        width, height, length = schematic.size
        mobs = f" and {len(schematic.entities)} entities" if schematic.entities else ""
        self.status = (f"Copied {volume:,} blocks{mobs} ({width}W × {length}L × {height}H) · "
                       f"Ctrl+V or click it on the right to paste")
        return schematic

    def _extract(self, low, high, label):
        """The box as a Schematic, blocks and entities (None if cancelled)."""
        schematic = self._mask_copy(self._extract_blocks(low, high, label))
        if schematic is not None:
            try:
                schematic.entities = copy_entities_in_box(self.world, self.dimension, low, high)
            except Exception as error:  # blocks are still copied
                self.status = f"Entities not copied: {error}"
        return schematic

    def _extract_blocks(self, low, high, label):
        """The box's blocks as a Schematic (None if cancelled). From a world of
        1.12 or older, the blocks whose state depends on their neighbours
        (fences, panes, walls, stairs, doors...) get it worked out, as the game
        does on loading: those worlds do not store it, and a copy pasted into
        a newer world would keep bare posts and shapeless walls. The box is
        read one block larger (and one higher, for walls) so the blocks at its
        edges see their neighbours, then cut back."""
        from daiku.world.legacy_chunks import NumericCodec
        if not isinstance(getattr(self.world, "codec", None), NumericCodec):
            return self._run_with_progress(label, extract_iter(self._edit_chunk, low, high), cancel=True)
        outer_low = (low[0] - 1, low[1], low[2] - 1)
        outer_high = (high[0] + 1, high[1] + 1, high[2] + 1)
        schematic = self._run_with_progress(label, extract_iter(self._edit_chunk, outer_low, outer_high),
                                            cancel=True)
        if schematic is None:
            return None
        from daiku.editing.shapes import update_shapes
        update_shapes(schematic, self.minecraft_textures.block_shapes if self.minecraft_textures else None)
        width, height, length = (high[i] - low[i] + 1 for i in range(3))
        schematic.blocks = np.ascontiguousarray(schematic.blocks[:height, 1:1 + length, 1:1 + width])
        schematic.block_entities = [((x - 1, y, z - 1), tag) for (x, y, z), tag in schematic.block_entities
                                    if 1 <= x <= width and y < height and 1 <= z <= length]
        schematic.origin = tuple(low)
        return schematic

    def _add_copied_schematic(self, schematic):
        """MCEdit's addCopiedSchematic: newest first, at most max_copies."""
        self.copy_stack.insert(0, schematic)
        for dropped in self.copy_stack[self.max_copies:]:
            self._drop_schematic_list(dropped)
        del self.copy_stack[self.max_copies:]
        self.copy_panel_page = 0

    def _delete_copied_schematic(self, schematic):
        self.copy_stack = [item for item in self.copy_stack if item is not schematic]
        self._drop_schematic_list(schematic)
        if self.paste_source is schematic:
            self._end_paste()
        self.status = "Copy deleted"

    def _save_copied_schematic(self, schematic):
        """MCEdit's Save on a copy: export it to a file."""
        self._export_schematic(schematic, schematic.name or "copy")

    # ---- Import / Export (MCEdit's Import tool and the Select tool's Export) ----

    # Save dialog choices; the first is the default.
    EXPORT_TYPES = (("Sponge schematic (WorldEdit) .schem", ".schem"), ("Litematica .litematic", ".litematic"),
                    ("Minecraft structure .nbt", ".nbt"), ("MCEdit schematic (1.12 and older) .schematic", ".schematic"))

    def _schematic_folder(self):
        """Where Import / Export / the library start: the folder used last
        this session, else the one chosen in Options, else MCEdit's
        Documents/MCEdit/Schematics."""
        if self.schematic_dir and Path(self.schematic_dir).is_dir():
            return str(self.schematic_dir)
        return str(self._configured_schematic_folder())

    def _configured_schematic_folder(self) -> Path:
        chosen = self.options.get("schematic_folder", "")
        if chosen and Path(chosen).is_dir():
            return Path(chosen)
        return self._default_schematic_folder()

    @staticmethod
    def _default_schematic_folder() -> Path:
        mcedit = Path.home() / "Documents" / "MCEdit" / "Schematics"
        return mcedit if mcedit.is_dir() else Path.home()

    def _import_schematic(self):
        if not self.world:
            self.status = "Open a world first"
            return
        self._release_camera_capture()
        root = tk.Tk()
        root.withdraw()
        try:
            path = filedialog.askopenfilename(parent=root, title=tr("Import"), initialdir=self._schematic_folder(),
                                              filetypes=[(tr(a), b) for a, b in SCHEMATIC_FILE_TYPES] + [(tr("All files"), "*.*")])
        finally:
            root.destroy()
        if not path:
            return
        path = Path(path)
        self.schematic_dir = path.parent

        def job():
            yield 0, 1
            return load_schematic_file(path, self.minecraft_textures.block_shapes)
        try:
            result = self._run_with_progress(f"Importing {path.name}...", job())
        except Exception as error:
            self._show_error("Import failed", f"{path.name}\n\n{type(error).__name__}: {error}")
            self.status = f"Import failed: {error}"
            return
        schematic, report = result
        schematic.name = path.stem
        self._add_copied_schematic(schematic)
        self._start_paste(schematic)
        width, height, length = schematic.size
        notes = f" · {'; '.join(report.notes)}" if report.notes else ""
        self.status = (f"Imported {path.name} ({report.format}, {width}W × {length}L × {height}H) · "
                       f"click to place, Enter to paste{notes}")

    def _export_selection(self):
        """MCEdit's Export: copy the selection straight to a file."""
        if not self.world or not self.selection_world:
            self.status = "Select a region to export first"
            return
        low, high = self.selection_world
        volume = (high[0] - low[0] + 1) * (high[1] - low[1] + 1) * (high[2] - low[2] + 1)
        if volume > self.MAX_COPY_BLOCKS:
            self.status = f"Selection is too large to export ({volume:,} blocks; limit {self.MAX_COPY_BLOCKS:,})"
            return
        self._unfocus_field()
        schematic = self._extract(low, high, f"Reading {volume:,} blocks...")
        if schematic is not None:
            self._export_schematic(schematic, self.world.name if self.world else "export")

    def _export_schematic(self, schematic, default_name):
        self._release_camera_capture()
        root = tk.Tk()
        root.withdraw()
        try:
            chosen = tk.StringVar(root, value=self.EXPORT_TYPES[0][0])
            path = filedialog.asksaveasfilename(
                parent=root, title=tr("Export"), initialdir=self._schematic_folder(), initialfile=default_name,
                defaultextension=".schem", typevariable=chosen,
                filetypes=[(label, "*" + ext) for label, ext in self.EXPORT_TYPES])
            picked = chosen.get()
        finally:
            root.destroy()
        if not path:
            return
        path = Path(path)
        extensions = [ext for _label, ext in self.EXPORT_TYPES]
        if path.suffix.lower() not in extensions:
            # No (or another) extension typed: use the file type chosen in the dialog.
            ext = next((ext for label, ext in self.EXPORT_TYPES if label == picked), ".schem")
            path = path.with_name(path.name + ext)
        self.schematic_dir = path.parent
        # Copies from older worlds hold today's block names (legacy_chunks).
        data_version = int(self.world.data_version) if self.world and not self.world.legacy else 4671

        def job():
            yield 0, 1
            return save_schematic_file(schematic, path, data_version)
        try:
            report = self._run_with_progress(f"Exporting {path.name}...", job())
        except Exception as error:
            self._show_error("Export failed", f"{path.name}\n\n{type(error).__name__}: {error}")
            self.status = f"Export failed: {error}"
            return
        notes = f" · {'; '.join(report.notes)}" if report.notes else ""
        self.status = f"Exported {path.name} ({report.format}){notes}"
        if report.notes:
            self._show_info("Export", f"{path.name}\n\n" + "\n".join(report.notes))

    def _cut_selection(self):
        if self._copy_selection() is not None:
            self._fill_selection(BlockState("minecraft:air"))

    # ---- Paste tool (MCEdit's clone/import tool) ----

    def _start_paste(self, schematic=None):
        if not self.world:
            return
        schematic = schematic or (self.copy_stack[0] if self.copy_stack else None)
        if schematic is None:
            self.status = "Nothing copied yet · select a region and press Ctrl+C"
            return
        self._end_paste(keep_tool=True)
        self.paste_source = schematic
        self.paste_schematic = schematic.shared_copy()
        # A copy pasted before comes back the way it was turned then (for this session).
        owner, remembered = self.paste_turns_memory.get(id(schematic), (None, []))
        if owner is None or owner() is not schematic:  # an id reused by another copy
            remembered = []
        self.paste_turns = []
        self.paste_turn_source = None
        for kind in remembered:
            self._transform_paste(kind)
        if self.active_tool != "paste":
            self._set_tool("paste")
        self.paste_hover = self._paste_reticle(pygame.mouse.get_pos())
        width, height, length = self.paste_schematic.size
        self.status = (f"Paste {width}W × {length}L × {height}H · click in the world to place it · "
                       f"E rotate · R roll · F flip · G mirror" + (" · turned as last pasted" if remembered else ""))

    def _end_paste(self, keep_tool=False):
        if self.paste_schematic is not None:
            self._drop_schematic_list(self.paste_schematic)
        self.paste_source = self.paste_schematic = None
        self.paste_turn_source = None
        self.paste_free_base, self.paste_free_angle = None, 0
        self.paste_free_x = self.paste_free_z = 0
        self.paste_align = self.paste_align_hover = None
        self.paste_dest = self.paste_hover = None
        self.paste_clone_origin = None
        self.paste_repeat = 1
        self.paste_drag = None
        self.paste_hover_face = None
        self.paste_nudge_held = False
        if not keep_tool and self.active_tool == "paste":
            self.active_tool = "select"

    def _pick_up_paste(self):
        """Esc / double-click as a button: the copy follows the cursor again."""
        if self.paste_dest is None:
            self.status = "Not set down yet · click in the world to place it"
            return
        self.paste_dest = None
        self.paste_hover_face = None
        self.status = "Picked up · click to set it down"

    def _paste_reticle(self, pos):
        """Low corner that puts the object's bottom centre on the block under
        the cursor (MCEdit's getReticleOrigin for the top face)."""
        if self.paste_schematic is None or not self._is_scene_point(pos):
            return None
        width, height, length = self.paste_schematic.size
        hit = None if self.air_aim and not self.top_view else self._pick_block(pos)
        if hit is None and not self.top_view:
            # In the air: the copy's middle at its float distance (big copies further off).
            origin, direction = self._screen_ray(pos)
            distance = self._paste_air_distance()
            middle = [math.floor(origin[i] + direction[i] * distance) for i in range(3)]
            low_y, high_y = WORLD_HEIGHT.get(self.dimension, (-64, 319))
            y = max(low_y, min(high_y - height + 1, middle[1] - height // 2))
            return (middle[0] - width // 2, y, middle[2] - length // 2)
        if hit is None:
            return None
        low_y, high_y = WORLD_HEIGHT.get(self.dimension, (-64, 319))
        y = max(low_y, min(high_y - height + 1, hit[1] + 1))
        return (hit[0] - width // 2, y, hit[2] - length // 2)

    def _paste_place(self, pos):
        origin = self._paste_reticle(pos)
        if origin is None:
            self.status = "Aim at a block to place the copy"
            return
        self.paste_dest = origin
        self.status = (f"Placed at {origin[0]}, {origin[1]}, {origin[2]} · drag it to reposition · "
                       f"double-click picks it up · Enter to paste")

    def _paste_mouse_down(self, pos):
        """MCEdit's clone tool: the first click sets the object down; then a
        click on it starts a drag, a double-click picks it up, and a click
        elsewhere sets it down there."""
        if self.paste_align is not None:
            self._align_click(pos)
            return
        if self.paste_dest is None:
            self._paste_place(pos)
            self.paste_last_click = pygame.time.get_ticks()
            return
        now = pygame.time.get_ticks()
        double = now - self.paste_last_click < 400
        self.paste_last_click = now
        if double:
            self.paste_dest = None
            self.paste_hover_face = None
            self.paste_hover = self._paste_reticle(pos)
            self.status = "Picked up · click to set it down"
            return
        hit = self._paste_face_under(pos)
        if hit is None:
            self._paste_place(pos)
            return
        axis, side, point = hit
        self.paste_drag = {"axis": axis, "side": side, "start": point, "dest": self.paste_dest,
                           "lift": 0, "pos": pos}
        self.paste_hover_face = (axis, side)
        plane, third = self._FACE_MOVES[axis]
        self.status = f"Moving along {plane} · wheel: {third} · hold Ctrl for one axis"

    def _paste_face_under(self, pos):
        """(axis, side, hit point) of the placed object's face under the cursor."""
        if self.paste_dest is None or self.paste_schematic is None:
            return None
        origin, direction = self._screen_ray(pos)
        low = self.paste_dest
        high = tuple(low[i] + self.paste_schematic.size[i] for i in range(3))
        enter, leave, face = -math.inf, math.inf, None
        for axis in range(3):
            o, d = origin[axis], direction[axis]
            if abs(d) < 1e-9:
                if not low[axis] <= o <= high[axis]:
                    return None
                continue
            near, far, side = (low[axis] - o) / d, (high[axis] - o) / d, 0
            if near > far:
                near, far, side = far, near, 1
            if near > enter:
                enter, face = near, (axis, side)
            leave = min(leave, far)
        if face is None or enter < 0 or leave < enter:
            return None
        return face[0], face[1], tuple(origin[i] + direction[i] * enter for i in range(3))

    # Which way a face drags: the two axes of its plane, and the wheel's axis.
    _FACE_MOVES = {0: ("Y and Z", "X"), 1: ("X and Z", "Y"), 2: ("X and Y", "Z")}

    def _paste_hover_face_at(self, pos):
        """Light the face under the cursor (as the selection's resize faces)
        and say which axes dragging it moves along."""
        hit = self._paste_face_under(pos) if self._is_scene_point(pos) else None
        face = hit[:2] if hit else None
        if face != self.paste_hover_face:
            self.paste_hover_face = face
            if face is not None:
                plane, third = self._FACE_MOVES[face[0]]
                name = ("−X", "+X", "−Y", "+Y", "−Z", "+Z")[face[0] * 2 + face[1]]
                self.status = (f"{name} face · drag to move along {plane} · "
                               f"wheel while dragging: {third}")

    def _paste_drag_update(self, pos):
        drag = self.paste_drag
        drag["pos"] = pos
        axis, start = drag["axis"], drag["start"]
        origin, direction = self._screen_ray(pos)
        if abs(direction[axis]) < 1e-6:
            return
        t = (start[axis] - origin[axis]) / direction[axis]
        if t <= 0:
            return  # the plane is behind the camera from here
        point = [origin[i] + direction[i] * t for i in range(3)]
        delta = [math.floor(point[i]) - math.floor(start[i]) for i in range(3)]
        delta[axis] = 0
        if pygame.key.get_mods() & pygame.KMOD_CTRL:
            # MCEdit's "snap clone to axis": only the larger in-plane move.
            keep = max((i for i in range(3) if i != axis), key=lambda i: abs(delta[i]))
            delta = [delta[i] if i == keep else 0 for i in range(3)]
        # A ray almost parallel to the plane would throw the object far away.
        delta = [max(-512, min(512, value)) for value in delta]
        delta[axis] = drag["lift"]
        self._set_paste_dest(tuple(drag["dest"][i] + delta[i] for i in range(3)))

    def _paste_drag_lift(self, direction):
        """Mouse wheel while dragging: along the face's normal (wheel up pulls
        the grabbed face outwards)."""
        drag = self.paste_drag
        drag["lift"] += direction if drag["side"] == 1 else -direction
        self._paste_drag_update(drag["pos"])

    def _paste_drag_end(self):
        self.paste_drag = None
        self._paste_hover_face_at(pygame.mouse.get_pos())
        if self.paste_dest is not None:
            x, y, z = self.paste_dest
            self.status = f"Moved to {x}, {y}, {z} · Enter to paste"

    def _set_paste_dest(self, dest):
        low_y, high_y = WORLD_HEIGHT.get(self.dimension, (-64, 319))
        height = self.paste_schematic.size[1]
        x, y, z = dest
        self.paste_dest = (x, max(low_y, min(high_y - height + 1, y)), z)

    def _paste_nudge_key(self, key):
        """Nudge button held: W/S/A/D move one block along the axis nearest
        to the camera's forward/right, Space/Shift up/down (MCEdit)."""
        if key in (pygame.K_SPACE, pygame.K_LSHIFT, pygame.K_RSHIFT):
            self._nudge_paste(1, 1 if key == pygame.K_SPACE else -1)
            return
        yaw = math.radians(self.yaw)
        forward, right = (math.sin(yaw), -math.cos(yaw)), (math.cos(yaw), math.sin(yaw))
        vector = {pygame.K_w: forward, pygame.K_d: right}.get(key)
        sign = 1
        if vector is None:
            vector, sign = (forward, -1) if key == pygame.K_s else (right, -1)
        if abs(vector[0]) >= abs(vector[1]):
            self._nudge_paste(0, sign * (1 if vector[0] > 0 else -1))
        else:
            self._nudge_paste(2, sign * (1 if vector[1] > 0 else -1))

    def _paste_key(self, key):
        if key in (pygame.K_RETURN, pygame.K_KP_ENTER):
            self._confirm_paste()
        elif key == pygame.K_ESCAPE:
            if self.paste_align is not None:
                self._cancel_align()
            elif self.paste_dest is not None:
                self.paste_dest = None  # MCEdit's pick up
                self.paste_hover_face = None
                self.status = "Picked up · click to place it again"
            else:
                self._end_paste()
                self.status = "Paste cancelled"
        elif key == pygame.K_e:
            self._transform_paste("rotate")
        elif key == pygame.K_r:
            self._transform_paste("roll")
        elif key == pygame.K_t:
            self._transform_paste("roll_z")
        elif key in (pygame.K_LEFTBRACKET, pygame.K_RIGHTBRACKET):
            if not self.paste_free_on:
                self._toggle_free_angle()
            self._step_free_angle(1 if key == pygame.K_RIGHTBRACKET else -1)
        elif key == pygame.K_f:
            self._transform_paste("flip")
        elif key == pygame.K_g:
            self._transform_paste("mirror")
        elif key == pygame.K_1:
            self._toggle_paste_option("air")
        elif key == pygame.K_2:
            self._toggle_paste_option("water")

    def _transform_paste(self, kind):
        if self.paste_schematic is None:
            return
        if kind == "mirror":
            # MCEdit mirrors along the axis that runs left-right on screen.
            yaw = self.yaw % 360
            kind = "mirror_z" if (45 <= yaw < 135 or 225 <= yaw < 315) else "mirror_x"
        old = self.paste_schematic
        self.paste_turns.append(kind)
        self.paste_axis_flash = (kind, time.perf_counter())
        # Every turn so far, made at once to the copy as it was (one at a
        # time, a slab rolled on its side is left as it was and so never
        # ends up upside down). With an angle set, this is the copy before the angle.
        free_base = self.paste_free_base if self._free_any() else None
        if self.paste_turn_source is None:  # the first turn: the copy is still as it was
            self.paste_turn_source = self._with_default_states(free_base if free_base is not None else old)
        steps = turn_steps(self.paste_turns)
        result = self.paste_turn_source
        for step in steps:
            result = transform(result, step)
        if result is self.paste_turn_source:
            result = result.shared_copy()
        if "flip" in steps or "roll" in steps:
            # What is above/below each block changed: wall heights and posts
            # (and, rolled, which sides connect) are worked out again.
            from daiku.editing.shapes import update_shapes
            update_shapes(result, self.minecraft_textures.block_shapes, keep_sides="roll" not in steps)
        if free_base is not None:
            self.paste_free_base = result
            result = self._free_rotated(result) or result
        self.paste_schematic = result
        self._drop_schematic_list(old)
        if self.paste_dest is not None and kind in ("rotate", "roll", "roll_z"):
            # Keep the object centred where it was.
            ow, oh, ol = old.size
            nw, nh, nl = self.paste_schematic.size
            x, y, z = self.paste_dest
            self.paste_dest = (x + (ow - nw) // 2, y, z + (ol - nl) // 2)
        width, height, length = self.paste_schematic.size
        label = {"rotate": "Turned 90° around Y (up axis): its north side now faces west",
                 "roll": "Rolled 90° around X (east-west axis): its top now faces south",
                 "roll_z": "Rolled 90° around Z (north-south axis): its top now faces west",
                 "flip": "Flipped upside down",
                 "mirror_x": "Mirrored east ↔ west", "mirror_z": "Mirrored north ↔ south"}[kind]
        self.status = f"{label} · {width}W × {length}L × {height}H"

    _TURNED_KEYS = frozenset({"facing", "half", "type", "face", "attachment", "axis", "rotation", "hinge",
                              "orientation", "vertical_direction", "hanging", "shape"})

    def _with_default_states(self, schematic):
        """The copy with each block's missing state filled in with the game's
        default (a slab written as just "oak_slab" is a bottom slab), so a
        turn has something to turn: such a slab flipped becomes a top slab."""
        from daiku.render.block_models import choose_defaults
        values = getattr(self.minecraft_textures, "block_property_values", None) or {}
        palette, changed = [], False
        for state in schematic.palette:
            known = values.get(state.name)
            if known:
                props = dict(state.properties)
                for key, value in choose_defaults(state.name, known).items():
                    # Only what a turn changes: a default such as leaves'
                    # persistent=false must not be written where it was left out.
                    if key not in props and value is not None and key in self._TURNED_KEYS:
                        props[key] = value
                        changed = True
                state = BlockState(state.name, tuple(sorted(props.items())))
            palette.append(state)
        if not changed:
            return schematic
        return Schematic(schematic.blocks, palette, schematic.block_entities, schematic.origin,
                         schematic.version + 1, schematic.name, entities=schematic.entities)

    def _remember_paste_turns(self, source, turns):
        """Keeps how a copy was turned when pasted, shortest form, for copies still in the list."""
        short = []
        for kind in turns:
            short.append(kind)
            run = 4 if kind in ("rotate", "roll", "roll_z") else 2
            if len(short) >= run and all(k == kind for k in short[-run:]):
                del short[-run:]  # a full turn (or a double flip/mirror) is no turn
        alive = {id(item) for item in self.copy_stack}
        self.paste_turns_memory = {key: value for key, value in self.paste_turns_memory.items() if key in alive}
        if id(source) in alive:
            self.paste_turns_memory[id(source)] = (weakref.ref(source), short)

    def _replace_in_paste(self):
        """Every state of the Find block in the copy becomes the Replace-with
        block, keeping the properties both have (facing, half...)."""
        schematic = self.paste_schematic
        if schematic is None:
            return
        find, target = self.paste_replace["paste_find"], self.paste_replace["paste_with"]
        used = set(np.unique(schematic.blocks).tolist())
        properties = self.minecraft_textures.block_properties
        palette, count = list(schematic.palette), 0
        for i, state in enumerate(palette):
            if state.name != find.name:
                continue
            new = brushes.replacement_for(state, find, target, any_subtype=True, keep_data=True,
                                          block_properties=properties)
            if new is not None and new != state:
                palette[i] = new
                if i in used:
                    count += int((schematic.blocks == i).sum())
        if not count:
            self.status = f"No {self._block_display_name(find.name)} in this copy"
            return
        old = self.paste_schematic
        # Only the palette changes: the blocks array is shared (it is never written in place).
        self.paste_schematic = Schematic(old.blocks, palette, old.block_entities, old.origin,
                                         old.version + 1, old.name, entities=old.entities)
        self._drop_schematic_list(old)
        if self.paste_free_base is not None:
            # The copy before the angle gets the same change (for the next angle).
            base = self.paste_free_base
            base_palette = list(base.palette)
            for i, state in enumerate(base_palette):
                if state.name == find.name:
                    new = brushes.replacement_for(state, find, target, any_subtype=True, keep_data=True,
                                                  block_properties=properties)
                    if new is not None:
                        base_palette[i] = new
            self.paste_free_base = Schematic(base.blocks, base_palette, base.block_entities, base.origin,
                                             base.version + 1, base.name, entities=base.entities)
        if self.paste_turn_source is not None:
            # And the copy before the turns (turned again from it next time).
            src = self.paste_turn_source
            src_palette = [(brushes.replacement_for(state, find, target, any_subtype=True, keep_data=True,
                                                    block_properties=properties) or state)
                           if state.name == find.name else state for state in src.palette]
            self.paste_turn_source = Schematic(src.blocks, src_palette, src.block_entities, src.origin,
                                               src.version + 1, src.name, entities=src.entities)
        self.status = (f"Replaced {count:,} {self._block_display_name(find.name)} with "
                       f"{self._block_display_name(target.name)} in the copy")

    def _toggle_paste_option(self, option):
        if option == "air":
            self.paste_copy_air = not self.paste_copy_air
            self.status = "Copy Air on" if self.paste_copy_air else "Copy Air off: air keeps what is there"
        else:
            self.paste_copy_water = not self.paste_copy_water
            self.status = "Copy Water on" if self.paste_copy_water else "Copy Water off"

    def _nudge_paste(self, axis, step):
        if self.paste_dest is None:
            if self.paste_hover is None:
                self.status = "Place the copy first (click in the world)"
                return
            self.paste_dest = self.paste_hover  # MCEdit sets it down where it is
        dest = list(self.paste_dest)
        dest[axis] += step
        self._set_paste_dest(tuple(dest))
        x, y, z = self.paste_dest
        self.status = f"Moved to {x}, {y}, {z}"

    def _confirm_paste(self):
        schematic, dest = self.paste_schematic, self.paste_dest
        if schematic is None:
            return
        if dest is None:
            self.status = "Click in the world to place the copy first"
            return
        targets = self._paste_targets(dest)
        parts = []
        error = None
        skipped = 0
        written = 0
        added = 0
        for number, target in enumerate(targets):
            changes, touched = BulkChanges(), set()
            operation = paste_iter(self._edit_chunk, schematic, target, self.paste_copy_air,
                                   self.paste_copy_water, WORLD_HEIGHT.get(self.dimension, (-64, 319)),
                                   changes, touched)
            text = (f"Pasting {schematic.volume:,} blocks..." if len(targets) == 1
                    else f"Pasting copy {number + 1} of {len(targets)}...")
            try:
                _changes, _touched, more = self._run_with_progress(text, operation)
                skipped += more
            except Exception as problem:  # keep what was written undoable; never crash
                error = problem
            self._save_edited_chunks(touched)
            written += len(changes)
            if changes:
                parts.append(changes)
            if schematic.entities and error is None:
                try:
                    mob_changes, shown = paste_entities(self.world, self.dimension, schematic.entities, target,
                                                        WORLD_HEIGHT.get(self.dimension, (-64, 319)))
                    for (chunk_x, chunk_z), positions in shown.items():
                        if self.entity_index is not None:
                            self.entity_index.set_chunk(chunk_x, chunk_z, positions)
                    if mob_changes:
                        parts.append(mob_changes)
                        added += mob_changes.added
                except Exception as problem:
                    error = problem
            if error is not None:
                break
        dest = targets[-1]
        if parts:
            self.undo_stack.append(self._settled(parts[0] if len(parts) == 1 else CombinedChange(parts)))
            self.redo_stack.clear()
        if self.paste_source is not None:
            self._remember_paste_turns(self.paste_source, self.paste_turns)
        width, height, length = schematic.size
        # The pasted box becomes the selection, and the tool is put down (MCEdit).
        self._set_selection((tuple(dest), (dest[0] + width - 1, dest[1] + height - 1, dest[2] + length - 1)))
        self.selection_committed = self.selection_world  # part of the paste step
        self._end_paste()
        self._set_tool("select")
        note = f" · {skipped} sections skipped (too many block types)" if skipped else ""
        if added:
            note = f" · {added} entities{note}"
        copies = f" ({len(targets)} copies)" if len(targets) > 1 else ""
        self.status = (f"Pasted{copies} · changed {written:,} blocks{note} · Ctrl+Z to undo" if parts
                       else f"Pasted · nothing changed (same blocks already there){note}")
        if error is not None:
            self.status = (f"Paste stopped part-way ({written:,} blocks written, Ctrl+Z undoes them): "
                           f"{type(error).__name__}: {error}")
            self._show_error("Paste stopped", f"{type(error).__name__}: {error}\n\n"
                             f"{written:,} blocks were written; Ctrl+Z undoes them.")

    # ---- Copy previews: display lists for the paste ghost and thumbnails ----

    def _schematic_list(self, schematic):
        """Vertex buffers (textured vbo, count, plain vbo, count) of a copy's
        preview, used by its thumbnail and the paste ghost; None while they
        are being built. The quads are made on a worker thread: for a big
        copy that takes about a second, which used to freeze the frame after
        Ctrl+C, and again after Ctrl+V. Schematics with the same content (the
        paste tool's working copy and the copy it came from) share them."""
        key = schematic.mesh_key
        entry = self.schematic_lists.get(key)
        if entry is None:
            entry = {"users": set(), "buffers": None,
                     "future": self.preview_executor.submit(self._build_schematic_quads, schematic)}
            self.schematic_lists[key] = entry
        entry["users"].add(id(schematic))
        if entry["buffers"] is None:
            if not entry["future"].done():
                return None
            try:
                quads = entry["future"].result()
            except Exception:
                quads = None
            entry["buffers"] = self._upload_schematic_quads(quads)
        return entry["buffers"]

    def _upload_schematic_quads(self, quads):
        buffers = []
        for array in (quads if quads is not None else ((), ())):
            if len(array):
                vbo = int(glGenBuffers(1))
                glBindBuffer(GL_ARRAY_BUFFER, vbo)
                data = np.ascontiguousarray(array, dtype=np.float32)
                glBufferData(GL_ARRAY_BUFFER, data.nbytes, data, GL_STATIC_DRAW)
                buffers += [vbo, len(array)]
            else:
                buffers += [0, 0]
        glBindBuffer(GL_ARRAY_BUFFER, 0)
        return tuple(buffers)

    def _call_schematic_list(self, buffers):
        tex = self.minecraft_textures
        textured, textured_count, plain, plain_count = buffers
        glEnableClientState(GL_VERTEX_ARRAY)
        glEnableClientState(GL_COLOR_ARRAY)
        if textured_count and tex.atlas_id is not None:
            glBindBuffer(GL_ARRAY_BUFFER, textured)
            glEnableClientState(GL_TEXTURE_COORD_ARRAY)
            glVertexPointer(3, GL_FLOAT, 32, ctypes.c_void_p(0))
            glTexCoordPointer(2, GL_FLOAT, 32, ctypes.c_void_p(12))
            glColorPointer(3, GL_FLOAT, 32, ctypes.c_void_p(20))
            glEnable(GL_TEXTURE_2D)
            glBindTexture(GL_TEXTURE_2D, tex.atlas_id)
            glEnable(GL_ALPHA_TEST)
            glAlphaFunc(GL_GREATER, 0.1)
            glDrawArrays(GL_QUADS, 0, textured_count)
            glDisable(GL_ALPHA_TEST)
            glDisable(GL_TEXTURE_2D)
            glDisableClientState(GL_TEXTURE_COORD_ARRAY)
        if plain_count:
            glBindBuffer(GL_ARRAY_BUFFER, plain)
            glVertexPointer(3, GL_FLOAT, 32, ctypes.c_void_p(0))
            glColorPointer(3, GL_FLOAT, 32, ctypes.c_void_p(20))
            glDrawArrays(GL_QUADS, 0, plain_count)
        glBindBuffer(GL_ARRAY_BUFFER, 0)
        glDisableClientState(GL_COLOR_ARRAY)
        glDisableClientState(GL_VERTEX_ARRAY)

    def _build_schematic_quads(self, schematic):
        """Runs on the preview worker thread: CPU work only, no GL calls."""
        tex = self.minecraft_textures
        def model_info(state):
            # Fences, stairs, slabs, doors... keep their real shape in the ghost too.
            if tex.block_shapes.get(state.name) != "model" or tex.atlas_id is None:
                return None
            quads = state_quads(tex.block_models, state.name, state.properties, tex.regions, tex.white_uv)
            if quads is None:
                return None
            tint = tint_color(state.name, dict(state.properties))
            if tint is None:
                kind = "foliage" if state.name.endswith(("_leaves", ":vine")) else "grass"
                tint = self._LEAF_TINTS.get(state.name) or self._ICON_TINTS[kind]
            return quads, tuple(c / 255.0 for c in tint)

        return schematic_quads(
            schematic, self._icon_face,
            lambda name: tex.block_shapes.get(name) == "cross", _block_color, model_info)

    def _drop_schematic_list(self, schematic):
        """This schematic no longer needs its preview; the buffers go when
        no schematic with the same content uses them."""
        entry = self.schematic_lists.get(schematic.mesh_key)
        if entry is None:
            return
        entry["users"].discard(id(schematic))
        if entry["users"]:
            return
        del self.schematic_lists[schematic.mesh_key]
        entry["future"].cancel()
        if entry["buffers"]:
            ids = [vbo for vbo in entry["buffers"][0::2] if vbo]
            if ids:
                glDeleteBuffers(len(ids), ids)

    @staticmethod
    def _box_lines(width, height, length):
        glBegin(GL_LINES)
        for y in (0, height):
            for a, b in (((0, 0), (width, 0)), ((width, 0), (width, length)),
                         ((width, length), (0, length)), ((0, length), (0, 0))):
                glVertex3f(a[0], y, a[1]); glVertex3f(b[0], y, b[1])
        for x, z in ((0, 0), (width, 0), (width, length), (0, length)):
            glVertex3f(x, 0, z); glVertex3f(x, height, z)
        glEnd()

    def _draw_paste_preview(self):
        if self.active_tool != "paste" or self.paste_schematic is None:
            return
        origin = self.paste_dest or self.paste_hover
        if origin is None:
            return
        schematic = self.paste_schematic
        width, height, length = schematic.size
        buffers = self._schematic_list(schematic)
        glPushMatrix()
        glTranslatef(*origin)
        glEnable(GL_DEPTH_TEST)
        if buffers is not None:
            # The object as it will look, a little see-through (MCEdit's preview).
            glEnable(GL_BLEND)
            glBlendColor(0.0, 0.0, 0.0, 0.75 if self.paste_dest else 0.55)
            glBlendFunc(GL_CONSTANT_ALPHA, GL_ONE_MINUS_CONSTANT_ALPHA)
            glEnable(GL_POLYGON_OFFSET_FILL)
            glPolygonOffset(-1.0, -1.0)
            self._call_schematic_list(buffers)
            glDisable(GL_POLYGON_OFFSET_FILL)
            glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)
        glDisable(GL_TEXTURE_2D)
        glEnable(GL_BLEND)
        glDepthMask(GL_FALSE)
        if schematic.entities and self.show_entities:
            # The copy's entities, as MCEdit's red boxes.
            positions = np.array([pos for pos, _tag in schematic.entities], dtype=np.float32)
            faces = np.ascontiguousarray((positions[:, None, :] + self._ENTITY_FACES[None]).reshape(-1, 3))
            glBindBuffer(GL_ARRAY_BUFFER, 0)
            glEnableClientState(GL_VERTEX_ARRAY)
            glColor4f(0x88 / 255, 0.0, 0.0, 0.55)
            glVertexPointer(3, GL_FLOAT, 0, faces)
            glDrawArrays(GL_QUADS, 0, len(faces))
            glDisableClientState(GL_VERTEX_ARRAY)
        glColor4f(0.55, 0.75, 1.0, 0.10)
        x1, y1, z1 = width, height, length
        glBegin(GL_QUADS)
        for quad in (((0, 0, 0), (x1, 0, 0), (x1, y1, 0), (0, y1, 0)), ((0, 0, z1), (x1, 0, z1), (x1, y1, z1), (0, y1, z1)),
                     ((0, 0, 0), (0, 0, z1), (0, y1, z1), (0, y1, 0)), ((x1, 0, 0), (x1, 0, z1), (x1, y1, z1), (x1, y1, 0)),
                     ((0, y1, 0), (x1, y1, 0), (x1, y1, z1), (0, y1, z1)), ((0, 0, 0), (x1, 0, 0), (x1, 0, z1), (0, 0, z1))):
            for vertex in quad:
                glVertex3f(*vertex)
        glEnd()
        glDepthMask(GL_TRUE)
        glDisable(GL_DEPTH_TEST)
        glLineWidth(2.0)
        glColor4f(1.0, 0.88, 0.12, 0.95) if self.paste_dest else glColor4f(1.0, 1.0, 1.0, 0.8)
        self._box_lines(width, height, length)
        face = self.paste_hover_face if self.paste_dest is not None else None
        if face is not None:
            # The face a drag grabs, in the selection's resize-face orange:
            # filled while dragging, lightly tinted while hovering.
            vertices = self._selection_face_vertices(((0, 0, 0), (width - 1, height - 1, length - 1)), face)
            glColor4f(1.0, 0.42, 0.08, 0.38 if self.paste_drag else 0.22)
            glBegin(GL_QUADS)
            for vertex in vertices:
                glVertex3f(*vertex)
            glEnd()
            glLineWidth(3.0)
            glColor4f(1.0, 0.42, 0.08, 1.0)
            glBegin(GL_LINE_LOOP)
            for vertex in vertices:
                glVertex3f(*vertex)
            glEnd()
        glLineWidth(1.0)
        glPopMatrix()
        if self.paste_dest is not None and self.paste_repeat > 1:
            # Clone's Repeat: where the further copies will go.
            glLineWidth(2.0)
            glColor4f(1.0, 0.88, 0.12, 0.55)
            for target in self._paste_targets(self.paste_dest)[1:]:
                glPushMatrix()
                glTranslatef(*target)
                self._box_lines(width, height, length)
                glPopMatrix()
            glLineWidth(1.0)
        glEnable(GL_DEPTH_TEST)

    # ---- Entities: MCEdit's red boxes (mob type is not shown) ----

    _ENTITY_FACES = np.array((
        ((0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)), ((0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)),
        ((0, 0, 0), (0, 0, 1), (0, 1, 1), (0, 1, 0)), ((1, 0, 0), (1, 0, 1), (1, 1, 1), (1, 1, 0)),
        ((0, 1, 0), (1, 1, 0), (1, 1, 1), (0, 1, 1)), ((0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1))),
        dtype=np.float32).reshape(-1, 3) - np.float32((0.5, 0.0, 0.5))
    _ENTITY_EDGES = np.array((
        (0, 0, 0), (1, 0, 0), (1, 0, 0), (1, 0, 1), (1, 0, 1), (0, 0, 1), (0, 0, 1), (0, 0, 0),
        (0, 1, 0), (1, 1, 0), (1, 1, 0), (1, 1, 1), (1, 1, 1), (0, 1, 1), (0, 1, 1), (0, 1, 0),
        (0, 0, 0), (0, 1, 0), (1, 0, 0), (1, 1, 0), (1, 0, 1), (1, 1, 1), (0, 0, 1), (0, 1, 1)),
        dtype=np.float32) - np.float32((0.5, 0.0, 0.5))

    def _delete_entities(self):
        """MCEdit's Delete Entities: remove every entity (mobs, items, armor
        stands, item frames...) inside the selection. Ctrl+Z restores them."""
        if not self.world or not self.selection_world:
            self.status = "Select a region first"
            return
        low, high = self.selection_world
        try:
            changes, left = delete_entities_in_box(self.world, self.dimension, low, high)
        except Exception as error:
            self.status = f"Delete Entities failed: {type(error).__name__}: {error}"
            return
        if not changes.removed:
            self.status = "No entities in the selection"
            return
        if self.entity_index is not None:
            for (chunk_x, chunk_z), positions in left.items():
                self.entity_index.set_chunk(chunk_x, chunk_z, positions)
        self.undo_stack.append(changes)
        self.redo_stack.clear()
        self.status = f"Deleted {changes.removed:,} entities · Ctrl+Z to undo · Ctrl+S to save"

    # ---- MCEdit's Player and Spawn tools ----

    EYE_HEIGHT = 1.62

    def _refresh_players(self):
        players = self.world.players
        self._player_skins = {}
        self.player_list = [(name, place) for name in players.names()
                            if (place := players.place(name)) is not None]
        self.spawn_place = players.spawn()
        names = [name for name, _place in self.player_list]
        if self.player_selected not in names:
            self.player_selected = names[0] if names else None
        single = dict(self.player_list).get(SINGLE_PLAYER)
        self.player_position = single.pos if single else None

    @staticmethod
    def _player_label(name):
        return name if name == SINGLE_PLAYER else f"{name[:8]}…{name[-4:]}"

    def _change_place(self, name, after):
        """Move a player (or "spawn") as one undoable step."""
        players = self.world.players
        before = players.spawn() if name == "spawn" else players.place(name)
        if before is None or before == after:
            return False
        change = PlayerChange(name, before, after)
        change.apply(players, undo=False)
        self.undo_stack.append(change)
        self.redo_stack.clear()
        self._refresh_players()
        return True

    @staticmethod
    def _ray_box(origin, direction, low, high):
        """Distance along the ray to the box, or None."""
        enter, leave = -math.inf, math.inf
        for axis in range(3):
            o, d = origin[axis], direction[axis]
            if abs(d) < 1e-9:
                if not low[axis] <= o <= high[axis]:
                    return None
                continue
            near, far = sorted(((low[axis] - o) / d, (high[axis] - o) / d))
            enter, leave = max(enter, near), min(leave, far)
        return enter if leave >= max(enter, 0.0) else None

    def _player_under(self, pos):
        origin, direction = self._screen_ray(pos)
        best = None
        for name, place in self.player_list:
            if place.dimension != self.dimension:
                continue
            x, y, z = place.pos
            t = self._ray_box(origin, direction, (x - 0.35, y, z - 0.35), (x + 0.35, y + 1.95, z + 0.35))
            if t is not None and (best is None or t < best[0]):
                best = (t, name)
        return best[1] if best else None

    def _player_scene_click(self, pos, air=None):
        """A click in the scene; ``air``: the air block at the reticle (right
        mouse held), where the player or the spawn is then put."""
        if self.active_tool == "player" and not self.player_moving:
            chosen = self._player_under(pos)
            if chosen is not None:
                self.player_selected = chosen
                self.status = f"{self._player_label(chosen)} chosen · Move, then click where it should stand"
            elif air is not None:
                self.status = "Reticle: no player there · press Move, then right mouse + click sets it down in the air"
            else:
                self.status = "Click a player to choose it · press Move to set it down somewhere else"
            return
        hit = self._pick_block(pos) if air is None else (air[0], air[1] - 1, air[2])
        if hit is None:
            self.status = "Aim at a block"
            return
        x, y, z = hit
        if self.active_tool == "spawn":
            # MCEdit's Spawn tool: a click puts the spawn on the block.
            old = self.world.players.spawn()
            if self._change_place("spawn", PlayerPlace((x, y + 1, z), old.yaw, old.pitch, self.dimension)):
                self.status = f"Spawn moved to {x}, {y + 1}, {z} · Ctrl+Z to undo · Ctrl+S to save"
            return
        name = self.player_selected
        old = dict(self.player_list).get(name)
        if old is None:
            return
        self.player_moving = False
        if self._change_place(name, PlayerPlace((x + 0.5, y + 1.0, z + 0.5), old.yaw, old.pitch, self.dimension)):
            self.status = (f"{self._player_label(name)} moved to {x}, {y + 1}, {z} · "
                           f"Ctrl+Z to undo · Ctrl+S to save")

    def _player_move_button(self):
        if self.player_selected is None:
            self.status = "This world has no player yet"
            return
        self.player_moving = not self.player_moving
        self.status = ("Click a block: the player will stand on it · Esc cancels" if self.player_moving
                       else "Move cancelled")

    def _camera_place(self, feet=True):
        x, y, z = self.camera_pos
        yaw = (self.yaw - 180.0 + 180.0) % 360.0 - 180.0  # the game's yaw: 0 = south
        return PlayerPlace((x, y - self.EYE_HEIGHT if feet else y, z), yaw, -self.pitch, self.dimension)

    def _player_to_camera(self):
        """MCEdit's Align to Camera: the player stands where the camera is,
        looking the same way."""
        name = self.player_selected
        if name is None:
            return
        self.player_moving = False
        if self._change_place(name, self._camera_place()):
            x, y, z = (round(v, 1) for v in self.camera_pos)
            self.status = f"{self._player_label(name)} moved to the camera ({x}, {y}, {z}) · Ctrl+Z to undo"

    def _goto_place(self, place, view):
        """MCEdit's Goto (camera a little behind and above, looking at it) and
        Goto View (the camera where its eyes are, looking its way)."""
        if place.dimension != self.dimension:
            self._switch_dimension(place.dimension)
        x, y, z = place.pos
        if view:
            self.camera_pos = [x, y + self.EYE_HEIGHT, z]
            self.yaw = (place.yaw + 180.0) % 360.0
            self.pitch = max(-89.0, min(89.0, -place.pitch))
        else:
            yaw = math.radians(self.yaw)
            self.pitch = -30.0
            self.camera_pos = [x - math.sin(yaw) * 6.0, y + 4.5, z + math.cos(yaw) * 6.0]
        self.top_view = False

    def _goto_player(self, view=False):
        place = dict(self.player_list).get(self.player_selected)
        if place is not None:
            self._goto_place(place, view)
            self.status = f"Camera at {self._player_label(self.player_selected)}"

    def _spawn_to_camera(self):
        x, y, z = (math.floor(v) for v in self.camera_pos)
        old = self.world.players.spawn()
        if self._change_place("spawn", PlayerPlace((x, y - 1, z), old.yaw, old.pitch, self.dimension)):
            self.status = f"Spawn moved to {x}, {y - 1}, {z} · Ctrl+Z to undo"

    ENTITIES_AFTER = 0.5  # seconds a world's first chunks have to themselves (see EntityIndex)

    def _reset_entities(self):
        """Start reading the entities of the open world's current dimension."""
        from daiku.world.entities import EntityIndex
        if self.entity_index is not None:
            self.entity_index.stop()
            self.entity_index = None
        if self.entity_list:
            glDeleteLists(self.entity_list, 1)
            self.entity_list = 0
        self.entity_list_key = None
        self.entity_count = 0
        if self.world is not None:
            try:
                directory = self.world.region_directory(self.dimension)
            except ValueError:
                return
            center = (int(self.camera_pos[0]) >> 4, int(self.camera_pos[2]) >> 4)
            self.entity_index = EntityIndex(directory, center, self.world.entities_in_chunks,
                                            self._fine_radius(),  # moves with the camera (_draw_entities)
                                            delay=self.ENTITIES_AFTER)

    def _open_entity_jar(self) -> None:
        """Open the game's jar for the mobs' and players' textures now, on a
        thread of its own. Reading its index takes 70 ms: the first frame of a
        world with a mob or a player in sight waited for that, and with it
        the first chunks."""
        jar = getattr(self.minecraft_textures, "jar_path", None)
        if jar is None or self.__dict__.get("_entity_jar_path") == jar:
            return

        def work():
            import zipfile
            try:
                archive = zipfile.ZipFile(jar)
            except (OSError, zipfile.BadZipFile):
                return
            if self.__dict__.get("_entity_jar_path") != jar:  # (not opened meanwhile by _entity_texture)
                self._entity_jar, self._entity_jar_path = archive, jar  # in this order: see there
        import threading
        threading.Thread(target=work, name="entity-jar", daemon=True).start()

    def _entity_texture(self, path):
        """GL texture of textures/entity/<path> from the game's jar (0 if missing)."""
        cache = self.__dict__.setdefault("_entity_textures", {})
        if path not in cache:
            cache[path] = 0
            jar = getattr(self.minecraft_textures, "jar_path", None)
            if jar is not None:
                try:
                    import io
                    import zipfile
                    # One open jar for all entity textures: opening it reads its
                    # whole index (~50 ms), a hitch each time a new mob kind
                    # comes into view (underground: zombies, skeletons, spiders...).
                    archive = self.__dict__.get("_entity_jar")
                    if archive is None or self.__dict__.get("_entity_jar_path") != jar:
                        archive = self._entity_jar = zipfile.ZipFile(jar)
                        self._entity_jar_path = jar
                    data = archive.read(f"assets/minecraft/textures/entity/{path}")
                    image = pygame.image.load(io.BytesIO(data), "x.png")
                    # Palette textures (sheep wool...) mark see-through pixels with a colour
                    # key; a blit onto a clear surface turns it into real transparency.
                    surface = pygame.Surface(image.get_size(), pygame.SRCALPHA)
                    surface.fill((0, 0, 0, 0))
                    surface.blit(image, (0, 0))
                    texture = glGenTextures(1)
                    glBindTexture(GL_TEXTURE_2D, texture)
                    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_NEAREST)
                    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_NEAREST)
                    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE)
                    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE)
                    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, surface.get_width(), surface.get_height(), 0,
                                 GL_RGBA, GL_UNSIGNED_BYTE, pygame.image.tostring(surface, "RGBA", False))
                    cache[path] = texture
                except (KeyError, OSError, pygame.error, ValueError, zipfile.BadZipFile):
                    cache[path] = 0
        return cache[path]

    def _draw_entities(self):
        """Mobs as in the game (models with the game's textures); other
        entities as see-through boxes of their real size; thin outlines of
        every entity's size when "Entity Outlines" is on (Show menu)."""
        from daiku.render import entity_models
        from daiku.world.entities import KINDS, VARIANTS
        index = self.entity_index
        # Show menu: Entities on = models; Entities off but Entity Outlines on =
        # see-through boxes of each entity's size (no models); both off = nothing.
        models = self.show_entities
        outlines = self.show_entity_outlines
        if not (models or outlines) or index is None:
            self.entity_records = None
            if self.entity_list:
                glDeleteLists(self.entity_list, 1)
                self.entity_list = 0
            self.entity_list_key = None
            return
        if not self.entity_list and not self.mesh_cache and self.mesh_jobs:
            # A world just opened: its first chunks come first. Building the
            # mobs' models takes as long as several frames, and they would
            # stand in the empty sky until the ground under them is drawn.
            return
        chunk_x, chunk_z = int(math.floor(self.camera_pos[0])) >> 4, int(math.floor(self.camera_pos[2])) >> 4
        # Capped: past the surface tiles entities would float over the far terrain.
        radius = (min(self.view_distance, 32) * 4 if self.top_view
                  else self._fine_radius())
        index.want(chunk_x, chunk_z, radius)  # read only around the camera
        key = (index.version, chunk_x, chunk_z, radius, outlines, models)
        if key != self.entity_list_key:
            self.entity_list_key = key
            if self.entity_list:
                glDeleteLists(self.entity_list, 1)
                self.entity_list = 0
            records = index.records_near(chunk_x, chunk_z, radius)
            self.entity_records = records
            self.entity_count = len(records)
            if len(records):
                if models:
                    groups, plain = entity_models.build(records, KINDS, VARIANTS)
                else:  # boxes only, for every entity
                    groups, plain = {}, np.arange(len(records))
                self.entity_plain = set(plain.tolist())
                textures = {path: self._entity_texture(path) for path in groups}  # before the list
                lows, highs = entity_models.hitboxes(records, KINDS)
                box_rgb = np.array([entity_models.box_color(KINDS[k]) for k in records["kind"]], dtype=np.float32)
                self.entity_list = glGenLists(1)
                glBindBuffer(GL_ARRAY_BUFFER, 0)
                glNewList(self.entity_list, GL_COMPILE)
                glEnableClientState(GL_VERTEX_ARRAY)
                # The models, solid, with the game's textures.
                glEnable(GL_TEXTURE_2D)
                glEnable(GL_ALPHA_TEST)
                glAlphaFunc(GL_GREATER, 0.1)
                glDisable(GL_BLEND)
                glDepthMask(GL_TRUE)
                glEnableClientState(GL_TEXTURE_COORD_ARRAY)
                glEnableClientState(GL_COLOR_ARRAY)
                for path, (xyz, uv, rgba) in groups.items():
                    if not textures[path]:
                        continue
                    glBindTexture(GL_TEXTURE_2D, textures[path])
                    glVertexPointer(3, GL_FLOAT, 0, np.ascontiguousarray(xyz))
                    glTexCoordPointer(2, GL_FLOAT, 0, np.ascontiguousarray(uv))
                    glColorPointer(4, GL_FLOAT, 0, np.ascontiguousarray(rgba))
                    glDrawArrays(GL_QUADS, 0, len(xyz))
                glDisableClientState(GL_TEXTURE_COORD_ARRAY)
                glDisableClientState(GL_COLOR_ARRAY)
                glDisable(GL_ALPHA_TEST)
                glDisable(GL_TEXTURE_2D)
                glEnable(GL_BLEND)
                glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)
                glDepthMask(GL_FALSE)
                missing = [i for i, (path, _g) in enumerate(groups.items()) if not textures[path]]
                rows = np.array(sorted(self.entity_plain), dtype=np.int64)
                if missing:  # no texture in the jar: show those as boxes too
                    rows = np.arange(len(records))
                if len(rows):
                    # Entities with no model: a see-through box of their real size.
                    faces = entity_models.box_quads(lows[rows], highs[rows])
                    colors = np.repeat(np.c_[box_rgb[rows], np.full(len(rows), 0.35, np.float32)], 24, axis=0)
                    glEnable(GL_POLYGON_OFFSET_FILL)
                    glPolygonOffset(-1.0, -1.0)
                    glEnableClientState(GL_COLOR_ARRAY)
                    glVertexPointer(3, GL_FLOAT, 0, np.ascontiguousarray(faces))
                    glColorPointer(4, GL_FLOAT, 0, np.ascontiguousarray(colors))
                    glDrawArrays(GL_QUADS, 0, len(faces))
                    glDisableClientState(GL_COLOR_ARRAY)
                    glDisable(GL_POLYGON_OFFSET_FILL)
                edge_rows = np.arange(len(records)) if outlines else rows
                if len(edge_rows):
                    # Thin outlines of the real size: faint through blocks, clearer in front.
                    edges = np.ascontiguousarray(entity_models.box_edges(lows[edge_rows], highs[edge_rows]))
                    edge_rgb = box_rgb[edge_rows]
                    glLineWidth(1.0)
                    glEnableClientState(GL_COLOR_ARRAY)
                    glVertexPointer(3, GL_FLOAT, 0, edges)
                    for depth, alpha in ((False, 0.25), (True, 0.8)):
                        (glEnable if depth else glDisable)(GL_DEPTH_TEST)
                        colors = np.repeat(np.c_[edge_rgb, np.full(len(edge_rows), alpha, np.float32)], 24, axis=0)
                        glColorPointer(4, GL_FLOAT, 0, np.ascontiguousarray(colors))
                        glDrawArrays(GL_LINES, 0, len(edges))
                    glDisableClientState(GL_COLOR_ARRAY)
                glEnable(GL_DEPTH_TEST)
                glDepthMask(GL_TRUE)
                glDisableClientState(GL_VERTEX_ARRAY)
                glEndList()
        if self.entity_list:
            glEnable(GL_DEPTH_TEST)
            glCallList(self.entity_list)

    ENTITY_LABELS = 40  # names shown at most, nearest first
    ENTITY_LABEL_RANGE = 24.0

    def _draw_entity_labels(self):
        """Names (and spawn egg icons) of the nearest entities: always for
        those drawn as boxes, for every entity while outlines are on."""
        from daiku.render import entity_models
        from daiku.world.entities import KINDS
        records = getattr(self, "entity_records", None)
        if (records is None or not len(records) or self.top_view or self.scene_projection is None
                or not (self.show_entities or self.show_entity_outlines)):
            return
        camera = np.array(self.camera_pos, dtype=np.float64)
        distance = np.linalg.norm(records["pos"] - camera, axis=1)
        near = np.nonzero(distance < self.ENTITY_LABEL_RANGE)[0]
        if not self.show_entity_outlines:
            plain = getattr(self, "entity_plain", set())
            near = np.array([i for i in near if i in plain], dtype=np.int64)
        if not len(near):
            return
        near = near[np.argsort(distance[near])][:self.ENTITY_LABELS]
        # Whether a spawn egg icon exists, looked up once per kind: the lookup
        # reads the game's jar, far too slow to repeat every frame.
        has_egg = self.__dict__.setdefault("_entity_egg_icons", {})
        for i in near[::-1]:  # far ones first, near ones on top
            kind = KINDS[records["kind"][i]]
            width, height = entity_models.hitbox(kind, records["baby"][i])
            x, y, z = records["pos"][i]
            sx, sy, depth = gluProject(x, y + height + 0.25, z, self.scene_modelview, self.scene_projection,
                                       self.scene_viewport)
            if not 0.0 < depth < 1.0:
                continue
            sy = self.size[1] - sy
            from daiku import game_names
            text = (game_names.entity(kind) or entity_models.label(kind)) + (" (baby)" if records["baby"][i] else "")
            tw = self._text_width(text, 11, True)
            egg = kind + "_spawn_egg"
            if egg not in has_egg:
                try:
                    has_egg[egg] = self._item_catalog().icon_source(egg) is not None
                except Exception:
                    has_egg[egg] = False
            has_icon = has_egg[egg]
            total = tw + (18 if has_icon else 0)
            left = sx - total / 2
            self._rect(left - 4, sy - 18, total + 8, 18, (0, 0, 0, 150))
            if has_icon:
                self._draw_item_icon(egg, left, sy - 17, 16)
                left += 18
            self._text(text, left, sy - 17, WHITE, 11, True)

    def _draw_schematic_thumbnail(self, schematic, rect):
        """MCEdit's ThumbView: the copy drawn small, seen from above at an angle."""
        x, y, w, h = (int(v) for v in rect)
        screen_w, screen_h = self.size
        width, height, length = schematic.size
        radius = 0.5 * math.sqrt(width * width + height * height + length * length) + 0.5
        buffers = self._schematic_list(schematic)
        glViewport(x, screen_h - y - h, w, h)
        glEnable(GL_SCISSOR_TEST)
        glScissor(x, screen_h - y - h, w, h)
        glClear(GL_DEPTH_BUFFER_BIT)
        glMatrixMode(GL_PROJECTION)
        glLoadIdentity()
        glOrtho(-radius, radius, -radius, radius, -4 * radius - 10, 4 * radius + 10)
        glMatrixMode(GL_MODELVIEW)
        glLoadIdentity()
        glRotatef(30.0, 1.0, 0.0, 0.0)
        glRotatef(-45.0, 0.0, 1.0, 0.0)
        glTranslatef(-width / 2, -height / 2, -length / 2)
        glEnable(GL_DEPTH_TEST)
        glDisable(GL_BLEND)
        if buffers is not None:
            self._call_schematic_list(buffers)
        else:
            # Still being built: the outline, pulsing.
            glow = 0.55 + 0.3 * math.sin(pygame.time.get_ticks() / 180.0)
            glColor3f(glow, glow, glow)
            self._box_lines(width, height, length)
        glDisable(GL_SCISSOR_TEST)
        glViewport(0, 0, screen_w, screen_h)
        self._begin_ui()

    # ---- The copy panel on the right (MCEdit's copyPanel) ----

    def _copy_panel_layout(self):
        if self.screen != "editor" or not self.copy_stack or self.top_view:
            return None
        w, h = self.size
        panel_w, item_h, gap = 276, 92, 4
        x, top, bottom = w - 8 - panel_w, 160, h - 100
        per_page = max(1, (bottom - top - 64) // (item_h + gap))
        pages = math.ceil(len(self.copy_stack) / per_page)
        self.copy_panel_page = max(0, min(self.copy_panel_page, pages - 1))
        first = self.copy_panel_page * per_page
        shown = self.copy_stack[first:first + per_page]
        items = []
        for i, schematic in enumerate(shown):
            iy = top + 30 + i * (item_h + gap)
            items.append((first + i, schematic, (x + 6, iy, panel_w - 12, item_h)))
        height = 30 + len(shown) * (item_h + gap) + (34 if pages > 1 else 4)
        layout = {"panel": (x, top, panel_w, height), "items": items, "pages": pages}
        if pages > 1:
            layout["prev"] = (x + 6, top + height - 32, 80, 26)
            layout["next"] = (x + panel_w - 86, top + height - 32, 80, 26)
        return layout

    @staticmethod
    def _copy_item_parts(rect):
        x, y, w, h = rect
        return {"thumb": (x + 30, y + 6, 80, 80), "delete": (x + 118, y + 48, 70, 36),
                "save": (x + 192, y + 48, 66, 36)}

    def _draw_copy_panel(self):
        layout = self._copy_panel_layout()
        if layout is None:
            return
        x, y, w, h = layout["panel"]
        self._rect(x, y, w, h, (0, 0, 0, 128), border=(80, 80, 80))
        self._text(f"Copied ({len(self.copy_stack)}/{self.max_copies})", x + 10, y + 7, YELLOW, 13, True)
        mouse, tip = pygame.mouse.get_pos(), None
        for index, schematic, rect in layout["items"]:
            ix, iy, iw, ih = rect
            active = schematic is self.paste_source
            self._rect(ix, iy, iw, ih, (0, 0, 0, 102), border=YELLOW if active else (60, 60, 60))
            self._text(f"#{index + 1}", ix + 6, iy + 6, WHITE, 12, True)
            parts = self._copy_item_parts(rect)
            tx, ty, tw, th = parts["thumb"]
            self._rect(tx, ty, tw, th, (24, 30, 40), border=(90, 90, 90))
            self._draw_schematic_thumbnail(schematic, parts["thumb"])
            width, height, length = schematic.size
            self._text(f"{width}W × {length}L × {height}H", ix + 116, iy + 6, WHITE, 12, True)
            caption = schematic.name or f"{schematic.volume:,} blocks"
            room = ix + iw - 6 - (ix + 116)
            shown = self._fit_text(caption, room, 11)
            self._text(shown, ix + 116, iy + 26, MUTED, 11)
            if shown != caption and self._inside((ix + 116, iy + 24, room, 18), mouse):
                tip = (caption, ix + 116 + room / 2, iy + 24)
            self._button("Delete", parts["delete"])
            self._button("Save", parts["save"])
        if tip:
            self._draw_name_tip(*tip)
        if layout["pages"] > 1:
            self._small_button("◀ Prev", layout["prev"])
            self._small_button("Next ▶", layout["next"])
            self._text(f"{self.copy_panel_page + 1}/{layout['pages']}", x + w / 2, layout["prev"][1] + 5,
                       MUTED, 11, False, "center")

    def _click_copy_panel(self, pos):
        layout = self._copy_panel_layout()
        if layout is None or not self._inside(layout["panel"], pos):
            return False
        if "prev" in layout and self._inside(layout["prev"], pos):
            self.copy_panel_page -= 1
            return True
        if "next" in layout and self._inside(layout["next"], pos):
            self.copy_panel_page += 1
            return True
        for _index, schematic, rect in layout["items"]:
            parts = self._copy_item_parts(rect)
            if self._inside(parts["delete"], pos):
                self._delete_copied_schematic(schematic)
                return True
            if self._inside(parts["save"], pos):
                self._save_copied_schematic(schematic)
                return True
            if self._inside(rect, pos):
                self._start_paste(schematic)  # "Click to import this item."
                return True
        return True

    # ---- Undo / redo ----

    def _write_states(self, items):
        """Set many blocks at once, grouped per chunk section; returns the
        chunks changed. items: ((x, y, z), BlockState)."""
        groups = {}
        for (x, y, z), state in items:
            groups.setdefault((x >> 4, z >> 4, y >> 4), []).append((x, y, z, state))
        touched = set()
        for (chunk_x, chunk_z, section_y), entries in groups.items():
            chunk = self._edit_chunk(chunk_x, chunk_z)
            if chunk is None:
                continue
            palette, index = [], {}
            ids = np.zeros(4096, dtype=np.int64)
            mask = np.zeros(4096, dtype=bool)
            for x, y, z, state in entries:
                i = index.get(state)
                if i is None:
                    i = index[state] = len(palette)
                    palette.append(state)
                k = ((y & 15) << 8) | ((z & 15) << 4) | (x & 15)
                ids[k] = i
                mask[k] = True
            try:
                chunk.write_section(section_y, mask.reshape(16, 16, 16), ids.reshape(16, 16, 16), palette)
            except NotImplementedError:
                for x, y, z, state in entries:
                    chunk.set_block(x & 15, y, z & 15, state)
            touched.add(chunk)
        return touched

    def _history_step(self, source, destination, undo):
        if not source:
            self.status = "Nothing to undo" if undo else "Nothing to redo"
            return
        changes = source.pop()
        if isinstance(changes, LinePointsChange):
            self._line_restore(changes, undo)
            destination.append(changes)
            return
        if isinstance(changes, SelectionChange):
            self._set_selection(changes.before if undo else changes.after)
            self.selection_committed = self.selection_world
            destination.append(changes)
            self.status = ("Undo: selection " if undo else "Redo: selection ") + (
                self.selection_size if self.selection_world else "cleared")
            return
        if self.selection_creating:  # a box half drawn is dropped, as MCEdit does
            self._set_selection(self.selection_committed)
        for part in (reversed(changes.parts) if undo else changes.parts) if isinstance(changes, CombinedChange) \
                else (changes,):
            self._apply_change(part, undo)
        destination.append(changes)
        self.status = "Undo complete" if undo else "Redo complete"

    def _apply_change(self, changes, undo):
        if self._apply_world_change(changes, undo):
            return
        if isinstance(changes, PlayerChange):
            changes.apply(self.world.players, undo)
            self._refresh_players()
        elif isinstance(changes, EntityChanges):
            for (chunk_x, chunk_z), positions in apply_entity_changes(self.world, changes, undo).items():
                if self.entity_index is not None:
                    self.entity_index.set_chunk(chunk_x, chunk_z, positions)
        elif isinstance(changes, BulkChanges) and len(changes.sections) > 4096:
            self._apply_bulk_streaming(changes, undo)
        elif isinstance(changes, BulkChanges):
            touched = set()
            operation = changes.apply_iter(self._edit_chunk, undo, touched)
            if len(changes) > 2_000_000:
                self._run_with_progress("Undoing..." if undo else "Redoing...", operation)
            else:
                for _ in operation:
                    pass
            self._save_edited_chunks(touched)
        else:
            items = (((pos, old) for pos, old, _new in reversed(changes)) if undo
                     else ((pos, new) for pos, _old, new in changes))
            self._save_edited_chunks(self._write_states(items))

    @staticmethod
    def _show_info(title, text):
        dialog = tk.Tk()
        dialog.withdraw()
        try:
            messagebox.showinfo(tr(title), tr(text), parent=dialog)
        finally:
            dialog.destroy()

    def _shutdown(self):
        self._close_world()
        self.far_terrain.clear()
        for batches in self.mesh_cache.values():
            self._delete_mesh_batches(batches)
        self.mesh_cache.clear()
        self.mesh_sizes.clear()
        self.mesh_bytes = 0
        self.empty_meshes.clear()
        self.mesh_detail_cache.clear()
        self.mesh_executor.shutdown(wait=True, cancel_futures=True)
        self.preview_executor.shutdown(wait=True, cancel_futures=True)
        if self.library_executor is not None:
            self.library_executor.shutdown(wait=True, cancel_futures=True)
        if self.mesh_pool is not None:
            self.mesh_pool.shutdown()
            self.mesh_pool = None
        for texture, _w, _h in self.textures.values():
            glDeleteTextures([texture])
        self.minecraft_textures.close()
        if self.preview_list:
            glDeleteLists(self.preview_list, 1)
        if self.grid_list:
            glDeleteLists(self.grid_list, 1)
        if self.chunk_list:
            glDeleteLists(self.chunk_list, 1)
        pygame.quit()


def main():
    try:
        PygameEditor().run()
    except Exception as exc:
        print(f"Daiku Editor could not start: {exc}", file=sys.stderr)
        raise
