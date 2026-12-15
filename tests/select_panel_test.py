"""The Select panel's More button and the Filter / Biome tabs. Args: world, out."""
import sys
from pathlib import Path


def main():
    import pygame
    from daiku.pygame_app import PygameEditor  # first: PyOpenGL options
    import daiku.pygame_app as appmod
    from OpenGL.GL import glFinish, glReadPixels, GL_RGB, GL_UNSIGNED_BYTE
    import numpy as np
    world, out = Path(sys.argv[1]), Path(sys.argv[2]); out.mkdir(parents=True, exist_ok=True)
    app = PygameEditor(); pygame.display.flip = glFinish
    app._ask_save_changes = lambda: False
    app._load_world(world); app.screen = "editor"
    fails = []

    def check(name, ok):
        print(("PASS " if ok else "FAIL ") + name, flush=True)
        if not ok:
            fails.append(name)

    def click(rect):
        pos = (int(rect[0] + rect[2] / 2), int(rect[1] + rect[3] / 2))
        app._event(pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=pos, button=1))
        app._event(pygame.event.Event(pygame.MOUSEBUTTONUP, pos=pos, button=1))

    def shot(name):
        for _ in range(3):
            app._draw()
        w, h = app.size
        px = np.frombuffer(glReadPixels(0, 0, w, h, GL_RGB, GL_UNSIGNED_BYTE), np.uint8).reshape(h, w, 3)[::-1]
        pygame.image.save(pygame.surfarray.make_surface(px.swapaxes(0, 1).copy()), str(out / name))

    for _ in range(3):
        app._draw()
    app._set_tool("select")
    c = tuple(int(v) for v in app.camera_pos)
    app._set_selection(((c[0], c[1] - 10, c[2]), (c[0] + 4, c[1] - 6, c[2] + 4)))
    check(f"8 buttons at first {app.SELECT_ACTIONS}", len(app.SELECT_ACTIONS) == 8 and "Select Chunks" not in app.SELECT_ACTIONS)
    h0 = app._tool_panel_rect()[3]
    shot("select_less.png")
    click(app._select_button_rect(app.SELECT_ACTIONS.index("More ▾")))
    check(f"More opens 5 more ({len(app.SELECT_ACTIONS)})", len(app.SELECT_ACTIONS) == 13 and "Hollow" in app.SELECT_ACTIONS)
    check("the panel grows", app._tool_panel_rect()[3] == h0 + 5 * 34)
    shot("select_more.png")
    before = len(app.undo_stack)
    click(app._select_button_rect(app.SELECT_ACTIONS.index("Edit Block…")))
    check("Edit Block… arms a click", app.pick_armed == "edit")
    app.pick_armed = None
    click(app._select_button_rect(app.SELECT_ACTIONS.index("Less ▴")))
    check("Less closes it", len(app.SELECT_ACTIONS) == 8)
    click(app._select_button_rect(app.SELECT_ACTIONS.index("Copy")))
    check(f"Copy still works ({app.status[:50]})", "Cop" in app.status)
    check(f"{len(appmod.TOOLS)} tools on the bar", len(appmod.TOOLS) == 8)
    app._set_tool("biome")
    shot("biome_tab.png")
    app._set_tool("filter")
    shot("filter_tab.png")
    print("FAILS", fails, flush=True)
    app._shutdown(); pygame.quit()


if __name__ == "__main__":
    main()
