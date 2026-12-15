"""The × on a recent world's row takes it off the list. Args: world, out."""
import json
import os
import sys
from pathlib import Path


def main():
    world, out = Path(sys.argv[1]), Path(sys.argv[2])
    from daiku.recent import settings_directory
    settings = settings_directory()
    entries = [{"path": str(world), "name": f"Test world {i}", "opened": 1000 + i} for i in range(1, 4)]
    entries[1]["path"] = str(world.parent / "gone_world")
    entries.append({"path": str(world), "name": "とても長い日本語のワールドの名前がここに入ります長い長い", "opened": 900})
    (settings / "recent_worlds.json").write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8")

    import pygame
    import daiku.pygame_app as pa  # first: PyOpenGL options
    from OpenGL.GL import glFinish, glReadPixels, GL_RGB, GL_UNSIGNED_BYTE
    import numpy as np
    app = pa.PygameEditor(); pygame.display.flip = glFinish
    app._ask_save_changes = lambda: False
    fails = []

    def check(name, ok):
        print(("PASS " if ok else "FAIL ") + name, flush=True)
        if not ok:
            fails.append(name)

    def shot(name):
        for _ in range(3):
            app._draw()
        w, h = app.size
        px = np.frombuffer(glReadPixels(0, 0, w, h, GL_RGB, GL_UNSIGNED_BYTE), np.uint8).reshape(h, w, 3)[::-1]
        pygame.image.save(pygame.surfarray.make_surface(px.swapaxes(0, 1).copy()), str(out / name))

    def click(pos):
        app._event(pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=pos, button=1))
        app._event(pygame.event.Event(pygame.MOUSEBUTTONUP, pos=pos, button=1))

    check("4 rows", len(app._home_recent_rects()) == 4)
    rows = app._home_recent_rects()
    fx, fy, fw, fh = app._recent_forget_rect(rows[1][0])
    pygame.mouse.set_pos((int(fx + fw / 2), int(fy + fh / 2)))
    shot("before.png")
    click((int(fx + fw / 2), int(fy + fh / 2)))
    names = [e["name"] for e in app.recent_worlds]
    check(f"slot 2 removed {names}", names == ["Test world 1", "Test world 3", entries[3]["name"]])
    saved = [e["name"] for e in json.loads((settings / "recent_worlds.json").read_text(encoding="utf-8"))]
    check("list file saved", saved == names)
    check("world not opened", app.screen == "home" and app.world is None)
    print("status:", app.status, flush=True)
    check("the world itself kept", (world / "level.dat").is_file())
    shot("after.png")
    # A click on the row itself (not the ×) still opens the world.
    rx, ry, rw, rh = app._home_recent_rects()[0][0]
    click((int(rx + 100), int(ry + rh / 2)))
    check("row click opens", app.screen == "editor" and app.world is not None)
    print("FAILS", fails, flush=True)
    app._shutdown(); pygame.quit()


if __name__ == "__main__":
    main()
