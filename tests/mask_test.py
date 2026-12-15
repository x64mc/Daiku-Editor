"""No Windows user folder on screen: masking, and consecutive screenshots."""
import os, sys, shutil, time
from pathlib import Path


def main():
    world, out = Path(sys.argv[1]), Path(sys.argv[2])
    settings = out / "settings"
    shutil.rmtree(settings, ignore_errors=True)
    os.environ["MCEDIT_SETTINGS_DIR"] = str(settings)
    from daiku.reports import mask_home
    fails = []

    def check(name, ok, info=""):
        print(("ok   " if ok else "FAIL ") + name, info, flush=True)
        if not ok:
            fails.append(name)

    home = str(Path.home())
    user = Path(home).name
    for sample in (home + r"\Documents\MCEdit\Schematics", home.replace("\\", "/") + "/AppData/x.png",
                   home.upper() + r"\Desktop", "Exported to " + home + r"\a.schem and " + home + r"\b.schem"):
        masked = mask_home(sample)
        check(f"masked: {masked}", user.lower() not in masked.lower() and "%USERPROFILE%" in masked)
    check("other text unchanged", mask_home("Selected 12 blocks") == "Selected 12 blocks")

    import pygame
    from OpenGL.GL import glFinish
    from daiku.pygame_app import PygameEditor
    app = PygameEditor(); pygame.display.flip = glFinish
    app._ask_save_changes = lambda: False
    long_path = home + r"\AppData\Local\Temp\some\very\long\folder\name\that\needs\cutting\x.schem"
    fitted = app._fit_text(long_path, 200, 12)
    check("cut path keeps no part of the name", user.lower() not in fitted.lower(), fitted)
    check("text width uses the masked text",
          app._text_width(long_path, 12) == app._text_width(mask_home(long_path), 12))

    app._load_world(world); app.screen = "editor"
    t0 = time.perf_counter(); n = 0
    while time.perf_counter() - t0 < 30:
        pygame.event.pump(); app._draw(); n += 1
        if n > 30 and not app.mesh_jobs and app.mesh_candidate_iterator is None and not app.mesh_priority_queue:
            break
    key = pygame.event.Event(pygame.KEYDOWN, key=pygame.K_F2, mod=0, unicode="", scancode=0)
    for _ in range(3):
        app._event(key); app._draw()
    check("status has no folder path", home.lower() not in app.status.lower() and user.lower() not in app.status.lower(),
          app.status)
    app.status = "Exported to " + home + r"\Documents\MCEdit\Schematics\test.schem"
    app._draw()
    app._event(key)
    shots = sorted((settings / "screenshots").glob("*.png"), key=lambda p: p.stat().st_mtime_ns)
    check("4 screenshots", len(shots) == 4, len(shots))
    shutil.copy(shots[2], out / "third.png"); shutil.copy(shots[3], out / "export_status.png")
    app._shutdown()
    print("FAILS", fails, flush=True)


if __name__ == "__main__":
    main()
