"""Second tester round: Fill/Replace tabs, glass, back faces, frame rate, detail distance.
Args: world, out."""
import sys
import time
from pathlib import Path


def main():
    import pygame
    from daiku.pygame_app import PygameEditor  # first: PyOpenGL options
    from OpenGL.GL import glFinish, glReadPixels, GL_RGB, GL_UNSIGNED_BYTE
    import numpy as np
    from daiku import preferences
    from daiku.editing.session import EditSession
    from daiku.render.chunk_mesh import chunk_vertices, is_see_through
    from daiku.world.chunk import BlockState as B
    world, out = Path(sys.argv[1]), Path(sys.argv[2]); out.mkdir(parents=True, exist_ok=True)
    fails = []

    def check(name, ok):
        print(("PASS " if ok else "FAIL ") + name, flush=True)
        if not ok:
            fails.append(name)

    check("stained glass is see-through", is_see_through("red_stained_glass") and is_see_through("glass")
          and not is_see_through("red_wool"))

    app = PygameEditor(); pygame.display.flip = glFinish
    app._ask_save_changes = lambda: False
    app._load_world(world); app.screen = "editor"
    for _ in range(3):
        app._draw()

    def settle(seconds=20):
        end = time.time() + seconds
        while time.time() < end:
            app._draw()
            if not app.mesh_jobs and not app.mesh_priority_queue:
                for _ in range(3):
                    app._draw()
                return
            time.sleep(0.02)

    def pixels():
        for _ in range(3):
            app._draw()
        w, h = app.size
        return np.frombuffer(glReadPixels(0, 0, w, h, GL_RGB, GL_UNSIGNED_BYTE), np.uint8).reshape(h, w, 3)[::-1]

    def shot(name):
        px = pixels()
        pygame.image.save(pygame.surfarray.make_surface(px.swapaxes(0, 1).copy()), str(out / name))
        return px

    # ---- 1. Fill / Replace tabs ----
    X, Z = int(app.camera_pos[0]) // 16 * 16 + 8, int(app.camera_pos[2]) // 16 * 16 + 8
    app._set_selection(((X, 100, Z), (X + 2, 102, Z + 2)))
    app._set_tool("fill")
    app.fill_replacing = False
    px_, py_, _pw, _ph = app._tool_panel_rect()

    def click(pos):
        app._event(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=pos))
        app._event(pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=pos))

    app.block_picker_open = False
    shot("fill_tabs_fill.png")
    click((px_ + 220, py_ + 18))
    check("Replace tab switches to replace", app.fill_replacing)
    app.block_picker_open = False
    shot("fill_tabs_replace.png")
    px_, py_, _pw, _ph = app._tool_panel_rect()  # the panel is taller now
    click((px_ + 80, py_ + 18))
    check("Fill tab switches back to fill", not app.fill_replacing)
    px_, py_, _pw, _ph = app._tool_panel_rect()
    click((px_ + 80, py_ + 18))
    check("Fill tab again stays fill", not app.fill_replacing)
    app._set_tool("select")

    # ---- 2. Glass: a gold wall behind glass and stained glass ----
    session = EditSession(app.world, app.dimension, app._edit_chunks)
    Y = 200
    for dx in range(-3, 4):
        for dy in range(-3, 4):
            session.set(X + dx, Y + dy, Z - 8, B("minecraft:gold_block"))
            session.set(X + dx, Y + dy, Z - 4, B("minecraft:glass" if dx < 0 else "minecraft:red_stained_glass"))
    # ---- 3. A stone cube with a hollow for back faces ----
    S = 250
    for dx in range(-4, 5):
        for dy in range(-4, 5):
            for dz in range(-4, 5):
                hollow = max(abs(dx), abs(dy), abs(dz)) <= 1
                session.set(X + dx, S + dy, Z + 20 + dz, B("minecraft:air" if hollow else "minecraft:stone"))
    app._save_edited_chunks(session.take_touched())
    settle()

    geometry = app._load_chunk_geometry(app.world, app.dimension, X >> 4, (Z - 4) >> 4, *app._texture_args())
    vertices, ends = chunk_vertices(geometry)
    check(f"glass has its own run {ends}", ends[2] > ends[1])

    app.camera_pos[:] = [X + 0.5, Y + 0.5, Z + 4.5]; app.yaw, app.pitch = 0.0, 0.0
    settle(5)
    px = shot("glass.png")
    h, w = px.shape[:2]
    sky = np.array([125, 163, 240])

    def is_gold(p):
        return p[0] > 150 and p[1] > 120 and p[2] < 110

    # The wall is 7 wide; at 12.5 blocks the glass half is left of centre, the red half right.
    left, right = px[h // 2, w // 2 - w // 16], px[h // 2, w // 2 + w // 16]
    check(f"gold shows through glass {left.tolist()}", is_gold(left))
    check(f"gold shows through red stained glass {right.tolist()} (not sky)",
          np.abs(right.astype(int) - sky).sum() > 60 and right[0] > right[2])

    # ---- 3. Back faces: from inside the stone ----
    app.camera_pos[:] = [X + 0.5, S + 0.5, Z + 20 + 3.5]; app.yaw, app.pitch = 0.0, 0.0
    settle(5)

    def sky_share(px):
        d = np.abs(px.astype(int) - sky).sum(axis=2)
        return float((d < 40).mean())

    app.hide_back_faces = True
    on = shot("backfaces_hidden.png")
    app.hide_back_faces = False
    off = shot("backfaces_drawn.png")
    # Hidden: the near wall of the hollow is seen from behind, so it goes and
    # the hollow's side walls and far wall show (an inside view, MCEdit's look).
    # Drawn: the near wall's back is right in front of the camera.
    view = (slice(200, 680), slice(480, 960))
    diff = float(np.abs(on[view].astype(int) - off[view]).mean())
    check(f"inside the stone the two differ ({diff:.1f})", diff > 15)
    # The hollow's far wall: 4.5 blocks off (small texels); the near wall's
    # back: 1.5 blocks (big texels). Count texel edges along a row.
    def edges(px):
        row = px[h // 2, 480:960].astype(int).sum(axis=1)
        return int((np.abs(np.diff(row)) > 30).sum())
    check(f"hidden: far wall seen (edges {edges(on)} > drawn {edges(off)})", edges(on) > edges(off))
    check(f"no sky inside ({sky_share(on):.2f})", sky_share(on) < 0.05)
    app.hide_back_faces = True
    # From outside, the cube looks the same either way.
    app.camera_pos[:] = [X + 0.5, S + 0.5, Z + 20 + 15.5]
    a = shot("cube_outside_hidden.png"); app.hide_back_faces = False
    b = shot("cube_outside_drawn.png"); app.hide_back_faces = True
    mean = float(np.abs(a[view].astype(int) - b[view]).mean())
    check(f"outside: same picture ({mean:.2f})", mean < 1.0)
    # Show menu toggle saves the option.
    app.show_menu_open = True
    index = [k for k, _l in app.SHOW_ITEMS].index("hide_back_faces")
    rx, ry, rw, rh = app._show_item_rect(index)
    click((rx + 20, ry + 14))
    check("Show menu turns it off", not app.hide_back_faces and preferences.load_options()["hide_back_faces"] is False)
    app.show_menu_open = True
    click((rx + 20, ry + 14))
    check("and on again", app.hide_back_faces and preferences.load_options()["hide_back_faces"] is True)
    app.show_menu_open = True
    shot("show_menu.png")
    app.show_menu_open = False

    # ---- 4. Frame rate ----
    app.options["fps_limit"], app.options["idle_slowdown"] = 60, True
    app.last_activity = time.perf_counter()
    check(f"active: 60 ({app._frame_rate_cap()})", app._frame_rate_cap() == 60)
    app.last_activity = time.perf_counter() - 5
    check(f"idle: 15 ({app._frame_rate_cap()})", app._frame_rate_cap() == 15)
    app.options["fps_limit"] = 0
    app.last_activity = time.perf_counter()
    check(f"no limit: 0 ({app._frame_rate_cap()})", app._frame_rate_cap() == 0)
    app.options["idle_slowdown"] = False
    app.last_activity = time.perf_counter() - 5
    check(f"idle slowdown off: 0 ({app._frame_rate_cap()})", app._frame_rate_cap() == 0)
    app.options["fps_limit"], app.options["idle_slowdown"] = 60, True
    app.show_fps = True
    shot("fps.png")
    app._apply_vsync()
    check(f"vsync applies at once ({app.status})", "next start" not in app.status)
    from daiku.extra_tools_ui import OptionsDialog
    dialog = OptionsDialog(app.options)
    labels = [b[0] for b in dialog.buttons(app)]
    check(f"options has the fps row {labels[:12]}", any("fps" in str(l) for l in labels))
    for _ in range(5):
        dialog._next_fps()
    check("fps choices cycle back", dialog.options["fps_limit"] == 60)
    app.dialog = dialog
    try:
        app._draw(); shot("options.png")
    finally:
        app.dialog = None

    # ---- 5. Detail distance ----
    limit = app._detail_limit()
    print("memory MB", app._total_memory_mb, "detail limit", limit, flush=True)
    check(f"limit 24..48 ({limit})", 24 <= limit <= 48)
    app._set_view_setting("detail_distance", 48)
    check(f"set 48 -> {app.detail_distance}", app.detail_distance == limit)
    app.view_menu_open = True
    shot("view_menu_48.png")
    app._set_view_setting("detail_distance", 8)
    app.view_menu_open = False
    print("FAILS", fails, flush=True)
    app._shutdown(); pygame.quit()


if __name__ == "__main__":
    main()
