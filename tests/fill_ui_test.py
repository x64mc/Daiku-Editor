"""Drive MCEdit-style Fill/Replace through real events: picker, R/X/Enter, % slider and field."""
import sys, time
from collections import Counter
from pathlib import Path


def main():
    import numpy as np, pygame
    from OpenGL.GL import glFinish, glReadPixels, GL_RGB, GL_UNSIGNED_BYTE
    from daiku.pygame_app import PygameEditor
    from daiku.world.chunk import BlockState

    world, out = Path(sys.argv[1]), Path(sys.argv[2])
    app = PygameEditor(); pygame.display.flip = glFinish
    app._ask_save_changes = lambda: False
    app._load_world(world); app.screen = "editor"
    app.camera_pos[:] = [-170.0, 82.0, -845.0]; app.yaw, app.pitch = -30.0, -35.0
    ev = app._event

    def key(k, uni=""):
        ev(pygame.event.Event(pygame.KEYDOWN, key=k, mod=0, unicode=uni))

    def type_text(text):
        for ch in text:
            ev(pygame.event.Event(pygame.KEYDOWN, key=0, mod=0, unicode=ch))
            ev(pygame.event.Event(pygame.TEXTINPUT, text=ch))

    def click(pos, button=1):
        ev(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=button, pos=pos))
        ev(pygame.event.Event(pygame.MOUSEBUTTONUP, button=button, pos=pos))

    def run(limit=30):
        t0 = time.perf_counter(); n = 0
        while time.perf_counter() - t0 < limit:
            pygame.event.pump(); app._draw(); n += 1
            if n > 30 and not app.mesh_jobs and app.mesh_candidate_iterator is None and not app.mesh_priority_queue:
                break

    def grab(name, crop=None):
        for _ in range(3):
            pygame.event.pump(); app._draw()
        glFinish(); w, h = app.size
        px = np.frombuffer(glReadPixels(0, 0, w, h, GL_RGB, GL_UNSIGNED_BYTE), np.uint8).reshape(h, w, 3)[::-1]
        if crop:
            x0, y0, x1, y1 = crop; px = px[y0:y1, x0:x1]
        pygame.image.save(pygame.surfarray.make_surface(px.swapaxes(0, 1).copy()), str(out / name))

    def count():
        c = Counter()
        from daiku.editing.schematic import extract_iter
        it = extract_iter(app._edit_chunk, *app.selection_world)
        try:
            while True:
                next(it)
        except StopIteration as s:
            sch = s.value
        for i, n in zip(*__import__("numpy").unique(sch.blocks, return_counts=True)):
            c[sch.palette[i].name.split(":")[1]] += int(n)
        return c

    run(60)
    app._set_tool("fill"); print("fill w/o selection:", app.active_tool, "|", app.status)
    low, high = (-190, 58, -870), (-181, 72, -861)
    app.selection_world = (low, high); app._update_selection_size()
    before = count(); print("before:", before.most_common(6))

    fails = []

    def check(name, ok):
        print(("PASS " if ok else "FAIL ") + name, flush=True)
        if not ok:
            fails.append(name)

    # --- choosing the tool opens no picker; the block button does ---
    key(pygame.K_3, "3")
    check("no picker when Fill is chosen", app.active_tool == "fill" and not app.block_picker_open)
    px, py, _pw, _ph = app._tool_panel_rect()
    click((px + 150, py + 80))  # the Fill-with block button
    print("tool:", app.active_tool, "| picker:", app.block_picker_open, app.block_picker_target,
          "| selected:", app.block_picker_selected)
    check("block button opens the picker", app.block_picker_open and app.block_picker_target == "fill")
    type_text("gran")
    print("search 'gran':", app.block_picker_results[:4], "->", app.block_picker_selected)
    key(pygame.K_DOWN); print("down ->", app.block_picker_selected)
    grab("picker_fill.png")
    key(pygame.K_UP)
    key(pygame.K_RETURN)
    print("fill block:", app.fill_block, "| status:", app.status)
    grab("panel_fill.png")
    grab("panel_fill_crop.png", (0, 40, 420, 300))

    # --- R: replace mode, picker for Replace with ---
    key(pygame.K_r, "r")
    check("R: replace mode, no picker", app.fill_replacing and not app.block_picker_open)
    px, py, _pw, _ph = app._tool_panel_rect()
    click((px + 150, py + app._fill_rows()["with"] + 50))  # the Replace-with block button
    print("replacing:", app.fill_replacing, "| picker:", app.block_picker_open, app.block_picker_target)
    check("Replace-with button opens its picker", app.block_picker_open and app.block_picker_target == "replace")
    type_text("glass")
    print("search 'glass' ->", app.block_picker_selected)
    grab("picker_replace.png")
    key(pygame.K_RETURN)
    find = before.most_common(1)[0][0] if before.most_common(1)[0][0] != "air" else before.most_common(2)[1][0]
    app._set_slot_block("fill", BlockState("minecraft:" + find))
    print("find:", app.fill_block.name, "-> replace with:", app.replace_block.name,
          "| recent fill:", [s.name for s in app.recent_blocks["fill"]])

    # --- % slider (drag) and number field ---
    tx, ty, tw, th = app.percent_track_rect
    ev(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=(tx + tw // 4, ty + 10)))
    print("slider click 1/4:", app.replace_percent)
    ev(pygame.event.Event(pygame.MOUSEMOTION, pos=(tx + tw + 40, ty + 10), rel=(1, 0), buttons=(1, 0, 0)))
    print("drag past right end:", app.replace_percent)
    ev(pygame.event.Event(pygame.MOUSEMOTION, pos=(tx - 40, ty + 10), rel=(1, 0), buttons=(1, 0, 0)))
    print("drag past left end:", app.replace_percent)
    ev(pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=(tx - 40, ty + 10)))
    field = next(r for r, a, _d in app._tool_panel_controls() if a == "percent_text")
    click((field[0] + 10, field[1] + 10)); print("field focus:", app.block_field_focus)
    type_text("250"); print("typed '250' ->", repr(app.percent_text))
    for _ in range(5):
        key(pygame.K_BACKSPACE)
    type_text("40"); key(pygame.K_RETURN)
    print("typed 40 ->", app.replace_percent, "| status:", app.status, "| tool still:", app.active_tool)
    grab("panel_replace.png")
    grab("panel_replace_crop.png", (0, 40, 420, 450))

    # --- Swap twice (X), Keep Data toggle, Enter = Replace ---
    key(pygame.K_x, "x"); print("swap:", app.fill_block.name, "->", app.replace_block.name)
    key(pygame.K_x, "x"); print("swap back:", app.fill_block.name, "->", app.replace_block.name)
    t = time.perf_counter(); key(pygame.K_RETURN)
    after = count()
    print(f"replace 40%: {app.status} ({time.perf_counter()-t:.2f}s) | tool now: {app.active_tool}")
    print(f"  {find}: {before[find]} -> {after[find]}, glass: {after['glass']} "
          f"(expected ~{before[find] * 0.4:.0f})")
    check(f"40% replaced ({after['glass']} of {before[find]})", 0.25 * before[find] <= after["glass"] <= 0.55 * before[find])
    check("tool stays Fill", app.active_tool == "fill")
    app._history_step(app.undo_stack, app.redo_stack, undo=True)
    print("undo restores:", count() == before)
    check("undo restores", count() == before)

    # --- plain Fill with the picked block ---
    app._set_tool("fill"); key(pygame.K_ESCAPE)
    key(pygame.K_r, "r")  # back to Fill (no picker on leaving replace)
    print("replacing:", app.fill_replacing, "| picker:", app.block_picker_open)
    key(pygame.K_RETURN); print("fill:", app.status, dict(count()))
    app._history_step(app.undo_stack, app.redo_stack, undo=True)
    print("undo restores:", count() == before)
    print("FAILS", fails, flush=True)
    app._shutdown(); pygame.quit()


if __name__ == "__main__":
    main()
