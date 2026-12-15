"""Blocks placed with no state ("not set" in the picker) are written with the
game's whole default state; leaves stay placed by hand. Args: world, out."""
import sys
from pathlib import Path


def main():
    import pygame
    from daiku.pygame_app import PygameEditor  # first: PyOpenGL options
    from OpenGL.GL import glFinish
    from daiku.world.chunk import BlockState
    from daiku.world.players import SINGLE_PLAYER
    world, out = Path(sys.argv[1]), Path(sys.argv[2])
    fails = []

    def check(name, ok):
        print(("PASS " if ok else "FAIL ") + name, flush=True)
        if not ok:
            fails.append(name)

    app = PygameEditor(); pygame.display.flip = glFinish
    app._ask_save_changes = lambda: False
    app._load_world(world); app.screen = "editor"
    place = app.world.players.place(SINGLE_PLAYER) or app.world.players.spawn()
    x, y, z = (int(v // 1) for v in place.pos)
    x += 3
    bare = ["oak_slab", "oak_stairs", "snow", "oak_leaves", "lever", "stone"]
    for i, name in enumerate(bare):
        app.selection_world = ((x + 2 * i, y, z), (x + 2 * i, y, z))
        app._box_edit(lambda _b, s=BlockState("minecraft:" + name): s, "Fill", inside=None)
    # A state given in part keeps what was given and gets the rest.
    app.selection_world = ((x, y, z + 2), (x, y, z + 2))
    app._box_edit(lambda _b: BlockState("minecraft:oak_slab", (("type", "top"),)), "Fill", inside=None)
    app._save_world()
    print("status:", app.status, flush=True)

    app._load_world(world)  # read back from disk

    def props(bx, bz):
        chunk = app._edit_chunk(bx >> 4, bz >> 4)
        return dict(chunk.get_block(bx & 15, y, bz & 15).properties)
    got = {name: props(x + 2 * i, z) for i, name in enumerate(bare)}
    for name, p in got.items():
        print(name, p, flush=True)
    # (waterlogged is not in the model files the defaults come from; the game reads it as false.)
    check("slab: bottom", got["oak_slab"].get("type") == "bottom")
    check("stairs: facing, half, shape", got["oak_stairs"].get("facing") == "north"
          and got["oak_stairs"].get("half") == "bottom" and "shape" in got["oak_stairs"])
    check("snow: 1 layer", got["snow"].get("layers") == "1")
    check("leaves: still placed by hand", got["oak_leaves"].get("persistent") == "true")
    check("lever: wall, north (the game's default)", got["lever"].get("face") == "wall"
          and got["lever"].get("facing") == "north")
    check("stone: no state", got["stone"] == {})
    top = props(x, z + 2)
    check(f"slab given type=top keeps it {top}", top.get("type") == "top")
    print("FAILS", fails, flush=True)
    app._shutdown(); pygame.quit()


if __name__ == "__main__":
    main()
