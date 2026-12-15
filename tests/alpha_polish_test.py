"""The last notes before the first alpha: a click with the right mouse held
is for the air block at the reticle in every tool, a tool that cannot be
chosen is drawn dark, and mod blocks get a yellow frame (Show menu).
Args: world, out."""
import json, os, sys
from pathlib import Path


def main():
    import pygame
    from daiku.pygame_app import PygameEditor, TOOLS  # first: PyOpenGL options
    from OpenGL.GL import (glFinish, glReadPixels, glBindTexture, glGetTexImage, GL_RGB, GL_RGBA,
                           GL_TEXTURE_2D, GL_UNSIGNED_BYTE)
    import numpy as np
    from daiku import preferences
    world, out = Path(sys.argv[1]), Path(sys.argv[2]); out.mkdir(parents=True, exist_ok=True)
    app = PygameEditor(); pygame.display.flip = glFinish
    app._ask_save_changes = lambda: False
    app._load_world(world); app.screen = "editor"
    fails = []

    def check(name, ok, info=""):
        print(("PASS " if ok else "FAIL ") + name, info, flush=True)
        if not ok:
            fails.append(name)

    def ev(kind, pos, button=1):
        app._event(pygame.event.Event(kind, pos=pos, button=button))

    def pixels():
        for _ in range(3):
            app._draw()
        w, h = app.size
        return np.frombuffer(glReadPixels(0, 0, w, h, GL_RGB, GL_UNSIGNED_BYTE), np.uint8).reshape(h, w, 3)[::-1]

    def shot(name):
        px = pixels()
        pygame.image.save(pygame.surfarray.make_surface(px.swapaxes(0, 1).copy()), str(out / name))
        return px

    def reticle_click():
        """Right mouse held (looking round), then a left click; the cursor is
        somewhere over the ground, as it happens to be."""
        low = (app.size[0] // 2 + 200, app.size[1] - 200)
        ev(pygame.MOUSEBUTTONDOWN, low, 3)
        target = app._find_air_target((app.size[0] // 2, app.size[1] // 2))
        ev(pygame.MOUSEBUTTONDOWN, low, 1)
        ev(pygame.MOUSEBUTTONUP, low, 1)
        ev(pygame.MOUSEBUTTONUP, low, 3)
        return target

    app.pitch = -35.0
    for _ in range(5):
        app._draw()
    center = (app.size[0] // 2, app.size[1] // 2)

    # ---- a tool that cannot be chosen now is dark
    tiles = dict(zip((key for key, _g, _l in TOOLS), app._tool_tile_rects()))
    fx, fy, fw, fh = (int(v) for v in tiles["fill"])
    lx, ly, _lw, lh = (int(v) for v in tiles["line"])
    pygame.mouse.get_pos = lambda: (5, 300)
    check("no selection: Fill cannot be chosen", app.selection_world is None and bool(app._tool_blocked("fill"))
          and not any(app._tool_blocked(key) for key in tiles if key != "fill"))
    app._set_tool("fill")
    check("choosing it leaves the tool as it was, and says why", app.active_tool == "select" and "selection" in app.status,
          app.status)
    px = shot("no_selection.png")
    dark, usual = px[fy + fh - 4, fx + 4], px[ly + lh - 4, lx + 4]
    check("its tile is darker than the others", int(dark.sum()) < int(usual.sum()) - 20, (dark.tolist(), usual.tolist()))
    bright = lambda tile: int(px[tile[1]:tile[1] + tile[3], tile[0]:tile[0] + tile[2]].max())
    check("and its sign and name are grey", bright((fx, fy, fw, fh)) < 130 < bright((lx, ly, fw, fh)),
          (bright((fx, fy, fw, fh)), bright((lx, ly, fw, fh))))
    cx, cy, cz = (int(v) for v in app.camera_pos)
    app._set_selection(((cx - 2, cy - 12, cz - 2), (cx + 2, cy - 10, cz + 2))); app._commit_selection()
    px = shot("selection.png")
    check("with a selection it is as the others", app._tool_blocked("fill") is None
          and px[fy + fh - 4, fx + 4].tolist() == px[ly + lh - 4, lx + 4].tolist() and bright((fx, fy, fw, fh)) > 130)
    app._set_tool("fill")
    check("and can be chosen", app.active_tool == "fill")

    # ---- right mouse held + click: the air block at the reticle, in every tool
    target = reticle_click()
    check("Fill (works on the selection): a selection is started in the air there",
          target is not None and app.active_tool == "select" and app.selection_creating
          and app.selection_anchor == target, (target, app.active_tool, app.selection_anchor))
    reticle_click()
    check("the next such click ends it", not app.selection_creating and app.selection_world is not None)

    app._set_tool("line"); app.line_points = []
    target = reticle_click()
    check("Line: the first point is in the air at the reticle, the tool stays",
          app.active_tool == "line" and app.line_points == [target], (target, app.line_points, app.active_tool))
    check("what the click said can still be read after the right mouse is let go", app.status.startswith("Point 1 at"),
          app.status)
    app.yaw += 25.0
    for _ in range(2):
        app._draw()
    second = reticle_click()
    check("Line: and the next one", app.active_tool == "line" and second != target
          and app.line_points == [target, second], app.line_points)
    app.line_points = []

    app._set_tool("brush")
    undo = len(app.undo_stack)
    target = reticle_click()
    ground = app._pick_block((center[0] + 200, app.size[1] - 200))
    check("Brush: one dab at the reticle in the air, not on the ground under the cursor",
          app.active_tool == "brush" and len(app.undo_stack) == undo + 1 and not app._is_air_block(target)
          and app.brush_stroke is None, (target, ground, app.status))
    app._history_step(app.undo_stack, app.redo_stack, undo=True)
    check("Brush: undone in one step", app._is_air_block(target))

    app.pitch = 70.0  # the sky: nothing under the reticle or the cursor
    for _ in range(2):
        app._draw()
    app._set_tool("line"); app.line_points = []
    target = reticle_click()
    check("looking at the sky: Line still gets its point", app.line_points == [target] and target is not None,
          app.line_points)
    app.line_points = []
    app.pitch = -35.0

    app._set_tool("spawn")
    target = reticle_click()
    spawn = app.world.players.spawn()
    check("Spawn: set at the reticle in the air", tuple(int(v) for v in spawn.pos) == tuple(target),
          (spawn.pos, target))
    app._set_tool("player")
    if app.player_selected is not None:
        reticle_click()
        check("Player: nothing moves before Move is pressed", "Move" in app.status, app.status)
        app._player_move_button()
        target = reticle_click()
        place = dict(app.player_list)[app.player_selected]
        check("Player: after Move, set down in the air at the reticle",
              (int(place.pos[0] // 1), int(place.pos[1]), int(place.pos[2] // 1)) == tuple(target)
              and not app.player_moving, (place.pos, target))

    app._set_tool("select")
    app.selection_world = None; app.selection_creating = False
    target = reticle_click()
    check("Select: as before, a selection starts in the air", app.selection_creating and app.selection_anchor == target)
    app.selection_creating = False

    # ---- mod blocks: a thin glowing rim, switched in the Show menu
    from daiku.render.chunk_mesh import MISSING_TEXTURE
    import time
    began = time.perf_counter()
    while app.mesh_jobs and time.perf_counter() - began < 60:
        app._draw(); time.sleep(0.01)
    u0, v0, u1, v1 = app.minecraft_textures.regions[MISSING_TEXTURE]
    bx, by, bz = app._find_air_target(center)

    def face(x, y, z, uv):
        a0, b0, a1, b1 = uv
        return [[x, y + 1, z, a0, b0, 1, 1, 1], [x + 1, y + 1, z, a1, b0, 1, 1, 1],
                [x + 1, y + 1, z + 1, a1, b1, 1, 1, 1], [x, y + 1, z + 1, a0, b1, 1, 1, 1]]
    other = next(region for name, region in app.minecraft_textures.regions.items() if name != MISSING_TEXTURE)
    data = np.asarray(face(bx, by, bz, (u0, v0, u1, v1)) + face(bx + 3, by, bz, other), dtype=np.float32)
    lines = app._mod_rim_lines(data)
    check("a face with the missing texture gets a rim, lifted a little off it; another face none",
          lines is not None and lines.shape == (8, 3) and abs(float(lines[:, 1].max()) - (by + 1 + app.MOD_RIM_LIFT)) < 1e-4
          and float(lines[:, 0].max()) == bx + 1 and float(lines[:, 0].min()) == bx, None if lines is None else lines.shape)
    check("a mesh without mod blocks has no rim list", app._compile_mod_rims(data[4:]) == 0
          and all(len(mesh) > 5 for mesh in app.mesh_cache.values()))
    rim = app._compile_mod_rims(data)
    cube = app._compile_chunk_list(data[:4].copy(), (4, 4, 4, 4))
    app.mesh_cache[(10 ** 6, 10 ** 6)] = (cube, 4, False, False, False, rim)
    app.master_lists = None
    check("on at first", app.mod_block_outline and rim > 0)
    lit = shot("mod_rim_on.png").astype(np.int16)
    check("the mesh's rims are drawn", len(app.master_rim_lists) == 1)
    index = [attr for attr, _label in app.SHOW_ITEMS].index("mod_block_outline")
    app.show_menu_open = True
    shot("show_menu.png")
    rect = app._show_item_rect(index)
    app._click((int(rect[0] + 40), int(rect[1] + 14)))
    plain = shot("mod_rim_off.png").astype(np.int16)
    def yellow(picture):
        """Light yellow pixels round the reticle (the face is drawn there)."""
        near = picture[center[1] - 70:center[1] + 70, center[0] - 70:center[0] + 70]
        return int(((near[:, :, 0] > 200) & (near[:, :, 1] > 170) & (near[:, :, 2] < 150)).sum())
    check("Show > Mod Block Outlines: off, the yellow rim round the face is gone",
          not app.mod_block_outline and yellow(lit) > 40 and yellow(plain) < 5, (yellow(lit), yellow(plain), app.status))
    stored = json.loads((Path(os.environ.get("DAIKU_SETTINGS_DIR") or os.environ["MCEDIT_SETTINGS_DIR"])
                         / "options.json").read_text(encoding="utf-8"))
    check("and that is remembered", stored.get("mod_block_outline") is False
          and preferences.load_options()["mod_block_outline"] is False, stored.get("mod_block_outline"))
    app.show_menu_open = True
    app._click((int(rect[0] + 40), int(rect[1] + 14)))
    again = shot("mod_rim_again.png").astype(np.int16)
    check("on again: the rim is back", app.mod_block_outline and yellow(again) > 40, yellow(again))
    app._evict_mesh((10 ** 6, 10 ** 6))
    app._draw()
    check("the mesh gone, its rim too", len(app.master_rim_lists) == 0)

    app._shutdown(); pygame.quit()
    print("FAILS", fails)


if __name__ == "__main__":
    main()
