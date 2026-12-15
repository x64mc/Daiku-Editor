"""Third round: Fill stays chosen, title switch, several Replace-with blocks,
ticking blocks in the picker, selection shading, text fit. Args: world, out."""
import sys
from pathlib import Path


def main():
    import pygame
    from daiku.pygame_app import PygameEditor  # first: PyOpenGL options
    from OpenGL.GL import glFinish, glReadPixels, GL_RGB, GL_UNSIGNED_BYTE
    import numpy as np
    from daiku import preferences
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

    def shot(name, panel=False):
        for _ in range(3):
            app._draw()
        w, h = app.size
        px = np.frombuffer(glReadPixels(0, 0, w, h, GL_RGB, GL_UNSIGNED_BYTE), np.uint8).reshape(h, w, 3)[::-1]
        if panel:
            x, y, pw, ph = app._tool_panel_rect()
            px = px[max(0, y - 10):y + ph + 10, 0:x + pw + 200]
        pygame.image.save(pygame.surfarray.make_surface(px.swapaxes(0, 1).copy()), str(out / name))

    def click(pos):
        app._event(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=pos))
        app._event(pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=pos))

    c = [int(v) for v in app.camera_pos]
    base = (c[0] + 4, c[1] - 20, c[2] + 4)
    session = EditSession(app.world, app.dimension, app._edit_chunks)
    for dx in range(20):
        for dz in range(20):
            session.set(base[0] + dx, base[1], base[2] + dz, B("minecraft:stone"))
    app._save_edited_chunks(session.take_touched())
    box = (base, (base[0] + 19, base[1], base[2] + 19))

    def counts():
        s = EditSession(app.world, app.dimension, app._edit_chunks)
        out = {}
        for dx in range(20):
            for dz in range(20):
                n = s.get(base[0] + dx, base[1], base[2] + dz).name.partition(":")[2]
                out[n] = out.get(n, 0) + 1
        return out

    # ---- 1. Choosing Fill opens no picker; Fill keeps the tool ----
    app._set_selection(box)
    app._set_tool("fill")
    check("choosing Fill opens no picker", not app.block_picker_open and app.active_tool == "fill")
    app.fill_replacing = False
    app.fill_block = B("minecraft:stone")
    app._confirm_fill()
    check(f"after Fill the tool stays ({app.active_tool})", app.active_tool == "fill")

    # ---- 2. The yellow title switches Fill <-> Replace ----
    x, y, _w, _h = app._tool_panel_rect()
    click((x + 220, y + 18))
    check("Replace tab", app.fill_replacing and not app.block_picker_open)
    x, y, _w, _h = app._tool_panel_rect()
    click((x + 80, y + 18))
    check("Fill tab", not app.fill_replacing)
    check("default shading 25%", app.options["selection_opacity"] == 25
          and app.options["chunk_selection_opacity"] == 25)
    app._set_replacing(True)
    check("still the Fill tool", app.active_tool == "fill")

    # ---- 3. Replace with several blocks, each its own share ----
    app.fill_match, app.fill_block = "exact", B("minecraft:stone")
    app.replace_block = B("minecraft:granite"); app._set_replace_percent(15)
    app.replace_more = [[B("minecraft:diorite"), 15.0], [B("minecraft:andesite"), 20.0]]
    app._confirm_fill()
    got = counts()
    print("counts", got, app.status, flush=True)
    check(f"granite ~15% ({got.get('granite', 0)})", 30 <= got.get("granite", 0) <= 95)
    check(f"diorite ~15% ({got.get('diorite', 0)})", 30 <= got.get("diorite", 0) <= 95)
    check(f"andesite ~20% ({got.get('andesite', 0)})", 45 <= got.get("andesite", 0) <= 120)
    check(f"stone ~50% left ({got.get('stone', 0)})", 150 <= got.get("stone", 0) <= 250)
    check(f"still on Fill after Replace ({app.active_tool})", app.active_tool == "fill")
    app._history_step(app.undo_stack, app.redo_stack, undo=True)
    check(f"one undo restores all ({counts()})", counts() == {"stone": 400})
    # Twice 15%, the way the tester did it: Fill stays, the blocks stay.
    app.replace_more = []
    app._confirm_fill()
    first = counts().get("granite", 0)
    app.replace_block = B("minecraft:diorite")
    app._confirm_fill()
    got = counts()
    check(f"two runs in a row ({got})", got.get("granite") == first and 20 <= got.get("diorite", 0) <= 90)
    app._history_step(app.undo_stack, app.redo_stack, undo=True)
    app._history_step(app.undo_stack, app.redo_stack, undo=True)
    # Too much in all: refused.
    app.replace_block = B("minecraft:granite"); app._set_replace_percent(60)
    app.replace_more = [[B("minecraft:diorite"), 50.0]]
    undo = len(app.undo_stack)
    app._confirm_fill()
    check(f"over 100% refused ({app.status})", len(app.undo_stack) == undo)
    app._set_replace_percent(15); app.replace_more = []

    # ---- 4. Ticking several blocks in the picker ----
    app._open_block_picker("replace_more", multi=True)
    for name in ("minecraft:diorite", "minecraft:andesite", "minecraft:diorite"):
        app._tick_picker_block(name)
    app._tick_picker_block("minecraft:diorite")
    shot("picker_multi.png")
    app._close_block_picker(commit=True)
    names = [s.name for s, _p in app.replace_more]
    check(f"two blocks added {names}", names == ["minecraft:andesite", "minecraft:diorite"])
    check(f"each 15% {[p for _s, p in app.replace_more]}", all(p == 15 for _s, p in app.replace_more))
    shot("replace_more_panel.png", panel=True)
    x, y, pw, ph = app._tool_panel_rect()
    check(f"panel fits ({y + ph} <= {app.size[1] - 92})", y + ph <= app.size[1] - 92)
    # A share typed in the row's box.
    app._focus_field("num_more_0")
    for ch in "25":
        app._event(pygame.event.Event(pygame.TEXTINPUT, text=ch))
    app._unfocus_field()
    check(f"typed share ({app.replace_more[0][1]})", app.replace_more[0][1] == 25)
    app._remove_replace_more(1)
    check("row removed", len(app.replace_more) == 1)
    app.replace_more = []

    # ---- 5. The Find list from the picker ----
    app.find_list_text = "*_carpet"
    app._set_fill_match("list")
    check("List opens the picker for ticking", app.block_picker_open and app.block_picker_multi)
    for name in ("minecraft:white_wool", "minecraft:red_wool"):
        app._tick_picker_block(name)
    app._close_block_picker(commit=True)
    check(f"list text ({app.find_list_text})", app.find_list_text == "*_carpet,white_wool,red_wool")
    app._choose_find_list()
    check(f"ticked again on reopen {app.block_picker_checked}",
          app.block_picker_checked == ["minecraft:white_wool", "minecraft:red_wool"])
    app._close_block_picker(commit=False)
    app.find_list_text = ""
    app._focus_field("find_list_text")
    for ch in "*_wool":
        app._event(pygame.event.Event(pygame.TEXTINPUT, text=ch))
    check(f"* can be typed ({app.find_list_text})", app.find_list_text == "*_wool")
    app._unfocus_field()
    shot("replace_list_panel.png", panel=True)

    # ---- 6. Selection shading ----
    app._set_tool("select")
    app._set_selection_opacity("selection_opacity", 45, save=True)
    check("shading saved", preferences.load_options()["selection_opacity"] == 45)
    check("alpha follows", abs(app._selection_alpha() - 0.45) < 1e-6)
    shot("select_shading_45.png")
    shot("select_panel.png", panel=True)
    app._set_selection_opacity("selection_opacity", 25, save=True)
    app._set_tool("chunk")
    shot("chunk_panel.png", panel=True)
    check("chunk has its own", abs(app._selection_alpha(True) - 0.25) < 1e-6)

    # ---- 7. Text fits ----
    t, size = app._shrink_text("A very long hint that certainly does not fit in a small box at all", 120, 12, False)
    check(f"shrink fits ({app._text_width(t, size)} <= 120, size {size})", app._text_width(t, size) <= 120)
    app._set_tool("fill"); app.fill_replacing = False
    shot("fill_panel.png", panel=True)
    print("FAILS", fails, flush=True)
    app._shutdown(); pygame.quit()


if __name__ == "__main__":
    main()
