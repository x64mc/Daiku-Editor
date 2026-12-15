"""1.13-1.17 worlds: placed heads/chests/signs get block entities. Args: world, out [--read]."""
import sys
from pathlib import Path


def main():
    import pygame
    from daiku.pygame_app import PygameEditor  # first: PyOpenGL options
    from OpenGL.GL import glFinish
    from daiku.world.chunk import BlockState
    from daiku.world.players import SINGLE_PLAYER
    world, out = Path(sys.argv[1]), Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    fails = []

    def check(name, ok):
        print(("PASS " if ok else "FAIL ") + name, flush=True)
        if not ok:
            fails.append(name)

    app = PygameEditor(); pygame.display.flip = glFinish
    app._ask_save_changes = lambda: False
    app._load_world(world); app.screen = "editor"
    print("codec:", type(app.world.codec).__name__, "data version", app.world.data_version, flush=True)
    blocks = [("zombie_head", {"rotation": "8"}), ("chest", {"facing": "south"}),
              ("oak_sign", {"rotation": "0"}), ("red_bed", {"facing": "north"})]
    expect = {"zombie_head": "minecraft:skull", "chest": "minecraft:chest", "oak_sign": "minecraft:sign",
              "red_bed": "minecraft:bed"}
    if "--read" not in sys.argv:
        place = app.world.players.place(SINGLE_PLAYER) or app.world.players.spawn()
        x, y, z = (int(v // 1) for v in place.pos)
        x += 3
        for i, (name, props) in enumerate(blocks):
            state = BlockState("minecraft:" + name, tuple(sorted(props.items())))
            app.selection_world = ((x + 2 * i, y, z), (x + 2 * i, y, z))
            app._box_edit(lambda _b, s=state: s, "Fill", inside=None)
        app._save_world()
        print("status:", app.status, flush=True)
        (out / "coords.txt").write_text(f"{x} {y} {z}")
    else:
        x, y, z = (int(v) for v in (out / "coords.txt").read_text().split())
        for i, (name, _props) in enumerate(blocks):
            bx = x + 2 * i
            chunk = app._edit_chunk(bx >> 4, z >> 4)
            state = chunk.get_block(bx & 15, y, z & 15)
            level = chunk.raw_root["Level"]
            ids = [str(e.get("id")) for e in level.get("TileEntities") or ()
                   if (int(e["x"]), int(e["y"]), int(e["z"])) == (bx, y, z)]
            print(name, state, ids, flush=True)
            check(f"{name} has {expect[name]} in TileEntities", ids == [expect[name]])
    print("FAILS", fails, flush=True)
    app._shutdown(); pygame.quit()


if __name__ == "__main__":
    main()
