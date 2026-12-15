"""Entity display modes, F3 hide UI, F2 screenshots (editor, hidden UI,
question box), and the message log."""
import os, sys, time, shutil
from pathlib import Path


def main():
    world, out = Path(sys.argv[1]), Path(sys.argv[2])
    settings = out / "settings"
    shutil.rmtree(settings, ignore_errors=True)
    os.environ["MCEDIT_SETTINGS_DIR"] = str(settings)
    import numpy as np, pygame
    from OpenGL.GL import glFinish
    from daiku.pygame_app import PygameEditor
    from daiku import reports
    fails = []

    def check(name, ok, info=""):
        print(("ok   " if ok else "FAIL ") + name, info, flush=True)
        if not ok:
            fails.append(name)

    def key(k, mod=0):
        return pygame.event.Event(pygame.KEYDOWN, key=k, mod=mod, unicode="", scancode=0)

    app = PygameEditor(); pygame.display.flip = glFinish
    app._ask_save_changes = lambda: False
    app._load_world(world); app.screen = "editor"
    t0 = time.perf_counter()
    while not app.entity_index.done and time.perf_counter() - t0 < 10:
        time.sleep(0.05)
    best = max(app.entity_index.chunks.items(), key=lambda kv: len(kv[1]))
    p = best[1]["pos"].mean(axis=0)
    app.camera_pos[:] = [float(p[0]), float(p[1]) + 6.0, float(p[2]) + 9.0]; app.yaw, app.pitch = 0.0, -32.0
    t0 = time.perf_counter(); n = 0
    while time.perf_counter() - t0 < 40:
        pygame.event.pump(); app._draw(); n += 1
        if n > 30 and not app.mesh_jobs and app.mesh_candidate_iterator is None and not app.mesh_priority_queue:
            break
    shots = settings / "screenshots"

    def shoot(name):
        before = set(shots.glob("*.png")) if shots.exists() else set()
        app._event(key(pygame.K_F2)); app._draw()
        new = sorted(set(shots.glob("*.png")) - before)
        if new:
            shutil.copy(new[-1], out / name)
        return new

    # --- entity display modes ---
    modes = {}
    for models, outlines, name in ((True, True, "models_outlines"), (False, True, "boxes_only"),
                                   (False, False, "hidden"), (True, False, "models_only")):
        app.show_entities, app.show_entity_outlines = models, outlines
        for _ in range(2):
            pygame.event.pump(); app._draw()
        modes[name] = (app.entity_list, app.entity_records is not None)
        new = shoot(f"mode_{name}.png")
        check(f"screenshot for {name}", len(new) == 1, new)
    check("boxes only: entity list drawn", modes["boxes_only"][0] != 0 and modes["boxes_only"][1])
    check("both off: nothing drawn, no labels", modes["hidden"] == (0, False), modes["hidden"])
    check("models: list drawn", modes["models_outlines"][0] != 0 and modes["models_only"][0] != 0)
    a = pygame.image.load(str(out / "mode_boxes_only.png")); b = pygame.image.load(str(out / "mode_hidden.png"))
    diff = np.abs(pygame.surfarray.array3d(a).astype(int) - pygame.surfarray.array3d(b).astype(int)).sum()
    check("boxes-only frame differs from hidden frame", diff > 0, diff)
    app.show_entities, app.show_entity_outlines = True, True

    # --- F3 hides the UI; clicks do nothing; Esc brings it back ---
    app.selection_world = None
    app._event(key(pygame.K_F3))
    check("F3 hides the UI", app.ui_hidden)
    app.toast = None  # (the note would fade out before a real screenshot)
    new = shoot("ui_hidden.png")
    check("screenshot with UI hidden", len(new) == 1)
    img = pygame.surfarray.array3d(pygame.image.load(str(out / "ui_hidden.png")))
    w, h = app.size
    top_bar = img[:, :40].reshape(-1, 3)
    check("no top bar in the hidden-UI picture", not np.all(top_bar.mean(axis=0) < 40), top_bar.mean(axis=0))
    tool = app.active_tool
    app._event(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=(w // 2, h // 2)))
    app._event(pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=(w // 2, h // 2)))
    check("click while hidden changes nothing", app.selection_anchor is None or app.selection_world is None,
          (app.selection_anchor, app.selection_world))
    check("click while hidden shows the hint", app.toast is not None and "F3" in app.toast[0])
    app._event(key(pygame.K_ESCAPE))
    check("Esc shows the UI again", not app.ui_hidden and app.screen == "editor")
    app._event(key(pygame.K_F3)); app._event(key(pygame.K_F3))
    check("F3 twice: UI back", not app.ui_hidden)
    new = shoot("ui_shown.png")
    check("status names the screenshot file", "Screenshot saved" in app.status and new[-1].name in app.status and str(Path.home()) not in app.status, app.status)

    # --- F2 inside the editor's question box ---
    before = set(shots.glob("*.png"))
    pygame.event.clear()
    pygame.event.post(key(pygame.K_F2)); pygame.event.post(key(pygame.K_ESCAPE))
    answer = app._ask("Test question for a screenshot", ["details line"], [("OK", 1), ("Cancel", 0)],
                      default=1, cancel=0)
    new = sorted(set(shots.glob("*.png")) - before)
    check("F2 in a question box saves a picture, Esc still cancels", len(new) == 1 and answer == 0, (new, answer))
    if new:
        shutil.copy(new[-1], out / "question.png")

    # --- message log ---
    reports.log_message("World not found", "C:\\somewhere\n\nThe world was moved or deleted.")
    log = settings / reports.MESSAGE_LOG
    check("message log written", log.is_file() and "World not found" in log.read_text(encoding="utf-8"))

    # --- home screen F2 ---
    app.screen = "home"
    new = shoot("home.png")
    check("F2 on the main menu", len(new) == 1)
    app.screen = "editor"
    app._shutdown()
    print("FAILS", fails, flush=True)


if __name__ == "__main__":
    main()
