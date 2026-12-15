"""The added neighbour rules, pairs, leaves and old-format saves, without the app."""
from types import SimpleNamespace

import numpy as np


def main():
    from daiku.world.chunk import BlockState as B, as_placed
    from daiku.editing.shapes import update_shapes, complete_pairs
    from daiku.editing.brush import block_matches
    from daiku.formats.legacy_ids import flattening_table, ReverseTable, legacy_to_state
    fails = []

    def check(label, ok):
        print(("PASS " if ok else "FAIL ") + label, flush=True)
        if not ok:
            fails.append(label)

    def s(name, **p):
        return B("minecraft:" + name, tuple(sorted(p.items())))

    def box(size, cells):
        w, h, l = size
        palette = [s("air")]
        blocks = np.zeros((h, l, w), dtype=np.uint32)
        for (x, y, z), state in cells.items():
            if state not in palette:
                palette.append(state)
            blocks[y, z, x] = palette.index(state)
        return SimpleNamespace(palette=palette, blocks=blocks)

    def get(sch, x, y, z):
        return sch.palette[int(sch.blocks[y, z, x])]

    def props(sch, x, y, z):
        return dict(get(sch, x, y, z).properties)

    # Copper bars join each other and iron bars.
    sch = box((4, 1, 1), {(0, 0, 0): s("copper_bars"), (1, 0, 0): s("waxed_oxidized_copper_bars"),
                          (2, 0, 0): s("iron_bars")})
    update_shapes(sch)
    check("copper bars join", props(sch, 1, 0, 0).get("east") == "true" and props(sch, 1, 0, 0).get("west") == "true"
          and props(sch, 0, 0, 0).get("east") == "true")

    # Snowy grass, note block instrument, head on top.
    sch = box((3, 3, 1), {(0, 0, 0): s("grass_block"), (0, 1, 0): s("snow", layers="1"),
                          (1, 0, 0): s("oak_planks"), (1, 1, 0): s("note_block"),
                          (2, 0, 0): s("stone"), (2, 1, 0): s("note_block"), (2, 2, 0): s("creeper_head")})
    update_shapes(sch)
    check("snowy grass", props(sch, 0, 0, 0).get("snowy") == "true")
    check("note on planks = bass", props(sch, 1, 1, 0).get("instrument") == "bass")
    check("note under creeper head", props(sch, 2, 1, 0).get("instrument") == "creeper")

    # Tripwire between hooks; chorus; mushroom faces; hanging moss; kelp; dripstone; scaffolding.
    sch = box((4, 1, 1), {(0, 0, 0): s("tripwire_hook", facing="east"), (1, 0, 0): s("tripwire"),
                          (2, 0, 0): s("tripwire"), (3, 0, 0): s("tripwire_hook", facing="west")})
    update_shapes(sch)
    check("tripwire joins hooks", props(sch, 1, 0, 0).get("west") == "true" and props(sch, 2, 0, 0).get("east") == "true")
    sch = box((2, 3, 1), {(0, 0, 0): s("end_stone"), (0, 1, 0): s("chorus_plant"), (0, 2, 0): s("chorus_flower"),
                          (1, 0, 0): s("red_mushroom_block"), (1, 1, 0): s("red_mushroom_block")})
    update_shapes(sch)
    check("chorus joins", props(sch, 0, 1, 0).get("down") == "true" and props(sch, 0, 1, 0).get("up") == "true")
    check("mushroom hides shared face", props(sch, 1, 0, 0).get("up") == "false" and
          props(sch, 1, 0, 0).get("north") == "true")
    sch = box((3, 4, 1), {(0, 3, 0): s("pale_hanging_moss"), (0, 2, 0): s("pale_hanging_moss"),
                          (1, 0, 0): s("kelp", age="3"), (1, 1, 0): s("kelp", age="3"), (1, 2, 0): s("kelp", age="3")})
    update_shapes(sch)
    check("hanging moss tip", props(sch, 0, 3, 0).get("tip") == "false" and props(sch, 0, 2, 0).get("tip") == "true")
    check("kelp body below head", get(sch, 1, 0, 0).name == "minecraft:kelp_plant"
          and get(sch, 1, 2, 0).name == "minecraft:kelp")
    sch = box((1, 6, 1), {(0, 5, 0): s("stone"), (0, 4, 0): s("pointed_dripstone", vertical_direction="down"),
                          (0, 3, 0): s("pointed_dripstone", vertical_direction="down"),
                          (0, 2, 0): s("pointed_dripstone", vertical_direction="down"),
                          (0, 1, 0): s("pointed_dripstone", vertical_direction="down")})
    update_shapes(sch)
    got = [props(sch, 0, y, 0).get("thickness") for y in (4, 3, 2, 1)]
    check(f"dripstone base..tip {got}", got == ["base", "middle", "frustum", "tip"])
    sch = box((4, 2, 1), {(0, 0, 0): s("stone"), (0, 1, 0): s("scaffolding"), (1, 1, 0): s("scaffolding"),
                          (2, 1, 0): s("scaffolding")})
    update_shapes(sch)
    got = [(props(sch, x, 1, 0).get("distance"), props(sch, x, 1, 0).get("bottom")) for x in range(3)]
    check(f"scaffolding {got}", got == [("0", "false"), ("1", "true"), ("2", "true")])

    # Leaves: distance from logs, edges kept.
    cells = {(2, 2, 2): s("oak_log", axis="y")}
    for x in range(5):
        cells[(x, 3, 2)] = s("oak_leaves", distance="7", persistent="false", waterlogged="false")
    sch = box((5, 5, 5), cells)
    update_shapes(sch)
    got = [props(sch, x, 3, 2).get("distance") for x in range(1, 4)]
    check(f"leaves distance {got}", got == ["2", "1", "2"])

    # Pairs: doors in a 1x3 column, bed foot, tall plant.
    sch = box((3, 4, 3), {(0, 0, 0): s("oak_door"), (0, 1, 0): s("oak_door"), (0, 2, 0): s("oak_door"),
                          (2, 0, 2): s("red_bed", facing="north"), (1, 0, 0): s("sunflower")})
    complete_pairs(sch)
    halves = [props(sch, 0, y, 0).get("half") for y in range(4)]
    check(f"door column {halves}", halves == [None, "upper", None, "upper"])
    check("bed head ahead", props(sch, 2, 0, 1).get("part") == "head")
    check("sunflower top", get(sch, 1, 1, 0).name == "minecraft:sunflower" and props(sch, 1, 1, 0)["half"] == "upper")

    # Leaves written bare are persistent; find with some properties.
    check("bare leaves persistent", dict(as_placed(s("oak_leaves")).properties).get("persistent") == "true")
    check("explicit wild leaves kept", dict(as_placed(s("oak_leaves", persistent="false")).properties)["persistent"]
          == "false")
    check("find subset", block_matches(s("snow", layers="4"), s("snow", layers="4"), False)
          and block_matches(s("oak_stairs", facing="east", half="top", shape="straight", waterlogged="false"),
                            s("oak_stairs", facing="east"), False)
          and not block_matches(s("oak_stairs", facing="west", half="top"), s("oak_stairs", facing="east"), False))

    # Old format.
    table = flattening_table()
    reverse = ReverseTable(table)
    check("old leaves table modern", dict(legacy_to_state(table, 18, 4).properties).get("persistent") == "true")
    check("bare leaves -> no decay", reverse.lookup(s("oak_leaves")) == (18, 4))
    check("wild leaves -> decay", reverse.lookup(s("oak_leaves", distance="3", persistent="false",
                                                     waterlogged="false")) == (18, 0))
    check("pumpkin saved", reverse.lookup(s("pumpkin")) == (86, 2))
    check("sunflower top saved", reverse.lookup(s("sunflower", half="upper")) == (175, 8))
    check("snow layers saved", reverse.lookup(s("snow", layers="4")) == (78, 3))
    print("FAILS", fails, flush=True)


if __name__ == "__main__":
    main()
