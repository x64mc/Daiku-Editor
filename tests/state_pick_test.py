"""Block picker state rows, old-ID prefill, door/bed halves, leaves, timing. Args: world, out."""
import os
import shutil
import sys
import time
from pathlib import Path


def main():
    import pygame
    from daiku.pygame_app import PygameEditor  # first: PyOpenGL options
    from OpenGL.GL import glFinish
    from daiku.world.chunk import BlockState
    from daiku import block_search
    world, out = Path(sys.argv[1]), Path(sys.argv[2]); out.mkdir(parents=True, exist_ok=True)
    fails = []

    def check(name, ok):
        print(("PASS " if ok else "FAIL ") + name, flush=True)
        if not ok:
            fails.append(name)

    def key(k):
        return pygame.event.Event(pygame.KEYDOWN, key=k, mod=0, unicode="", scancode=0)

    app = PygameEditor(); pygame.display.flip = glFinish
    app._ask_save_changes = lambda: False
    app._load_world(world); app.screen = "editor"

    def get(x, y, z):
        return app._edit_chunk(x >> 4, z >> 4).get_block(x & 15, y, z & 15)

    def props(x, y, z):
        return dict(get(x, y, z).properties)

    # --- picker: snow, layers set to 4 by clicking ›
    app.fill_replacing = False
    app._open_block_picker("fill")
    app.block_picker_selected = "minecraft:snow"
    layout = app._block_picker_layout()
    rows = app._picker_state_rows(layout)
    print("state rows:", [(prop, values) for _r, prop, values in rows], flush=True)
    layer_row = next(((r, p) for r, p, _v in rows if p == "layers"), None)
    check("snow has a layers row", layer_row is not None)
    if layer_row:
        (rx, ry, rw, rh), _p = layer_row
        for _ in range(4):
            app.last_click_pos = (rx + rw - 6, ry + rh / 2)
            app._click_block_picker((rx + rw - 6, ry + rh / 2))
        check(f"layers 4 ({app._picker_props()})", app._picker_props().get("layers") == "4")
        app._click_block_picker((rx + rw * 0.6, ry + rh / 2))  # ‹ back to 3
        check("‹ goes back", app._picker_props().get("layers") == "3")
        app._click_block_picker((rx + rw - 6, ry + rh / 2))
    for _ in range(3):
        pygame.event.pump(); app._draw()
    from daiku.recent import settings_directory
    settings = settings_directory() / "screenshots"
    before = set(settings.glob("*.png")) if settings.exists() else set()
    app._event(key(pygame.K_F2)); app._draw()
    new = sorted(set(settings.glob("*.png")) - before) if settings.exists() else []
    if new:
        shutil.copy(new[-1], out / "picker_state.png")
    app._close_block_picker(commit=True)
    check(f"fill block = snow[layers=4] ({app.fill_block})",
          app.fill_block == BlockState("minecraft:snow", (("layers", "4"),)))
    x, y, z = 8, 100, 8
    app.selection_world = ((x, y, z), (x, y, z))
    app._box_edit(lambda s: app.fill_block, "Fill", inside=None)
    check("world snow 4 layers", props(x, y, z).get("layers") == "4")

    # --- old ID search 78:3 prefills layers=4
    app._open_block_picker("fill")
    t0 = time.time()
    while block_search.legacy_state() == "loading" and time.time() - t0 < 30:
        time.sleep(0.1)
    app.block_picker_query = "78:3"
    app._refresh_block_picker_results()
    app.block_picker_selected = "minecraft:snow" if "minecraft:snow" in app.block_picker_results else None
    print("legacy rows:", app.block_picker_legacy, flush=True)
    check(f"78:3 -> layers 4 ({app._picker_props()})", app._picker_props().get("layers") == "4")
    app._close_block_picker(commit=False)

    # --- a door filled in one block gets its upper half; undo takes both
    app.selection_world = ((x + 2, y, z), (x + 2, y, z))
    app._box_edit(lambda s: BlockState("minecraft:oak_door"), "Fill", inside=None)
    check(f"door upper added ({get(x + 2, y + 1, z)})", get(x + 2, y + 1, z).name == "minecraft:oak_door"
          and props(x + 2, y + 1, z).get("half") == "upper")
    app._history_step(app.undo_stack, app.redo_stack, True)
    check("undo: both halves gone", get(x + 2, y, z).name == "minecraft:air" and
          get(x + 2, y + 1, z).name == "minecraft:air")
    # a 2-high box of doors = one door
    app.selection_world = ((x + 4, y, z), (x + 4, y + 1, z))
    app._box_edit(lambda s: BlockState("minecraft:oak_door"), "Fill", inside=None)
    check("2-high door box = one door", props(x + 4, y + 1, z).get("half") == "upper"
          and get(x + 4, y + 2, z).name == "minecraft:air")
    # bed foot gets its head (facing north: the head is at z - 1)
    app.selection_world = ((x + 6, y, z), (x + 6, y, z))
    app._box_edit(lambda s: BlockState("minecraft:red_bed", (("facing", "north"),)), "Fill", inside=None)
    check(f"bed head ({get(x + 6, y, z - 1)})", props(x + 6, y, z - 1).get("part") == "head")

    # --- leaves: persistent, and the distance worked out next to a log
    app.selection_world = ((x + 8, y, z), (x + 8, y, z))
    app._box_edit(lambda s: BlockState("minecraft:oak_log"), "Fill", inside=None)
    app.selection_world = ((x + 9, y, z), (x + 11, y, z))
    app._box_edit(lambda s: BlockState("minecraft:oak_leaves"), "Fill", inside=None)
    p = props(x + 9, y, z)
    check(f"leaves persistent ({p})", p.get("persistent") == "true")
    got = [props(x + i, y, z).get("distance") for i in (9, 10, 11)]
    check(f"leaves distance {got}", got == ["1", "2", "3"])

    # --- copper bars joined, grass under snow snowy
    app.selection_world = ((x + 13, y, z), (x + 15, y, z))
    app._box_edit(lambda s: BlockState("minecraft:copper_bars"), "Fill", inside=None)
    check("copper bars joined", props(x + 14, y, z).get("east") == "true")
    app.selection_world = ((x, y + 5, z), (x, y + 5, z))
    app._box_edit(lambda s: BlockState("minecraft:grass_block"), "Fill", inside=None)
    app.selection_world = ((x, y + 6, z), (x, y + 6, z))
    app._box_edit(lambda s: BlockState("minecraft:snow"), "Fill", inside=None)
    check("grass snowy", props(x, y + 5, z).get("snowy") == "true")

    # --- replace with a find of some properties
    app.selection_world = ((x, y, z), (x, y, z))
    app.fill_block = BlockState("minecraft:snow", (("layers", "4"),))
    app.replace_block = BlockState("minecraft:stone")
    mapper = app._replace_mapper()
    check("find snow[layers=4] matches", mapper(get(x, y, z)) == BlockState("minecraft:stone"))

    for label, state in (("stone", BlockState("minecraft:stone")), ("grass", BlockState("minecraft:grass_block")),
                         ("leaves", BlockState("minecraft:oak_leaves"))):
        app.selection_world = ((-100, 120, -100), (59, 123, 59))
        t = time.perf_counter()
        app._box_edit(lambda s, state=state: state, "Fill", inside=None)
        print(f"160x4x160 {label} fill + shapes: {time.perf_counter() - t:.2f}s", flush=True)
    print("FAILS", fails, flush=True)
    app._shutdown(); pygame.quit()


if __name__ == "__main__":
    main()
