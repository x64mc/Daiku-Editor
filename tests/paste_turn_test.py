"""Paste-tool turns: flip and two rolls turn slabs and stair halves over,
bare slabs included; leaves stay persistent. Args: world, out."""
import sys
from pathlib import Path

import numpy as np


def main():
    import pygame
    from daiku.pygame_app import PygameEditor  # first: PyOpenGL options
    from OpenGL.GL import glFinish
    from daiku.world.chunk import BlockState
    from daiku.editing.schematic import Schematic, turn_steps, _steps_matrix
    world = Path(sys.argv[1])
    fails = []

    def check(name, ok):
        print(("PASS " if ok else "FAIL ") + name, flush=True)
        if not ok:
            fails.append(name)

    # turn_steps gives the same turn as the steps one at a time, for many sequences.
    import itertools
    kinds = ("rotate", "roll", "roll_z", "flip", "mirror_x", "mirror_z")
    from daiku.editing.schematic import _ROLL_Z
    ok = True
    for n in range(1, 4):
        for seq in itertools.product(kinds, repeat=n):
            expanded = [s for k in seq for s in (_ROLL_Z if k == "roll_z" else (k,))]
            if not np.array_equal(_steps_matrix(turn_steps(seq)), _steps_matrix(expanded)):
                ok = False
                print("mismatch", seq, turn_steps(seq))
    check("turn_steps matches every sequence of 1-3 turns", ok)
    check("two rolls are a flip", "flip" in turn_steps(["roll", "roll"]) and "roll" not in turn_steps(["roll", "roll"]))

    app = PygameEditor(); pygame.display.flip = glFinish
    app._ask_save_changes = lambda: False
    app._load_world(world); app.screen = "editor"

    def s(name, **p):
        return BlockState("minecraft:" + name, tuple(sorted(p.items())))
    palette = [s("air"), s("oak_slab"), s("oak_slab", type="top", waterlogged="false"),
               s("oak_stairs", facing="east", half="bottom", shape="straight", waterlogged="false"),
               s("oak_leaves")]
    blocks = np.array([[[1, 2, 3, 4]]], dtype=np.uint32)  # [y][z][x]: one row of 4
    copy = Schematic(blocks, palette)
    app.copy_stack.insert(0, copy)

    def states():
        sch = app.paste_schematic
        out = {}
        for idx in np.unique(sch.blocks).tolist():
            st = sch.palette[idx]
            if st.name != "minecraft:air":
                out.setdefault(st.name.split(":")[1], []).append(dict(st.properties))
        return out

    def slab_types():
        return sorted(p.get("type") for p in states().get("oak_slab", []))

    def stair_halves():
        return sorted(p.get("half") for p in states().get("oak_stairs", []))

    def leaves_ok():
        return all("persistent" not in p or p["persistent"] == "true" for p in states().get("oak_leaves", []))

    for label, turns, slabs, stairs in (
            ("flip", ["flip"], ["bottom", "top"], ["top"]),
            ("roll x2", ["roll", "roll"], ["bottom", "top"], ["top"]),
            ("roll_z x2", ["roll_z", "roll_z"], ["bottom", "top"], ["top"]),
            ("roll x4", ["roll"] * 4, ["bottom", "top"], ["bottom"]),
            ("flip + rotate", ["flip", "rotate"], ["bottom", "top"], ["top"]),
            ("roll once", ["roll"], ["bottom", "top"], ["bottom"])):
        app._start_paste(copy)
        for kind in turns:
            app._transform_paste(kind)
        print(label, states(), flush=True)
        check(f"{label}: slabs {slab_types()}", slab_types() == slabs)
        check(f"{label}: stairs {stair_halves()}", stair_halves() == stairs)
        check(f"{label}: leaves not made decaying", leaves_ok())
        app._end_paste()
    # A replace in the copy is kept through later turns.
    app._start_paste(copy)
    app._transform_paste("flip")
    app.paste_replace = {"paste_find": s("oak_slab"), "paste_with": s("stone_slab")}
    app._replace_in_paste()
    app._transform_paste("rotate")
    names = set(states())
    check(f"replace kept after a turn {sorted(names)}", "stone_slab" in names and "oak_slab" not in names)
    app._end_paste()
    print("FAILS", fails, flush=True)
    app._shutdown(); pygame.quit()


if __name__ == "__main__":
    main()
