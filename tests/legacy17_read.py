"""Read back the 1.7.10 world written by legacy17_test (a fresh process: from disk). Args: world, out."""
import sys
from pathlib import Path


def main():
    import pygame
    from daiku.pygame_app import PygameEditor  # first: PyOpenGL options
    from OpenGL.GL import glFinish
    world, out = Path(sys.argv[1]), Path(sys.argv[2])
    x, y, z = (int(v) for v in (out / "coords.txt").read_text().split())
    fails = []

    def check(name, ok):
        print(("PASS " if ok else "FAIL ") + name, flush=True)
        if not ok:
            fails.append(name)

    app = PygameEditor(); pygame.display.flip = glFinish
    app._ask_save_changes = lambda: False
    app._load_world(world); app.screen = "editor"

    def get(x, y, z):
        return app._edit_chunk(x >> 4, z >> 4).get_block(x & 15, y, z & 15)

    def props(x, y, z):
        return dict(get(x, y, z).properties)

    for dx, dy, dz in ((0, 0, 0), (0, 1, 0), (2, 0, 0), (2, 0, -1), (4, 0, 0), (4, 1, 0), (6, 0, 0), (7, 0, 0),
                       (8, 0, 0), (9, 0, 0)):
        print((dx, dy, dz), get(x + dx, y + dy, z + dz), flush=True)
    check("door lower north", props(x, y, z).get("half") == "lower" and props(x, y, z).get("facing") == "north")
    check("door upper hinge right", props(x, y + 1, z).get("half") == "upper"
          and props(x, y + 1, z).get("hinge") == "right")
    check("bed foot + head", props(x + 2, y, z).get("part") == "foot" and props(x + 2, y, z - 1).get("part") == "head"
          and props(x + 2, y, z - 1).get("facing") == "north")
    check("tall flower lower + upper", props(x + 4, y, z).get("half") == "lower"
          and props(x + 4, y + 1, z).get("half") == "upper")
    check("leaves persistent", props(x + 6, y, z).get("persistent") == "true")
    check("pumpkin", get(x + 7, y, z).name == "minecraft:carved_pumpkin")
    check("floor lever", props(x + 8, y, z).get("face") == "floor")
    check("snow 4 layers", props(x + 9, y, z).get("layers") == "4")
    print("FAILS", fails, flush=True)
    app._shutdown(); pygame.quit()


if __name__ == "__main__":
    main()
