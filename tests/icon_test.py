"""Model-shaped block icons, picker marquee, selection without z-fighting. Args: world, out."""
import sys
import time
from pathlib import Path


def main():
    import pygame
    from daiku.pygame_app import PygameEditor  # first: PyOpenGL options
    from OpenGL.GL import glFinish, glReadPixels, GL_RGB, GL_UNSIGNED_BYTE
    import numpy as np
    from daiku.editing.session import EditSession
    from daiku.world.chunk import BlockState as B
    world, out = Path(sys.argv[1]), Path(sys.argv[2]); out.mkdir(parents=True, exist_ok=True)
    fails = []

    def check(name, ok):
        print(("PASS " if ok else "FAIL ") + name, flush=True)
        if not ok:
            fails.append(name)

    app = PygameEditor(); pygame.display.flip = glFinish
    app._ask_save_changes = lambda: False
    app._load_world(world); app.screen = "editor"
    for _ in range(3):
        app._draw()

    def grab(crop=None):
        for _ in range(2):
            app._draw()
        w, h = app.size
        px = np.frombuffer(glReadPixels(0, 0, w, h, GL_RGB, GL_UNSIGNED_BYTE), np.uint8).reshape(h, w, 3)[::-1]
        if crop:
            x, y, cw, ch = crop
            px = px[y:y + ch, x:x + cw]
        return px

    def save(px, name):
        pygame.image.save(pygame.surfarray.make_surface(px.swapaxes(0, 1).copy()), str(out / name))

    # ---- 1. icons: stairs, slab, fence, pane, door, wall, torch ----
    shapes = ["minecraft:oak_stairs", "minecraft:stone_slab", "minecraft:oak_fence",
              "minecraft:glass_pane", "minecraft:oak_door", "minecraft:cobblestone_wall",
              "minecraft:lantern", "minecraft:anvil", "minecraft:stone"]
    for name in shapes:
        print(name, app.minecraft_textures.block_shapes.get(name),
              app._model_icon_quads(name) is not None, flush=True)
    check("stairs drawn from its model", app._model_icon_quads("minecraft:oak_stairs") is not None)
    check("stone stays a cube", app._model_icon_quads("minecraft:stone") is None)
    c = [int(v) for v in app.camera_pos]
    base = (c[0] + 4, c[1] - 20, c[2] + 4)
    app._set_selection((base, (base[0] + 19, base[1], base[2] + 19)))
    app._set_tool("fill"); app.fill_replacing = True
    app.fill_block = B("minecraft:oak_stairs", (("facing", "east"), ("half", "bottom"), ("shape", "straight")))
    app.replace_block = B("minecraft:oak_fence")
    x, y, w, h = app._tool_panel_rect()
    save(grab((x, max(0, y - 10), w + 10, 300)), "panel_icons.png")
    # A strip of every shape, big.
    from OpenGL.GL import glClearColor, glClear, GL_COLOR_BUFFER_BIT
    app._draw()
    strip = []
    for name in shapes:
        app.block_picker_open = True
        app.block_picker_target = "brush"
        app.block_picker_multi = False
        app.block_picker_query = ""
        app.block_picker_results = [name]
        app.block_picker_selected = name
        layout = app._block_picker_layout()
        px_, py_, pw, ph = layout["preview"]
        strip.append(grab((int(px_), int(py_), int(pw), int(ph))))
    save(np.concatenate(strip, axis=1), "shapes_strip.png")

    # ---- 2. marquee: a long name moves over time ----
    app._open_block_picker("brush")
    long_name = max(app._world_blocks(), key=lambda b: app._text_width(app._block_display_name(b), 12))
    app.block_picker_query = long_name.partition(":")[2]
    app._refresh_block_picker_results()
    app.block_picker_selected = long_name
    layout = app._block_picker_layout()
    tx, ty, tw, th = layout["table"]
    row = (int(tx), int(layout["rows_top"]), int(tw), int(layout["row_height"]))
    first = grab(row)
    time.sleep(2.6)
    second = grab(row)
    save(np.concatenate([first, second], axis=0), "marquee_row.png")
    save(grab(), "picker_full.png")
    check(f"long name slides ({app._block_display_name(long_name)})", not np.array_equal(first, second))
    app._close_block_picker(commit=False)

    # ---- 3. selection over a flat floor: no z-fighting ----
    session = EditSession(app.world, app.dimension, app._edit_chunks)
    for dx in range(20):
        for dz in range(20):
            session.set(base[0] + dx, base[1], base[2] + dz, B("minecraft:stone"))
    app._save_edited_chunks(session.take_touched())
    app._set_tool("select")
    app._set_selection((base, (base[0] + 19, base[1], base[2] + 19)))
    app.options["selection_opacity"] = 45
    # Look down at the floor from close by, once its mesh is built.
    app.camera_pos[:] = [base[0] + 10.5, base[1] + 9.0, base[2] + 26.0]
    app.yaw, app.pitch = 180.0, -40.0
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < 20:
        pygame.event.pump(); app._draw()
        if not app.mesh_jobs and app.mesh_candidate_iterator is None and not app.mesh_priority_queue:
            break
    floor = grab()
    save(floor, "selection_floor.png")
    # z-fighting shows as speckles: the box's top face over the stone must be even.
    cx, cy = app.size[0] // 2, app.size[1] // 2
    patch = floor[cy - 60:cy + 60, cx - 60:cx + 60].astype(int)
    print("floor patch std", patch.std(axis=(0, 1)), flush=True)
    print("FAILS", fails, flush=True)
    app._shutdown(); pygame.quit()


if __name__ == "__main__":
    main()
