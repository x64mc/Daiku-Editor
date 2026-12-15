"""Stairs / fences placed in a 1.13+ world take their joined shapes at once. Args: world, out."""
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

    def get(x, y, z):
        chunk = app._edit_chunk(x >> 4, z >> 4)
        return chunk.get_block(x & 15, y, z & 15)

    def props(x, y, z):
        return dict(get(x, y, z).properties)

    def stairs(facing):
        return BlockState("minecraft:oak_stairs", tuple(sorted(
            {"facing": facing, "half": "bottom", "shape": "straight", "waterlogged": "false"}.items())))

    x, y, z = 8, 100, 8
    # Fill (box edit): a north stair, then an east stair behind it: the
    # north one turns into an inner corner (StairBlock.getStairsShape).
    app.selection_world = ((x, y, z - 1), (x, y, z - 1))
    app._box_edit(lambda s: stairs("north"), "Fill", inside=None)
    app.selection_world = ((x, y, z), (x, y, z))
    app._box_edit(lambda s: stairs("east"), "Fill", inside=None)
    shape = props(x, y, z - 1).get("shape")
    print("north stair:", shape, "| east stair:", props(x, y, z).get("shape"), flush=True)
    check(f"north stair joined ({shape})", shape == "inner_right")
    # Undo the second fill: the first stair goes back to straight in the same step.
    app._history_step(app.undo_stack, app.redo_stack, True)
    check("undo: east stair gone", get(x, y, z).name == "minecraft:air")
    check(f"undo: north stair straight again ({props(x, y, z - 1).get('shape')})",
          props(x, y, z - 1).get("shape") == "straight")
    app._history_step(app.redo_stack, app.undo_stack, False)
    check("redo: joined again", props(x, y, z - 1).get("shape") == shape)

    # Fence next to stone: joins; removing the stone unjoins it.
    fx = 20
    app.selection_world = ((fx, y, z), (fx + 2, y, z))
    app._box_edit(lambda s: BlockState("minecraft:oak_fence"), "Fill", inside=None)
    p = props(fx + 1, y, z)
    check(f"fence row joined ({p})", p.get("east") == "true" and p.get("west") == "true")
    app.selection_world = ((fx + 3, y, z), (fx + 3, y, z))
    app._box_edit(lambda s: BlockState("minecraft:stone"), "Fill", inside=None)
    check("fence joins stone", props(fx + 2, y, z).get("east") == "true")
    app._box_edit(lambda s: BlockState("minecraft:air"), "Delete", inside=None)
    check("stone gone: fence unjoined", props(fx + 2, y, z).get("east") == "false")
    # Chests placed side by side stay single (the game pairs them only by hand).
    app.selection_world = ((40, y, z), (41, y, z))
    app._box_edit(lambda s: BlockState("minecraft:chest", (("facing", "north"),)), "Fill", inside=None)
    check("chests stay single", props(40, y, z).get("type", "single") == "single")
    import time
    for label, state in (("stone", BlockState("minecraft:stone")), ("fence", BlockState("minecraft:oak_fence"))):
        app.selection_world = ((-100, 120, -100), (59, 123, 59))
        t = time.perf_counter()
        app._box_edit(lambda s, state=state: state, "Fill", inside=None)
        print(f"160x4x160 {label} fill + shapes: {time.perf_counter() - t:.2f}s, undo entries {len(app.undo_stack[-1]):,}",
              flush=True)
    check("big fence fill joined", props(0, 121, 0).get("north") == "true")
    print("FAILS", fails, flush=True)
    app._shutdown(); pygame.quit()


if __name__ == "__main__":
    main()
