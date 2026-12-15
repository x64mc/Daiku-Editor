"""1.7.10 world: halves added, leaves/pumpkin/door/lever saved right, read back after save. Args: world, out."""
import sys
from pathlib import Path


def main():
    import pygame
    from daiku.pygame_app import PygameEditor  # first: PyOpenGL options
    from OpenGL.GL import glFinish
    from daiku.world.chunk import BlockState
    world, out = Path(sys.argv[1]), Path(sys.argv[2]); out.mkdir(parents=True, exist_ok=True)
    fails = []

    def check(name, ok):
        print(("PASS " if ok else "FAIL ") + name, flush=True)
        if not ok:
            fails.append(name)

    app = PygameEditor(); pygame.display.flip = glFinish
    app._ask_save_changes = lambda: False
    app._load_world(world); app.screen = "editor"
    print("codec:", type(app.world.codec).__name__, flush=True)
    spawn = app.world.players.spawn()
    sx, sz = int(spawn.pos[0]), int(spawn.pos[2])
    print("spawn:", spawn, flush=True)
    x, y, z = sx, 200, sz

    def get(x, y, z):
        return app._edit_chunk(x >> 4, z >> 4).get_block(x & 15, y, z & 15)

    def props(x, y, z):
        return dict(get(x, y, z).properties)

    def fill(box, state):
        app.selection_world = box
        app._box_edit(lambda s: state, "Fill", inside=None)

    def s(name, **p):
        return BlockState("minecraft:" + name, tuple(sorted(p.items())))

    check("chunk loaded", app._edit_chunk(x >> 4, z >> 4) is not None)
    fill(((x, y, z), (x, y, z)), s("oak_door", facing="north", hinge="right"))
    check(f"door upper added ({get(x, y + 1, z)})", props(x, y + 1, z).get("half") == "upper")
    fill(((x + 2, y, z), (x + 2, y, z)), s("red_bed", facing="north"))
    check("bed head added", props(x + 2, y, z - 1).get("part") == "head")
    fill(((x + 4, y, z), (x + 4, y, z)), s("sunflower"))
    check("sunflower top added", get(x + 4, y + 1, z).name == "minecraft:sunflower")
    fill(((x + 6, y, z), (x + 6, y, z)), s("oak_leaves"))
    fill(((x + 7, y, z), (x + 7, y, z)), s("pumpkin"))
    fill(((x + 8, y, z), (x + 8, y, z)), s("lever", face="floor", facing="south"))
    fill(((x + 9, y, z), (x + 9, y, z)), s("snow", layers="4"))
    app._save_world()
    print("status:", app.status, flush=True)
    (out / "coords.txt").write_text(f"{x} {y} {z}")
    if "--read" not in sys.argv:
        print("FAILS", fails, flush=True)
        app._shutdown(); pygame.quit()
        return
    check(f"door lower after reload ({get(x, y, z)})", get(x, y, z).name == "minecraft:oak_door"
          and props(x, y, z).get("half", "lower") == "lower" and props(x, y, z).get("facing") == "north")
    up = props(x, y + 1, z)
    check(f"door upper after reload ({up})", get(x, y + 1, z).name == "minecraft:oak_door"
          and up.get("half") == "upper" and up.get("hinge") == "right")
    check(f"bed after reload ({get(x + 2, y, z)}, {get(x + 2, y, z - 1)})",
          props(x + 2, y, z).get("part") == "foot" and props(x + 2, y, z - 1).get("part") == "head")
    check(f"sunflower top after reload ({get(x + 4, y + 1, z)})", props(x + 4, y + 1, z).get("half") == "upper")
    check(f"leaves no decay ({get(x + 6, y, z)})", props(x + 6, y, z).get("persistent") == "true")
    check(f"pumpkin kept ({get(x + 7, y, z)})", get(x + 7, y, z).name in ("minecraft:carved_pumpkin",
                                                                        "minecraft:pumpkin"))
    check(f"floor lever ({get(x + 8, y, z)})", props(x + 8, y, z).get("face") == "floor")
    check(f"snow 4 layers ({get(x + 9, y, z)})", props(x + 9, y, z).get("layers") == "4")
    print("FAILS", fails, flush=True)
    app._shutdown(); pygame.quit()


if __name__ == "__main__":
    main()
