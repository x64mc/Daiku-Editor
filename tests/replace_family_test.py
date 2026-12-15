"""Replace: whole families, a Find list, keeping the colour. Args: world, out."""
import sys
from pathlib import Path


def main():
    import pygame
    from daiku.pygame_app import PygameEditor, BLOCK_CATALOG_SET  # first: PyOpenGL options
    from OpenGL.GL import glFinish, glReadPixels, GL_RGB, GL_UNSIGNED_BYTE
    import numpy as np
    from daiku.editing import families
    from daiku.editing.patterns import parse_mask, parse_pattern, PatternError
    from daiku.editing.session import EditSession
    from daiku.world.chunk import BlockState as B
    world, out = Path(sys.argv[1]), Path(sys.argv[2]); out.mkdir(parents=True, exist_ok=True)
    fails = []

    def check(name, ok):
        print(("PASS " if ok else "FAIL ") + name, flush=True)
        if not ok:
            fails.append(name)

    # ---- families on their own ----
    for name, want in (("minecraft:red_wool", ("minecraft:*_wool", "red")),
                       ("minecraft:light_blue_stained_glass_pane", ("minecraft:*_stained_glass_pane", "light_blue")),
                       ("minecraft:stripped_dark_oak_log", ("minecraft:stripped_*_log", "dark_oak")),
                       ("minecraft:oak_planks", ("minecraft:*_planks", "oak")),
                       ("minecraft:light_gray_concrete", ("minecraft:*_concrete", "light_gray")),
                       ("minecraft:stone", (None, None)), ("minecraft:bamboo", (None, None)),
                       ("minecraft:terracotta", (None, None))):
        check(f"split {name} -> {families.split(name)}", families.split(name) == want)
    wool = families.members("minecraft:red_wool", BLOCK_CATALOG_SET)
    check(f"16 wools ({len(wool)})", len(wool) == 16)
    planks = families.members("minecraft:oak_planks", BLOCK_CATALOG_SET)
    check(f"planks family {len(planks)}", len(planks) >= 11 and "minecraft:dark_oak_planks" in planks)
    t = families.keep_variant(B("minecraft:red_terracotta"), "minecraft:blue_wool", BLOCK_CATALOG_SET)
    check(f"blue wool -> {t.name}", t.name == "minecraft:blue_terracotta")
    t = families.keep_variant(B("minecraft:red_terracotta"), "minecraft:oak_planks", BLOCK_CATALOG_SET)
    check(f"oak planks keeps the target ({t.name})", t.name == "minecraft:red_terracotta")
    t = families.keep_variant(B("minecraft:spruce_stairs", (("facing", "east"),)), "minecraft:birch_planks",
                              BLOCK_CATALOG_SET)
    check(f"birch planks -> {t}", t.name == "minecraft:birch_stairs" and t.properties == (("facing", "east"),))
    mask = parse_mask("*_wool,stone", BLOCK_CATALOG_SET)
    check("mask *_wool,stone", mask(B("minecraft:lime_wool")) and mask(B("minecraft:stone"))
          and not mask(B("minecraft:lime_carpet")))
    try:
        parse_mask("*_nothing", BLOCK_CATALOG_SET); bad = False
    except PatternError:
        bad = True
    check("mask with no match is an error", bad)
    try:
        parse_pattern("*_wool"); bad = False
    except PatternError:
        bad = True
    check("* is not a block to place", bad)

    # ---- in the editor ----
    app = PygameEditor(); pygame.display.flip = glFinish
    app._ask_save_changes = lambda: False
    app._load_world(world); app.screen = "editor"

    def shot(name):
        for _ in range(3):
            app._draw()
        w, h = app.size
        px = np.frombuffer(glReadPixels(0, 0, w, h, GL_RGB, GL_UNSIGNED_BYTE), np.uint8).reshape(h, w, 3)[::-1]
        pygame.image.save(pygame.surfarray.make_surface(px.swapaxes(0, 1).copy()), str(out / name))

    for _ in range(3):
        app._draw()
    c = tuple(int(v) for v in app.camera_pos)
    base = (c[0] + 5, c[1] - 30, c[2] + 5)
    colours = ("white", "red", "blue", "lime", "black")
    layout = {}
    session = EditSession(app.world, app.dimension, app._edit_chunks)
    for i, colour in enumerate(colours):
        layout[(base[0] + i, base[1], base[2])] = B(f"minecraft:{colour}_wool")
        layout[(base[0] + i, base[1], base[2] + 1)] = B(f"minecraft:{colour}_carpet")
        layout[(base[0] + i, base[1], base[2] + 2)] = B("minecraft:stone")
    for pos, state in layout.items():
        session.set(*pos, state)
    app._save_edited_chunks(session.take_touched())

    def get(pos):
        return EditSession(app.world, app.dimension, app._edit_chunks).get(*pos).name.partition(":")[2]

    def run(match, keep_variant, find, target, text=""):
        app._set_selection((base, (base[0] + len(colours) - 1, base[1], base[2] + 2)))
        app._set_tool("fill")
        app.fill_replacing = True
        app.fill_block, app.replace_block = B(find), B(target)
        app.fill_wildcard = False
        app.fill_match, app.find_list_text, app.fill_keep_variant = match, text, keep_variant
        app._confirm_fill()

    # 1. Family: every wool -> red terracotta.
    run("family", False, "minecraft:white_wool", "minecraft:red_terracotta")
    row = [get((base[0] + i, base[1], base[2])) for i in range(len(colours))]
    check(f"all wool -> red terracotta {row}", all(n == "red_terracotta" for n in row))
    check("carpets untouched", get((base[0], base[1], base[2] + 1)) == "white_carpet")
    app._history_step(app.undo_stack, app.redo_stack, undo=True)
    check("undo", get((base[0] + 2, base[1], base[2])) == "blue_wool")
    # 2. Keep colour: each wool -> its own terracotta.
    run("family", True, "minecraft:white_wool", "minecraft:red_terracotta")
    row = [get((base[0] + i, base[1], base[2])) for i in range(len(colours))]
    check(f"keep colour {row}", row == [f"{c}_terracotta" for c in colours])
    app._history_step(app.undo_stack, app.redo_stack, undo=True)
    # 3. A list: white wool and every carpet -> glass, the rest stays.
    run("list", False, "minecraft:stone", "minecraft:glass", "white_wool,*_carpet")
    check("list: white wool -> glass", get(base) == "glass")
    check("list: red wool stays", get((base[0] + 1, base[1], base[2])) == "red_wool")
    check("list: carpets -> glass", all(get((base[0] + i, base[1], base[2] + 1)) == "glass" for i in range(5)))
    check("list: stone stays", get((base[0], base[1], base[2] + 2)) == "stone")
    app._history_step(app.undo_stack, app.redo_stack, undo=True)
    # 4. A list with keep colour: carpets -> concrete of their colour.
    run("list", True, "minecraft:stone", "minecraft:white_concrete", "*_carpet")
    row = [get((base[0] + i, base[1], base[2] + 1)) for i in range(len(colours))]
    check(f"carpet -> concrete, same colour {row}", row == [f"{c}_concrete" for c in colours])
    app._history_step(app.undo_stack, app.redo_stack, undo=True)
    # 5. A bad list does nothing and says why.
    undo = len(app.undo_stack)
    run("list", False, "minecraft:stone", "minecraft:glass", "*_nothing")
    check(f"bad list: nothing done ({app.status})", len(app.undo_stack) == undo and "Find list" in app.status)
    # 6. Exact still works.
    run("exact", False, "minecraft:stone", "minecraft:gold_block")
    check("exact: stone -> gold", get((base[0], base[1], base[2] + 2)) == "gold_block" and get(base) == "white_wool")
    app._history_step(app.undo_stack, app.redo_stack, undo=True)
    # Panel shots.
    app._set_selection((base, (base[0] + 4, base[1], base[2] + 2)))
    app._set_tool("fill"); app.fill_replacing = True
    app.fill_block = B("minecraft:white_wool"); app.replace_block = B("minecraft:red_terracotta")
    app._set_fill_match("family"); app.fill_keep_variant = True
    shot("replace_family.png")
    px, py, pw, ph = app._tool_panel_rect()
    check(f"panel fits ({py + ph} <= {app.size[1] - 92})", py + ph <= app.size[1] - 92)
    app._set_fill_match("list"); app.find_list_text = "white_wool,*_carp"
    shot("replace_list_error.png")
    app.find_list_text = "white_wool,*_carpet"; app._unfocus_field()
    shot("replace_list.png")
    print("FAILS", fails, flush=True)
    app._shutdown(); pygame.quit()


if __name__ == "__main__":
    main()
