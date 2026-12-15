"""The new buttons for what only keys did: Cut, Undo/Redo, Pick from World,
Edit Block…, line ◀ ▶, Pick Up. Clicked as real mouse events."""
import sys, time
from pathlib import Path


def main():
    import numpy as np, pygame, nbtlib
    from OpenGL.GL import glFinish, glReadPixels, GL_RGB, GL_UNSIGNED_BYTE
    from daiku.pygame_app import PygameEditor
    from daiku.editing import brush as brushes
    from daiku.world.chunk import BlockState as B

    world_path, out = Path(sys.argv[1]), Path(sys.argv[2])
    out.mkdir(exist_ok=True)
    app = PygameEditor(); pygame.display.flip = glFinish
    app._load_world(world_path); app.screen = "editor"
    fails = []

    def check(label, ok, *info):
        print(("ok   " if ok else "FAIL ") + label, *info, flush=True)
        if not ok:
            fails.append(label)

    def frames(n=3):
        for _ in range(n):
            pygame.event.pump(); app._draw()

    def shot(name):
        frames(); glFinish(); w, h = app.size
        px = np.frombuffer(glReadPixels(0, 0, w, h, GL_RGB, GL_UNSIGNED_BYTE), np.uint8).reshape(h, w, 3)[::-1]
        pygame.image.save(pygame.surfarray.make_surface(px.swapaxes(0, 1).copy()), str(out / name))

    def click(pos):
        pos = (int(pos[0]), int(pos[1]))
        pygame.mouse.set_pos(pos)
        app._event(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=pos))
        app._event(pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=pos))
        frames(1)

    def centre(rect):
        return (rect[0] + rect[2] / 2, rect[1] + rect[3] / 2)

    def key(k, mod=0):
        app._event(pygame.event.Event(pygame.KEYDOWN, key=k, mod=mod, unicode=""))

    t0 = time.perf_counter()
    while time.perf_counter() - t0 < 15:
        pygame.event.pump(); app._draw()
        if time.perf_counter() - t0 > 5 and not app.mesh_jobs:
            break

    def block(x, y, z):
        return app._edit_chunk(x >> 4, z >> 4).get_block(x & 15, y, z & 15)

    def ground(x, z):
        for y in range(200, -64, -1):
            b = block(x, y, z)
            if b.name not in ("minecraft:air", "minecraft:cave_air") and brushes.is_terrain(b):
                return y
        return 0

    px, _py, pz = (int(v) for v in app.player_position)
    gy = ground(px, pz)
    w, h = app.size
    scene = (w // 2 + 250, h // 2 + 60)
    check("scene point is in the world", app._is_scene_point(scene))

    # ---- Cut, then Undo / Redo on the top bar ----
    app._set_tool("select")
    low, high = (px, gy - 2, pz), (px + 3, gy, pz + 3)
    app.selection_world = (low, high); app._update_selection_size()
    before = block(px, gy, pz).name
    copies = len(app.copy_stack)
    shot("bt_select_panel.png")
    cut_rect = app._select_button_rect(app.SELECT_ACTIONS.index("Cut"))
    click(centre(cut_rect))
    check("Cut copies", len(app.copy_stack) == copies + 1, app.status)
    check("Cut clears the blocks", block(px, gy, pz).name == "minecraft:air", block(px, gy, pz).name)
    bar = app._top_bar_rects()
    click(centre(bar["undo"]))
    check("Undo button puts them back", block(px, gy, pz).name == before, app.status)
    click(centre(bar["redo"]))
    check("Redo button clears again", block(px, gy, pz).name == "minecraft:air", app.status)
    click(centre(bar["undo"]))
    shot("bt_top_bar.png")

    # ---- Pick from World ----
    target = (px, gy, pz)
    real_pick = app._pick_block
    app._pick_block = lambda pos, *a, **k: target
    want = block(*target)

    app.selection_world = (low, high); app._update_selection_size()
    app._set_tool("fill")
    check("Fill tool on", app.active_tool == "fill", app.status)
    if app.block_picker_open:
        app._close_block_picker(commit=False)
    x, y, _w, _h = app._tool_panel_rect()
    click((x + 178 + 55, y + 34 + 11))
    check("Fill: Pick armed", app.pick_armed == "fill", app.status)
    shot("bt_fill_armed.png")
    click(scene)
    check("Fill: picked the block", app.pick_armed is None and "Picked" in app.status, app.status)
    app._toggle_replacing()
    if app.block_picker_open:
        app._close_block_picker(commit=False)
    x, y, _w, _h = app._tool_panel_rect()
    picks = [c[0] for c in app._tool_panel_controls() if c[0][2:] == (110, 22) and c[0][0] == x + 178]
    replace_pick = (picks[1][0] + 55, picks[1][1] + 11)  # the second Pick from World: Replace with
    click(replace_pick)
    check("Replace with: armed", app.pick_armed == "replace")
    key(pygame.K_ESCAPE)
    check("Esc cancels", app.pick_armed is None and app.screen == "editor", app.status)
    click(replace_pick)
    click(scene)
    check("Replace with: picked", "Replace with" in app.status, app.status)
    shot("bt_replace.png")
    app._toggle_replacing()

    app._set_tool("brush")
    x, y, _w, _h = app._tool_panel_rect()
    app._set_brush_mode("fill")
    pick = [c[0] for c in app._tool_panel_controls() if c[0][2:] == (134, 26) and c[0][0] == x + 12][0]
    click((pick[0] + 67, pick[1] + 13))
    check("Brush: armed", app.pick_armed == "pick")
    click(scene)
    check("Brush: pattern from the block", app.pattern_text.split("[")[0] == want.name.replace("minecraft:", ""),
          app.pattern_text)
    shot("bt_brush.png")

    app._set_tool("biome")
    x, y, _w, _h = app._tool_panel_rect()
    app.biome_choice = "minecraft:the_void"
    click((x + 178 + 55, y + 34 + 11))
    click(scene)
    check("Biome: picked", app.biome_choice != "minecraft:the_void", app.biome_choice)
    shot("bt_biome.png")

    app._set_tool("line")
    x, y, _w, _h = app._tool_panel_rect()
    click((x + 178 + 55, y + 32 + 10))
    check("Line: armed", app.pick_armed == "pick")
    click(scene)
    check("Line: block picked, no point added", app.pick_armed is None and not app.line_points, app.status)
    app.line_points = [(px, gy + 1, pz), (px + 5, gy + 1, pz), (px + 5, gy + 1, pz + 5)]
    app.line_selected = None
    arrows = sorted(c[0] for c in app._tool_panel_controls() if c[0][2:] == (24, 20))
    back, ahead = (arrows[0][0] + 12, arrows[0][1] + 10), (arrows[1][0] + 12, arrows[1][1] + 10)
    click(ahead)
    check("Line ▶ picks point 1", app.line_selected == 0)
    click(ahead)
    click(back)
    check("Line ◀ goes back", app.line_selected == 0, app.line_selected)
    shot("bt_line.png")
    app.line_points = []; app.line_selected = None

    # ---- Edit Block… (as E) ----
    app._set_tool("select")
    app.selection_world = None
    chunk = app._edit_chunk(px >> 4, pz >> 4)
    old_tags = chunk.chunk_tag.get("block_entities")
    tags = nbtlib.List[nbtlib.Compound](list(old_tags or []))
    chunk.chunk_tag["block_entities"] = tags
    tags.append(nbtlib.Compound({"id": nbtlib.String("minecraft:chest"), "x": nbtlib.Int(px),
                                 "y": nbtlib.Int(gy), "z": nbtlib.Int(pz),
                                 "Items": nbtlib.List[nbtlib.Compound]([])}))
    opened = []
    real_edit = app._edit_nbt_item
    app._edit_nbt_item = lambda label, item: opened.append(label)
    if "Edit Block…" not in app.SELECT_ACTIONS:
        click(centre(app._select_button_rect(app.SELECT_ACTIONS.index("More ▾"))))
    click(centre(app._select_button_rect(app.SELECT_ACTIONS.index("Edit Block…"))))
    check("Edit Block… works without a selection", app.pick_armed == "edit", app.status)
    shot("bt_edit_armed.png")
    click(scene)
    check("Edit Block… opens the chest", opened and "chest" in opened[0], opened)
    check("no selection made by that click", not app.selection_world, app.selection_world)
    app._edit_nbt_item = real_edit
    tags.pop()
    app._pick_block = real_pick

    # ---- Paste: Pick Up ----
    from daiku.editing.schematic import Schematic
    s = Schematic(np.ones((2, 2, 2), dtype=np.uint16), [B("minecraft:air"), B("minecraft:stone")], name="s")
    app._start_paste(s)
    app.paste_dest = (px, gy + 1, pz)
    x, y, _w, _h = app._tool_panel_rect()
    shot("bt_paste.png")
    y2 = y + 28
    click((x + 204 + 42, y2 + 472 + 17))
    check("Pick Up button", app.paste_dest is None, app.status)

    print("FAILS", fails, flush=True)
    app._ask_save_changes = lambda: False
    app._shutdown()
    import os; os._exit(0)


if __name__ == "__main__":
    main()
