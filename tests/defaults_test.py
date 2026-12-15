"""A block state without properties renders as the game's default state. Args: world, out."""
import sys
from pathlib import Path


def main():
    import pygame
    from daiku.pygame_app import PygameEditor  # first: PyOpenGL options
    from OpenGL.GL import glFinish
    import numpy as np
    from daiku.render.block_models import state_quads, default_props
    world, out = Path(sys.argv[1]), Path(sys.argv[2]); out.mkdir(parents=True, exist_ok=True)
    fails = []

    def check(name, ok):
        print(("PASS " if ok else "FAIL ") + name, flush=True)
        if not ok:
            fails.append(name)

    app = PygameEditor(); pygame.display.flip = glFinish
    app._ask_save_changes = lambda: False
    app._load_world(world); app.screen = "editor"
    tex = app.minecraft_textures
    models = tex.block_models

    def quads(name, props=()):
        q = state_quads(models, name, tuple(sorted(props)), tex.regions, tex.white_uv)
        return np.round(q.positions, 4) if q is not None else None

    for name in ("warped_stairs", "oak_slab", "oak_door", "hopper", "oak_trapdoor", "lever", "rail",
                 "cobblestone_wall", "oak_fence", "redstone_wire", "end_rod", "oak_leaves", "chest", "bell"):
        full = "minecraft:" + name
        if full in models:
            print(name, default_props(full, models[full]), flush=True)
    check("fence unconnected", set(default_props("minecraft:oak_fence", models["minecraft:oak_fence"]).values())
          == {"false"})
    wall = default_props("minecraft:cobblestone_wall", models["minecraft:cobblestone_wall"])
    check(f"wall post only ({wall})", wall.get("up") == "true" and wall.get("north") == "none")
    bare = quads("minecraft:warped_stairs")
    straight = quads("minecraft:warped_stairs", (("facing", "north"), ("half", "bottom"), ("shape", "straight")))
    inner = quads("minecraft:warped_stairs", (("facing", "east"), ("half", "bottom"), ("shape", "inner_left")))
    check("bare stairs = straight north", bare is not None and np.array_equal(bare, straight))
    check("not the inner corner", not np.array_equal(bare, inner))
    check("door bare = lower half", np.array_equal(
        quads("minecraft:oak_door"),
        quads("minecraft:oak_door", (("facing", "north"), ("half", "lower"), ("hinge", "left"),
                                      ("open", "false"), ("powered", "false")))))
    print("FAILS", fails, flush=True)
    app._shutdown(); pygame.quit()


if __name__ == "__main__":
    main()
