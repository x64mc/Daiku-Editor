"""Entry point of the packaged Daiku Editor (DaikuEditor.exe).

The mesh worker processes are started with "spawn": in the packaged exe
each worker is the exe itself, and freeze_support() turns those runs into
workers before pygame, OpenGL or tkinter are loaded.

The exe has no console, so an error that stops the editor is written to
daiku-editor-error.log next to the exe (or in %TEMP%) and shown in a dialog.
"""
import multiprocessing
import os
import sys
import traceback
from pathlib import Path


def _report(error_text: str) -> None:
    for folder in (Path(sys.executable).parent, Path(os.environ.get("TEMP", "."))):
        try:
            log = folder / "daiku-editor-error.log"
            log.write_text(error_text, encoding="utf-8")
            break
        except OSError:
            log = None
    try:
        import tkinter
        from tkinter import messagebox
        root = tkinter.Tk()
        root.withdraw()
        where = f"\n\nDetails were saved to:\n{log}" if log else ""
        messagebox.showerror("Daiku Editor",error_text.strip().splitlines()[-1] + where, parent=root)
        root.destroy()
    except Exception:
        pass


def _open_crash_log():
    """A hard crash (in the graphics driver, say) skips Python's error
    handling; faulthandler still writes where it happened to
    daiku-editor-crash.log. The file is removed again after a normal exit."""
    import faulthandler
    for folder in (Path(sys.executable).parent, Path(os.environ.get("TEMP", "."))):
        try:
            path = folder / "daiku-editor-crash.log"
            if path.is_file() and path.stat().st_size > 0:
                # The last run crashed: keep its log under the time it was written.
                import time
                stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(path.stat().st_mtime))
                path.replace(folder / f"daiku-editor-crash-{stamp}.log")
            handle = open(path, "w", encoding="utf-8")
        except OSError:
            continue
        faulthandler.enable(handle, all_threads=True)
        return handle, path
    return None, None


def _close_crash_log(handle, path) -> None:
    if handle is None:
        return
    try:
        import faulthandler
        faulthandler.disable()
        handle.close()
        if path.stat().st_size == 0:
            path.unlink()
    except OSError:
        pass


# Parts of the package that opening a world does not use (the build leaves
# out files nothing loads; these show that nothing needed went with them).

def _works(part) -> bool:
    try:
        part()
        return True
    except Exception:
        return False


def _part_sha1() -> None:
    """Recovery copies and thumbnails are named by a hash (no OpenSSL in the package)."""
    from daiku.storage.recovery import folder_for
    from daiku.thumbnail_cache import _key
    if len(folder_for(sys.executable).name) != 16 or len(_key(Path(sys.executable))) != 24:
        raise ValueError("hash")


def _part_dialogs() -> None:
    """The file dialogs are Tk's."""
    import tkinter
    from tkinter import filedialog, messagebox  # noqa: F401
    root = tkinter.Tk()
    root.withdraw()
    root.destroy()


def _part_random() -> None:
    import numpy as np
    np.random.default_rng(1).random(4)


def _part_png() -> None:
    """Textures and icons are PNG files (SDL_image and libpng)."""
    import io
    import pygame
    surface = pygame.Surface((4, 4), pygame.SRCALPHA)
    data = io.BytesIO()
    pygame.image.save(surface, data, "check.png")
    data.seek(0)
    if pygame.image.load(data, "check.png").get_size() != (4, 4):
        raise ValueError("png")


def _smoke_test(world: str, image: str) -> None:
    """Build check: open a (copied!) world, render until the mesh workers have
    built chunks, save a screenshot and print a summary, then quit."""
    import time
    # First, as in a normal start: it sets PyOpenGL's options, and it loads
    # tkinter before pygame (a DLL both need must be found either way round).
    from daiku.pygame_app import PygameEditor
    import numpy as np
    import pygame
    from OpenGL.GL import GL_RGB, GL_UNSIGNED_BYTE, glFinish, glReadPixels
    app = PygameEditor()
    # As PygameEditor.run starts: the mesh workers come up while the menu is shown.
    app._start_mesh_pool()
    app._open_entity_jar()
    start = time.perf_counter()
    while time.perf_counter() - start < 20 and app.mesh_pool.workers < app.mesh_pool.max_workers:
        pygame.event.pump()
        app._draw()
    workers = f"{app.mesh_pool.workers} in {time.perf_counter() - start:.1f} s"
    app._load_world(Path(world))
    start = time.perf_counter()
    while time.perf_counter() - start < 20 and len(app.mesh_cache) < 40:
        pygame.event.pump()
        app._draw()
    glFinish()
    w, h = app.size
    pixels = np.frombuffer(glReadPixels(0, 0, w, h, GL_RGB, GL_UNSIGNED_BYTE), np.uint8).reshape(h, w, 3)[::-1]
    pygame.image.save(pygame.surfarray.make_surface(pixels.swapaxes(0, 1).copy()), image)
    summary = f"meshes={len(app.mesh_cache)} seconds={time.perf_counter() - start:.1f} workers={workers}"
    summary += " parts=" + ",".join(f"{name}:{'ok' if _works(part) else 'FAILED'}" for name, part in (
        ("sha1", _part_sha1), ("dialogs", _part_dialogs), ("random", _part_random), ("png", _part_png)))
    Path(image).with_suffix(".txt").write_text(summary, encoding="utf-8")
    app.running = False
    app._shutdown()


def run() -> None:
    multiprocessing.freeze_support()
    # Before numpy loads: its bundled OpenBLAS otherwise commits a buffer per
    # CPU thread; the editor only does tiny matrix math.
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    crash_log = _open_crash_log()
    try:
        world = os.environ.get("DAIKU_SMOKE_WORLD") or os.environ.get("MCEDIT_SMOKE_WORLD")
        if world:
            _smoke_test(world, os.environ.get("DAIKU_SMOKE_IMAGE") or os.environ["MCEDIT_SMOKE_IMAGE"])
            return
        from daiku.pygame_app import main
        main()
    except SystemExit:
        raise
    except BaseException:
        _report(traceback.format_exc())
        sys.exit(1)
    finally:
        _close_crash_log(*crash_log)


if __name__ == "__main__":
    run()
