"""One-click clean-ups for the selection (a small set of MCEdit-style
filters). Each is a block mapper for the editor's section-by-section box
edit: mapper(state) -> new state, or None to leave the block as it is.
All of them are undoable like any other edit.
"""
from __future__ import annotations

from daiku.world.chunk import BlockState

AIR = BlockState("minecraft:air")
_WATER_PLANTS = frozenset({"minecraft:water", "minecraft:bubble_column", "minecraft:kelp", "minecraft:kelp_plant",
                           "minecraft:seagrass", "minecraft:tall_seagrass"})
_SMALL_PLANTS = frozenset({"minecraft:short_grass", "minecraft:tall_grass", "minecraft:fern", "minecraft:large_fern",
                           "minecraft:vine", "minecraft:lily_pad", "minecraft:sugar_cane", "minecraft:sweet_berry_bush",
                           "minecraft:glow_lichen", "minecraft:pink_petals", "minecraft:leaf_litter",
                           "minecraft:wildflowers", "minecraft:cave_vines", "minecraft:cave_vines_plant",
                           "minecraft:hanging_roots", "minecraft:spore_blossom", "minecraft:big_dripleaf",
                           "minecraft:big_dripleaf_stem", "minecraft:small_dripleaf", "minecraft:pitcher_plant"})


def _with(state, **updates):
    props = dict(state.properties)
    props.update(updates)
    return BlockState(state.name, tuple(sorted(props.items())))


def drain_water(_shapes):
    def mapper(state):
        if state.name in _WATER_PLANTS:
            return AIR
        if dict(state.properties).get("waterlogged") == "true":
            return _with(state, waterlogged="false")
        return None
    return mapper


def drain_lava(_shapes):
    return lambda state: AIR if state.name == "minecraft:lava" else None


def remove_plants(shapes):
    def mapper(state):
        if state.name in _SMALL_PLANTS or (shapes and shapes.get(state.name) == "cross"
                                            and not state.name.endswith(("_rail", "rail", "cobweb", "fire"))):
            return AIR
        return None
    return mapper


def remove_leaves(_shapes):
    return lambda state: AIR if state.name.endswith("_leaves") else None


def remove_snow(_shapes):
    def mapper(state):
        if state.name in ("minecraft:snow", "minecraft:powder_snow"):
            return AIR
        if dict(state.properties).get("snowy") == "true":
            return _with(state, snowy="false")
        return None
    return mapper


def extinguish_fire(_shapes):
    def mapper(state):
        if state.name in ("minecraft:fire", "minecraft:soul_fire"):
            return AIR
        if state.name.endswith("campfire") and dict(state.properties).get("lit") == "true":
            return _with(state, lit="false")
        return None
    return mapper


# (label, one-line description, mapper factory taking the textures' block shapes)
FILTERS = (
    ("Drain Water", "Water, kelp and seagrass become air; waterlogged blocks dry", drain_water),
    ("Drain Lava", "Lava becomes air", drain_lava),
    ("Remove Plants", "Grass, flowers, saplings, crops, vines...", remove_plants),
    ("Remove Leaves", "All kinds of leaves", remove_leaves),
    ("Remove Snow", "Snow layers and powder snow; snowy grass turns green", remove_snow),
    ("Extinguish Fire", "Fire goes out; campfires are unlit", extinguish_fire),
)
