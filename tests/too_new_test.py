"""Worlds from 26.1 or newer are refused and left as they are. Args: world, out."""
import gzip
import hashlib
import shutil
import sys
from pathlib import Path


def make_world(level_dat: Path, folder: Path, data_version: int, new_layout: bool) -> Path:
    """A small world folder: the fixture's level.dat with another DataVersion."""
    import nbtlib
    folder.mkdir(parents=True)
    with gzip.open(level_dat, "rb") as stream:
        level = nbtlib.File.parse(stream, byteorder="big")
    level["Data"]["DataVersion"] = nbtlib.Int(data_version)
    level.save(folder / "level.dat", gzipped=True, byteorder="big")
    if new_layout:  # 26.1: no region/ and playerdata/ at the top
        (folder / "dimensions" / "minecraft" / "overworld" / "region").mkdir(parents=True)
        (folder / "players" / "data").mkdir(parents=True)
        (folder / "data" / "minecraft").mkdir(parents=True)
    else:
        (folder / "region").mkdir()
    return folder


def snapshot(folder: Path) -> dict:
    return {str(p.relative_to(folder)): hashlib.sha1(p.read_bytes()).hexdigest() if p.is_file() else "dir"
            for p in sorted(folder.rglob("*"))}


def main():
    world, out = Path(sys.argv[1]), Path(sys.argv[2])
    fails = []

    def check(name, ok):
        print(("PASS " if ok else "FAIL ") + name, flush=True)
        if not ok:
            fails.append(name)

    from daiku import versions
    kinds = {v: versions.support(v) for v in (0, 2730, 2860, 4671, 4700, 4763, 4764, 4786, 4790, 4903, 5023, 5136, 9999)}
    print("support:", kinds, flush=True)
    check("1.17.1 and older stay legacy", kinds[0] == kinds[2730] == "legacy")
    check("1.18 to 1.21.11 stay ok", kinds[2860] == kinds[4671] == "ok")
    check("just after 1.21.11 still warns", kinds[4700] == kinds[4763] == "newer")
    check("26.1 snapshots and later are too new",
          all(kinds[v] == "too_new" for v in (4764, 4786, 4790, 4903, 5023, 5136, 9999)))
    names = {v: versions.name_for(v) for v in (4671, 4786, 4790, 4903, 5023, 5136)}
    print("names:", names, flush=True)
    check("26.x names", [names[v] for v in (4786, 4790, 4903, 5023, 5136)] == ["26.1", "26.1.2", "26.2", "26.3", "26.4"])
    check("a later one is named from the newest known", versions.name_for(5200).startswith("26.4+"))

    w261 = make_world(world / "level.dat", out / "w_26_1_2", 4790, True)
    w264 = make_world(world / "level.dat", out / "w_26_4", 5136, False)
    w_gap = make_world(world / "level.dat", out / "w_gap", 4700, False)
    before = {w: snapshot(w) for w in (w261, w264, w_gap)}

    import pygame
    import daiku.pygame_app as pa  # first: PyOpenGL options
    from OpenGL.GL import glFinish, glReadPixels, GL_RGB, GL_UNSIGNED_BYTE
    import numpy as np
    app = pa.PygameEditor(); pygame.display.flip = glFinish
    app._ask_save_changes = lambda: False
    asked = []

    def ask(message, details, buttons, default=None, cancel=None, keys=None):
        asked.append({"message": message, "details": tuple(details), "buttons": tuple(buttons), "default": default})
        return default  # Enter

    app._ask = ask

    def shot(name):
        for _ in range(3):
            app._draw()
        w, h = app.size
        px = np.frombuffer(glReadPixels(0, 0, w, h, GL_RGB, GL_UNSIGNED_BYTE), np.uint8).reshape(h, w, 3)[::-1]
        pygame.image.save(pygame.surfarray.make_surface(px.swapaxes(0, 1).copy()), str(out / name))

    def show(question, name):
        """The question as the editor draws it."""
        app.modal = {"message": question["message"], "details": question["details"],
                     "buttons": question["buttons"], "default": question["default"]}
        shot(name)
        app.modal = None

    # From the first screen: nothing opens.
    app._load_world(w261)
    check("26.1.2 from the first screen: asked once", len(asked) == 1)
    q = asked[-1] if asked else {"message": "", "details": (), "buttons": ()}
    print("question:", q["message"], "|", " / ".join(q["details"]), "|", q["buttons"], flush=True)
    check("the question names 26.1 and the world's version", "26.1" in q["message"] and q["message"].endswith("26.1.2"))
    check("only an OK button", [b[0] for b in q["buttons"]] == ["OK"])
    check("three lines of detail", len(q["details"]) == 3 and all(q["details"]))
    check("still the first screen, no world", app.world is None and app.screen == "home")
    if asked:
        show(q, "too_new_home.png")

    # With a world open: it stays open.
    app._load_world(world)
    check("the 1.21.11 world opens without a question", len(asked) == 1 and app.world is not None
          and app.world.path == world.resolve() and app.screen == "editor")
    app._load_world(w264)
    check("26.4 (old folder names): asked", len(asked) == 2 and asked[-1]["message"].endswith("26.4"))
    check("the open world stays", app.world is not None and app.world.path == world.resolve() and app.screen == "editor")
    if len(asked) == 2:
        show(asked[-1], "too_new_editor.png")
    app._load_world(w261)
    check("26.1.2 with a world open: asked, the open world stays",
          len(asked) == 3 and app.world.path == world.resolve())

    # Between 1.21.11 and 26.1: the warning as before; Enter is Cancel.
    app._load_world(w_gap)
    check("just after 1.21.11: Open / Cancel", len(asked) == 4
          and [b[0] for b in asked[-1]["buttons"]] == ["Open", "Cancel"] and asked[-1]["default"] is False)
    check("cancelled: the open world stays", app.world.path == world.resolve())

    after = {w: snapshot(w) for w in before}
    for w in before:
        check(f"{w.name}: not a byte changed, no session.lock", after[w] == before[w]
              and not (w / "session.lock").exists())
    print("FAILS", fails, flush=True)
    app._shutdown(); pygame.quit()


if __name__ == "__main__":
    main()
