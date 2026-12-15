"""Folder options (schematics / screenshots) and the main menu folder buttons."""
import os, sys, shutil
from pathlib import Path


def main():
    out = Path(sys.argv[1])
    settings = out / "settings"
    shutil.rmtree(out, ignore_errors=True); out.mkdir(parents=True)
    os.environ["MCEDIT_SETTINGS_DIR"] = str(settings)
    import pygame
    from OpenGL.GL import glFinish
    from daiku.pygame_app import PygameEditor
    from daiku import preferences, reports
    fails = []

    def check(name, ok, info=""):
        print(("ok   " if ok else "FAIL ") + name, info, flush=True)
        if not ok:
            fails.append(name)

    key = lambda k: pygame.event.Event(pygame.KEYDOWN, key=k, mod=0, unicode="", scancode=0)
    app = PygameEditor(); pygame.display.flip = glFinish
    app._ask_save_changes = lambda: False
    opened = []
    app._open_in_explorer = lambda folder: opened.append(Path(folder))

    # defaults
    check("defaults are empty", app.options["schematic_folder"] == "" and app.options["screenshot_folder"] == "")
    rects = app._home_folder_rects()
    click = lambda r: app._click((int(r[0] + 20), int(r[1] + 10)))
    click(rects["screenshots"])
    check("Screenshots… opens the default folder (made if missing)",
          opened and opened[-1] == settings / "screenshots" and opened[-1].is_dir(), opened)
    click(rects["schematics"])
    check("Schematics… opens the default schematics folder",
          opened[-1] == app._default_schematic_folder(), opened[-1])

    # chosen folders (as OK in Options would give them)
    shots, schem = out / "my shots", out / "my schematics"
    schem.mkdir()
    result = dict(app.options, screenshot_folder=str(shots), schematic_folder=str(schem))
    app.schematic_dir = out  # a folder used earlier this session
    app._run_dialog = lambda dialog: result
    app._open_options()
    check("options saved to disk", preferences.load_options()["screenshot_folder"] == str(shots)
          and preferences.load_options()["schematic_folder"] == str(schem))
    check("Import / Export start in the new schematics folder", app._schematic_folder() == str(schem),
          app._schematic_folder())
    click(rects["screenshots"])
    check("Screenshots… opens the chosen folder (made)", opened[-1] == shots and shots.is_dir(), opened[-1])
    click(rects["schematics"])
    check("Schematics… opens the chosen folder", opened[-1] == schem, opened[-1])
    app._event(key(pygame.K_F2))
    check("F2 saves into the chosen folder", len(list(shots.glob("*.png"))) == 1, list(shots.glob("*.png")))
    app._draw()
    for _ in range(2):
        pygame.event.pump(); app._draw()
    shutil.copy(next(shots.glob("*.png")), out / "home_before.png")
    app._event(key(pygame.K_F2))
    shutil.copy(max(shots.glob("*.png"), key=lambda p: p.stat().st_mtime_ns), out / "home.png")

    # a chosen schematics folder that was deleted: back to the default
    missing = dict(app.options, schematic_folder=str(out / "gone"))
    app._run_dialog = lambda dialog: missing
    app._open_options()
    check("missing schematics folder falls back to the default",
          app._configured_schematic_folder() == app._default_schematic_folder())

    # the Options dialog itself: picture, and the Default buttons
    del app._run_dialog
    app.options = dict(app.options, schematic_folder=str(schem), screenshot_folder=str(shots))
    from daiku.extra_tools_ui import OptionsDialog
    dialog = OptionsDialog(app.options)
    app.dialog = dialog
    for _ in range(2):
        pygame.event.pump(); app._draw()
    app._event(key(pygame.K_F2))
    shutil.copy(max(shots.glob("*.png"), key=lambda p: p.stat().st_mtime_ns), out / "options.png")
    defaults = [b for b in dialog.buttons(app) if b[0] == "Default"]
    for b in defaults:
        b[2]()
    check("Default buttons clear both folders", dialog.options["schematic_folder"] == ""
          and dialog.options["screenshot_folder"] == "", (dialog.options["schematic_folder"], dialog.options["screenshot_folder"]))
    check("Change… buttons present", sum(1 for b in dialog.buttons(app) if b[0] == "Change…") == 2)
    for _ in range(2):
        pygame.event.pump(); app._draw()
    app.screenshot_requested = True; app._draw()
    shutil.copy(max(shots.glob("*.png"), key=lambda p: p.stat().st_mtime_ns), out / "options_default.png")
    app.dialog = None
    app._shutdown()
    print("FAILS", fails, flush=True)


if __name__ == "__main__":
    main()
