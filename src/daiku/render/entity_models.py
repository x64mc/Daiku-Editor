"""Entities drawn as in the game: box models with the game's own textures.

The game's mob shapes live in its code, not in its resource files, so the
common ones are written out here as data: parts (a pivot and a rotation)
made of boxes, each box with the texture corner it is unwrapped from, in
the game's model units (1/16 block, y pointing down, feet at y = 24, the
face towards -z). Boxes unwrap exactly as the game's ModelPart.Cube does.

The textures come from the game's jar (textures/entity/...), so they look
as in the game. Entities with no model here are drawn as a see-through box
of their real size with an icon and a name (see the editor).

Everything is turned into plain quads once per change of the entities in
view (one display list), so a few thousand mobs cost little to draw.
"""
from __future__ import annotations

import math

import numpy as np

# ---------------------------------------------------------------------------
# Model data. A box: (u, v, x, y, z, w, h, d[, inflate[, mirror]]).
# A part: (name, pivot, rotation in degrees (x, y, z), boxes).


def _humanoid(arms_forward=False, slim=False, layers=True, skinny=False):
    """Zombie / player (64x64) or, skinny, skeleton (64x32)."""
    arm_rot = (-90.0, 0.0, 0.0) if arms_forward else (0.0, 0.0, 0.0)
    if skinny:
        return [
            ("head", (0, 0, 0), (0, 0, 0), [(0, 0, -4, -8, -4, 8, 8, 8), (32, 0, -4, -8, -4, 8, 8, 8, 0.5)]),
            ("body", (0, 0, 0), (0, 0, 0), [(16, 16, -4, 0, -2, 8, 12, 4)]),
            ("right_arm", (-5, 2, 0), arm_rot, [(40, 16, -1, -2, -1, 2, 12, 2)]),
            ("left_arm", (5, 2, 0), arm_rot, [(40, 16, -1, -2, -1, 2, 12, 2, 0, True)]),
            ("right_leg", (-2, 12, 0), (0, 0, 0), [(0, 16, -1, 0, -1, 2, 12, 2)]),
            ("left_leg", (2, 12, 0), (0, 0, 0), [(0, 16, -1, 0, -1, 2, 12, 2, 0, True)]),
        ]
    w = 3 if slim else 4
    right_x = -2 if slim else -3
    pivot_y = 2.5 if slim else 2
    parts = [
        ("head", (0, 0, 0), (0, 0, 0), [(0, 0, -4, -8, -4, 8, 8, 8), (32, 0, -4, -8, -4, 8, 8, 8, 0.5)]),
        ("body", (0, 0, 0), (0, 0, 0), [(16, 16, -4, 0, -2, 8, 12, 4)]),
        ("right_arm", (-5, pivot_y, 0), arm_rot, [(40, 16, right_x, -2, -2, w, 12, 4)]),
        ("left_arm", (5, pivot_y, 0), arm_rot, [(32, 48, -1, -2, -2, w, 12, 4)]),
        ("right_leg", (-1.9, 12, 0), (0, 0, 0), [(0, 16, -2, 0, -2, 4, 12, 4)]),
        ("left_leg", (1.9, 12, 0), (0, 0, 0), [(16, 48, -2, 0, -2, 4, 12, 4)]),
    ]
    if layers:  # the outer layer (jacket, sleeves, trousers)
        parts[1][3].append((16, 32, -4, 0, -2, 8, 12, 4, 0.25))
        parts[2][3].append((40, 32, right_x, -2, -2, w, 12, 4, 0.25))
        parts[3][3].append((48, 48, -1, -2, -2, w, 12, 4, 0.25))
        parts[4][3].append((0, 32, -2, 0, -2, 4, 12, 4, 0.25))
        parts[5][3].append((0, 48, -2, 0, -2, 4, 12, 4, 0.25))
    return parts


def _quadruped_legs(uv, size, pivots):
    w, h, d = size
    return [(f"leg{i}", pivot, (0, 0, 0), [(uv[0], uv[1], -w / 2, 0, -d / 2, w, h, d)])
            for i, pivot in enumerate(pivots)]


PIG = [
    ("head", (0, 12, -6), (0, 0, 0), [(0, 0, -4, -4, -8, 8, 8, 8), (16, 16, -2, 0, -9, 4, 3, 1)]),
    ("body", (0, 11, 2), (90, 0, 0), [(28, 8, -5, -10, -7, 10, 16, 8)]),
] + _quadruped_legs((0, 16), (4, 6, 4), ((-3, 18, 7), (3, 18, 7), (-3, 18, -5), (3, 18, -5)))

COW = [
    ("head", (0, 4, -8), (0, 0, 0), [(0, 0, -4, -4, -6, 8, 8, 6), (1, 33, -3, 1, -7, 6, 3, 1),
                                     (22, 0, -5, -5, -4, 1, 3, 1), (22, 0, 4, -5, -4, 1, 3, 1)]),
    ("body", (0, 5, 2), (90, 0, 0), [(18, 4, -6, -10, -7, 12, 18, 10), (52, 0, -2, 2, -8, 4, 6, 1)]),
] + _quadruped_legs((0, 16), (4, 12, 4), ((-4, 12, 7), (4, 12, 7), (-4, 12, -6), (4, 12, -6)))

SHEEP = [
    ("head", (0, 6, -8), (0, 0, 0), [(0, 0, -3, -4, -6, 6, 6, 8)]),
    ("body", (0, 5, 2), (90, 0, 0), [(28, 8, -4, -10, -7, 8, 16, 6)]),
] + _quadruped_legs((0, 16), (4, 12, 4), ((-3, 12, 7), (3, 12, 7), (-3, 12, -5), (3, 12, -5)))

SHEEP_WOOL = [
    ("head", (0, 6, -8), (0, 0, 0), [(0, 0, -3, -4, -4, 6, 6, 6, 0.6)]),
    ("body", (0, 5, 2), (90, 0, 0), [(28, 8, -4, -10, -7, 8, 16, 6, 1.75)]),
] + [(f"leg{i}", p, (0, 0, 0), [(0, 16, -2, 0, -2, 4, 6, 4, 0.5)])
     for i, p in enumerate(((-3, 12, 7), (3, 12, 7), (-3, 12, -5), (3, 12, -5)))]

CHICKEN = [
    ("head", (0, 15, -4), (0, 0, 0), [(0, 0, -2, -6, -2, 4, 6, 3), (14, 0, -2, -4, -4, 4, 2, 2),
                                      (14, 4, -1, -2, -3, 2, 2, 2)]),
    ("body", (0, 16, 0), (90, 0, 0), [(0, 9, -3, -4, -3, 6, 8, 6)]),
    ("right_leg", (-2, 19, 1), (0, 0, 0), [(26, 0, -1, 0, -3, 3, 5, 3)]),
    ("left_leg", (1, 19, 1), (0, 0, 0), [(26, 0, -1, 0, -3, 3, 5, 3)]),
    ("right_wing", (-4, 13, 0), (0, 0, 0), [(24, 13, 0, 0, -3, 1, 4, 6)]),
    ("left_wing", (4, 13, 0), (0, 0, 0), [(24, 13, -1, 0, -3, 1, 4, 6)]),
]

WOLF = [
    ("head", (-1, 13.5, -7), (0, 0, 0), [(0, 0, -2, -3, -2, 6, 6, 4), (16, 14, -2, -5, 0, 2, 2, 1),
                                         (16, 14, 2, -5, 0, 2, 2, 1), (0, 10, -0.5, -0.001, -5, 3, 3, 4)]),
    ("body", (0, 14, 2), (90, 0, 0), [(18, 14, -3, -2, -3, 6, 9, 6)]),
    ("mane", (-1, 14, -3), (90, 0, 0), [(21, 0, -3, -3, -3, 8, 6, 7)]),
    ("tail", (-1, 12, 8), (36, 0, 0), [(9, 18, 0, 0, -1, 2, 8, 2)]),
] + [(f"leg{i}", p, (0, 0, 0), [(0, 18, 0, 0, -1, 2, 8, 2)])
     for i, p in enumerate(((-2.5, 16, 7), (0.5, 16, 7), (-2.5, 16, -4), (0.5, 16, -4)))]

CREEPER = [
    ("head", (0, 6, 0), (0, 0, 0), [(0, 0, -4, -8, -4, 8, 8, 8)]),
    ("body", (0, 6, 0), (0, 0, 0), [(16, 16, -4, 0, -2, 8, 12, 4)]),
] + _quadruped_legs((0, 16), (4, 6, 4), ((-2, 18, 4), (2, 18, 4), (-2, 18, -4), (2, 18, -4)))

SPIDER = [
    ("head", (0, 15, -3), (0, 0, 0), [(32, 4, -4, -4, -8, 8, 8, 8)]),
    ("neck", (0, 15, 0), (0, 0, 0), [(0, 0, -3, -3, -3, 6, 6, 6)]),
    ("body", (0, 15, 9), (0, 0, 0), [(0, 12, -5, -4, -6, 10, 8, 12)]),
] + [(f"right_leg{i}", (-4, 15, z), (0, yr, zr), [(18, 0, -15, -1, -1, 16, 2, 2)])
     for i, (z, yr, zr) in enumerate(((2, 45, -45), (1, 22.5, -33), (0, -22.5, -33), (-1, -45, -45)))
     ] + [(f"left_leg{i}", (4, 15, z), (0, yr, zr), [(18, 0, -1, -1, -1, 16, 2, 2)])
          for i, (z, yr, zr) in enumerate(((2, -45, 45), (1, -22.5, 33), (0, 22.5, 33), (-1, 45, 45)))]

ENDERMAN = [
    ("head", (0, -14, 0), (0, 0, 0), [(0, 0, -4, -8, -4, 8, 8, 8), (0, 16, -4, -8, -4, 8, 8, 8, -0.5)]),
    ("body", (0, -14, 0), (0, 0, 0), [(32, 16, -4, 0, -2, 8, 12, 4)]),
    ("right_arm", (-5, -12, 0), (0, 0, 0), [(56, 0, -1, -2, -1, 2, 30, 2)]),
    ("left_arm", (5, -12, 0), (0, 0, 0), [(56, 0, -1, -2, -1, 2, 30, 2, 0, True)]),
    ("right_leg", (-2, -6, 0), (0, 0, 0), [(56, 0, -1, 0, -1, 2, 30, 2)]),
    ("left_leg", (2, -6, 0), (0, 0, 0), [(56, 0, -1, 0, -1, 2, 30, 2, 0, True)]),
]

VILLAGER = [
    ("head", (0, 0, 0), (0, 0, 0), [(0, 0, -4, -10, -4, 8, 10, 8), (24, 0, -1, -3, -6, 2, 4, 2)]),
    ("body", (0, 0, 0), (0, 0, 0), [(16, 20, -4, 0, -3, 8, 12, 6), (0, 38, -4, 0, -3, 8, 20, 6, 0.5)]),
    ("arms", (0, 3, -1), (-43, 0, 0), [(44, 22, -8, -2, -2, 4, 8, 4), (44, 22, 4, -2, -2, 4, 8, 4, 0, True),
                                       (40, 38, -4, 2, -2, 8, 4, 4)]),
    ("right_leg", (-2, 12, 0), (0, 0, 0), [(0, 22, -2, 0, -2, 4, 12, 4)]),
    ("left_leg", (2, 12, 0), (0, 0, 0), [(0, 22, -2, 0, -2, 4, 12, 4, 0, True)]),
]

IRON_GOLEM = [
    ("head", (0, -7, -2), (0, 0, 0), [(0, 0, -4, -12, -5.5, 8, 10, 8), (24, 0, -1, -5, -7.5, 2, 4, 2)]),
    ("body", (0, -7, 0), (0, 0, 0), [(0, 40, -9, -2, -6, 18, 12, 11), (0, 70, -4.5, 10, -3, 9, 5, 6, 0.5)]),
    ("right_arm", (0, -7, 0), (0, 0, 0), [(60, 21, -13, -2.5, -3, 4, 30, 6)]),
    ("left_arm", (0, -7, 0), (0, 0, 0), [(60, 58, 9, -2.5, -3, 4, 30, 6)]),
    ("right_leg", (-4, 11, 0), (0, 0, 0), [(37, 0, -3.5, -3, -3, 6, 16, 5)]),
    ("left_leg", (5, 11, 0), (0, 0, 0), [(60, 0, -3.5, -3, -3, 6, 16, 5, 0, True)]),
]

ARMOR_STAND = [
    ("head", (0, 1, 0), (0, 0, 0), [(0, 0, -1, -7, -1, 2, 7, 2)]),
    ("body", (0, 0, 0), (0, 0, 0), [(0, 26, -6, 0, -1.5, 12, 3, 3), (16, 0, -3, 3, -1, 2, 7, 2),
                                    (48, 16, 1, 3, -1, 2, 7, 2), (0, 48, -4, 10, -1, 8, 2, 2)]),
    ("right_arm", (-5, 2, 0), (0, 0, 0), [(24, 0, -2, -2, -1, 2, 12, 2)]),
    ("left_arm", (5, 2, 0), (0, 0, 0), [(32, 16, 0, -2, -1, 2, 12, 2)]),
    ("right_leg", (-1.9, 12, 0), (0, 0, 0), [(8, 0, -1, 0, -1, 2, 11, 2)]),
    ("left_leg", (1.9, 12, 0), (0, 0, 0), [(40, 16, -1, 0, -1, 2, 11, 2)]),
    ("base", (0, 12, 0), (0, 0, 0), [(0, 32, -6, 11, -6, 12, 1, 12)]),
]

# Sheep wool colours (the game's dye colours), by the sheep's Color byte.
WOOL_COLORS = ((0xF9, 0xFF, 0xFE), (0xF9, 0x80, 0x1D), (0xC7, 0x4E, 0xBD), (0x3A, 0xB3, 0xDA),
               (0xFE, 0xD8, 0x3D), (0x80, 0xC7, 0x1F), (0xF3, 0x8B, 0xAA), (0x47, 0x4F, 0x52),
               (0x9D, 0x9D, 0x97), (0x16, 0x9C, 0x9C), (0x89, 0x32, 0xB8), (0x3C, 0x44, 0xAA),
               (0x83, 0x54, 0x32), (0x5E, 0x7C, 0x16), (0xB0, 0x2E, 0x26), (0x1D, 0x1D, 0x21))


def _variant(name, default):
    name = (name or "").replace("minecraft:", "")
    return name or default


# id -> (layers, scale). A layer: (parts, texture size, texture(variant) -> path, tinted).
def _tex(path):
    return lambda _variant_name: path


_ZOMBIE = _humanoid(arms_forward=True)
_SKELETON = _humanoid(skinny=True)
MODELS = {
    "minecraft:pig": ([(PIG, (64, 64), lambda v: f"pig/{_variant(v, 'temperate')}_pig.png", False)], 1.0),
    "minecraft:cow": ([(COW, (64, 64), lambda v: f"cow/{_variant(v, 'temperate')}_cow.png", False)], 1.0),
    "minecraft:mooshroom": ([(COW, (64, 64), lambda v: f"cow/{_variant(v, 'red')}_mooshroom.png", False)], 1.0),
    "minecraft:sheep": ([(SHEEP, (64, 32), _tex("sheep/sheep.png"), False),
                         (SHEEP_WOOL, (64, 32), _tex("sheep/sheep_wool.png"), True)], 1.0),
    "minecraft:chicken": ([(CHICKEN, (64, 32), lambda v: f"chicken/{_variant(v, 'temperate')}_chicken.png",
                            False)], 1.0),
    "minecraft:wolf": ([(WOLF, (64, 32), lambda v: "wolf/wolf.png" if _variant(v, "pale") == "pale"
                         else f"wolf/wolf_{_variant(v, 'pale')}.png", False)], 1.0),
    "minecraft:zombie": ([(_ZOMBIE, (64, 64), _tex("zombie/zombie.png"), False)], 1.0),
    "minecraft:husk": ([(_ZOMBIE, (64, 64), _tex("zombie/husk.png"), False)], 1.0625),
    "minecraft:drowned": ([(_ZOMBIE, (64, 64), _tex("zombie/drowned.png"), False)], 1.0),
    "minecraft:skeleton": ([(_SKELETON, (64, 32), _tex("skeleton/skeleton.png"), False)], 1.0),
    "minecraft:stray": ([(_SKELETON, (64, 32), _tex("skeleton/stray.png"), False)], 1.0),
    "minecraft:bogged": ([(_SKELETON, (64, 32), _tex("skeleton/bogged.png"), False)], 1.0),
    "minecraft:wither_skeleton": ([(_SKELETON, (64, 32), _tex("skeleton/wither_skeleton.png"), False)], 1.2),
    "minecraft:creeper": ([(CREEPER, (64, 32), _tex("creeper/creeper.png"), False)], 1.0),
    "minecraft:spider": ([(SPIDER, (64, 32), _tex("spider/spider.png"), False)], 1.0),
    "minecraft:cave_spider": ([(SPIDER, (64, 32), _tex("spider/cave_spider.png"), False)], 0.7),
    "minecraft:enderman": ([(ENDERMAN, (64, 32), _tex("enderman/enderman.png"), False)], 1.0),
    "minecraft:villager": ([(VILLAGER, (64, 64), _tex("villager/villager.png"), False)], 1.0),
    "minecraft:wandering_trader": ([(VILLAGER, (64, 64), _tex("wandering_trader.png"), False)], 1.0),
    "minecraft:zombie_villager": ([(VILLAGER, (64, 64), _tex("zombie_villager/zombie_villager.png"), False)], 1.0),
    "minecraft:iron_golem": ([(IRON_GOLEM, (128, 128), _tex("iron_golem/iron_golem.png"), False)], 1.0),
    "minecraft:armor_stand": ([(ARMOR_STAND, (64, 64), _tex("armorstand/wood.png"), False)], 1.0),
}

# Real sizes (width, height) in blocks, for the outlines and the plain boxes.
HITBOX = {
    "pig": (0.9, 0.9), "cow": (0.9, 1.4), "mooshroom": (0.9, 1.4), "sheep": (0.9, 1.3), "chicken": (0.4, 0.7),
    "wolf": (0.6, 0.85), "zombie": (0.6, 1.95), "husk": (0.6, 1.95), "drowned": (0.6, 1.95),
    "zombie_villager": (0.6, 1.95), "zombified_piglin": (0.6, 1.95), "skeleton": (0.6, 1.99),
    "stray": (0.6, 1.99), "bogged": (0.6, 1.99), "wither_skeleton": (0.7, 2.4), "creeper": (0.6, 1.7),
    "spider": (1.4, 0.9), "cave_spider": (0.7, 0.5), "enderman": (0.6, 2.9), "villager": (0.6, 1.95),
    "wandering_trader": (0.6, 1.95), "iron_golem": (1.4, 2.7), "armor_stand": (0.5, 1.975),
    "player": (0.6, 1.8), "witch": (0.6, 1.95), "pillager": (0.6, 1.95), "vindicator": (0.6, 1.95),
    "evoker": (0.6, 1.95), "illusioner": (0.6, 1.95), "ravager": (1.95, 2.2), "piglin": (0.6, 1.95),
    "piglin_brute": (0.6, 1.95), "hoglin": (1.3965, 1.4), "zoglin": (1.3965, 1.4), "horse": (1.3965, 1.6),
    "donkey": (1.3965, 1.5), "mule": (1.3965, 1.6), "skeleton_horse": (1.3965, 1.6),
    "zombie_horse": (1.3965, 1.6), "llama": (0.9, 1.87), "trader_llama": (0.9, 1.87), "camel": (1.7, 2.375),
    "rabbit": (0.4, 0.5), "bee": (0.7, 0.6), "fox": (0.6, 0.7), "cat": (0.6, 0.7), "ocelot": (0.6, 0.7),
    "bat": (0.5, 0.9), "parrot": (0.5, 0.9), "turtle": (1.2, 0.4), "goat": (0.9, 1.3), "panda": (1.3, 1.25),
    "polar_bear": (1.4, 1.4), "frog": (0.5, 0.5), "tadpole": (0.4, 0.3), "axolotl": (0.75, 0.42),
    "sniffer": (1.9, 1.75), "armadillo": (0.7, 0.65), "strider": (0.9, 1.7), "allay": (0.35, 0.6),
    "squid": (0.8, 0.8), "glow_squid": (0.8, 0.8), "dolphin": (0.9, 0.6), "cod": (0.5, 0.3),
    "salmon": (0.7, 0.4), "tropical_fish": (0.5, 0.4), "pufferfish": (0.7, 0.7), "guardian": (0.85, 0.85),
    "elder_guardian": (1.9975, 1.9975), "slime": (1.04, 1.04), "magma_cube": (1.04, 1.04),
    "ghast": (4.0, 4.0), "happy_ghast": (4.0, 4.0), "blaze": (0.6, 1.8), "phantom": (0.9, 0.5),
    "shulker": (1.0, 1.0), "warden": (0.9, 2.9), "breeze": (0.6, 1.77), "creaking": (0.9, 2.7),
    "vex": (0.4, 0.8), "endermite": (0.4, 0.3), "silverfish": (0.4, 0.3), "snow_golem": (0.7, 1.9),
    "wither": (0.9, 3.5), "ender_dragon": (16.0, 8.0), "item": (0.25, 0.25), "experience_orb": (0.5, 0.5),
    "falling_block": (0.98, 0.98), "tnt": (0.98, 0.98), "minecart": (0.98, 0.7),
    "chest_minecart": (0.98, 0.7), "furnace_minecart": (0.98, 0.7), "hopper_minecart": (0.98, 0.7),
    "tnt_minecart": (0.98, 0.7), "spawner_minecart": (0.98, 0.7), "command_block_minecart": (0.98, 0.7),
    "item_frame": (0.75, 0.75), "glow_item_frame": (0.75, 0.75), "painting": (1.0, 1.0),
    "end_crystal": (2.0, 2.0), "arrow": (0.5, 0.5), "trident": (0.5, 0.5), "leash_knot": (0.375, 0.5),
    "item_display": (0.5, 0.5), "block_display": (1.0, 1.0), "text_display": (0.5, 0.5),
    "interaction": (1.0, 1.0), "marker": (0.2, 0.2), "nautilus": (0.875, 0.95),
    "zombie_nautilus": (0.875, 0.95),
}
HOSTILE = {"zombie", "husk", "drowned", "zombie_villager", "skeleton", "stray", "bogged", "wither_skeleton",
           "creeper", "spider", "cave_spider", "enderman", "witch", "pillager", "vindicator", "evoker",
           "illusioner", "ravager", "piglin_brute", "hoglin", "zoglin", "slime", "magma_cube", "ghast",
           "blaze", "phantom", "shulker", "warden", "breeze", "creaking", "vex", "endermite", "silverfish",
           "wither", "ender_dragon", "guardian", "elder_guardian", "zombie_nautilus"}


def hitbox(kind: str, baby=False):
    width, height = HITBOX.get(kind.replace("minecraft:", ""), (0.6, 0.6))
    return (width / 2, height / 2) if baby else (width, height)


def label(kind: str) -> str:
    return kind.replace("minecraft:", "").replace("_", " ").title()


def box_color(kind: str):
    name = kind.replace("minecraft:", "")
    if name in HOSTILE:
        return (0.85, 0.15, 0.12)
    if name in HITBOX and not any(word in name for word in ("minecart", "item", "frame", "painting", "display",
                                                          "falling", "tnt", "orb", "arrow", "crystal",
                                                          "marker", "interaction", "leash", "trident")):
        return (0.25, 0.75, 0.3)  # animals and other living things
    return (0.6, 0.6, 0.65)  # things: carts, items, frames...


# ---------------------------------------------------------------------------
# Geometry


def _rot_x(deg):
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    return np.array(((1, 0, 0), (0, c, -s), (0, s, c)))


def _rot_y(deg):
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    return np.array(((c, 0, s), (0, 1, 0), (-s, 0, c)))


def _rot_z(deg):
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    return np.array(((c, -s, 0), (s, c, 0), (0, 0, 1)))


def _box_quads(box, tex_w, tex_h):
    """(6, 4, 3) corners and (6, 4, 2) texture coordinates of a box, as the
    game's ModelPart.Cube makes them."""
    u, v, x, y, z, w, h, d = box[:8]
    grow = box[8] if len(box) > 8 else 0.0
    mirror = box[9] if len(box) > 9 else False
    x0, y0, z0 = x - grow, y - grow, z - grow
    x1, y1, z1 = x + w + grow, y + h + grow, z + d + grow
    if mirror:
        x0, x1 = x1, x0
    p = ((x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
         (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1))
    u0, u1, u2, u3 = u, u + d, u + d + w, u + d + w + w
    u4, u5 = u + d + w + d, u + d + w + d + w
    v0, v1, v2 = v, v + d, v + d + h
    faces = (((5, 4, 0, 1), (u1, v0, u2, v1)), ((2, 3, 7, 6), (u2, v1, u3, v0)),
             ((0, 4, 7, 3), (u0, v1, u1, v2)), ((1, 0, 3, 2), (u1, v1, u2, v2)),
             ((5, 1, 2, 6), (u2, v1, u4, v2)), ((4, 5, 6, 7), (u4, v1, u5, v2)))
    corners, uvs = [], []
    for order, (a, b, c, e) in faces:
        quad = [p[i] for i in order]
        coords = [(c, b), (a, b), (a, e), (c, e)]
        corners.append(quad)  # (a mirrored box only swaps x: faces are drawn from both sides)
        uvs.append([(cu / tex_w, cv / tex_h) for cu, cv in coords])
    return np.array(corners, dtype=np.float64), np.array(uvs, dtype=np.float32)


_PREPARED = {}


def _prepared(parts, tex_size):
    """Per part: (corners (q, 4, 3) in the part's frame, uvs, pivot, rotation
    matrix, is head). Cached per model."""
    key = (id(parts), tex_size)
    found = _PREPARED.get(key)
    if found is None:
        found = []
        for name, pivot, (rx, ry, rz), boxes in parts:
            corners, uvs = zip(*(_box_quads(box, *tex_size) for box in boxes))
            rotation = _rot_z(rz) @ _rot_y(ry) @ _rot_x(rx)
            found.append((np.concatenate(corners), np.concatenate(uvs), np.array(pivot, float), rotation,
                          name == "head"))
        _PREPARED[key] = found
    return found


def model_quads(parts, tex_size, positions, yaws, pitches, scales, owners=False):
    """World corners (n * q * 4, 3) and uvs of ``parts`` drawn for each entity
    (feet at positions, the game's yaw/pitch in degrees); with owners, also
    which entity each corner belongs to (the order is part by part)."""
    out_xyz, out_uv, out_owner = [], [], []
    count = len(positions)
    # The game: rotateY(180 - yaw), scale(-1, -1, 1), translate(0, -1.501, 0).
    angle = np.radians(180.0 - yaws.astype(np.float64))
    cos, sin = np.cos(angle), np.sin(angle)
    for corners, uvs, pivot, rotation, is_head in _prepared(parts, tex_size):
        local = corners.reshape(-1, 3) @ rotation.T  # (k, 3)
        if is_head:
            # The head looks up and down: pitch around x at its pivot, per entity.
            p = np.radians(np.clip(pitches.astype(np.float64), -89, 89))
            c, s = np.cos(p)[:, None], np.sin(p)[:, None]
            y = local[None, :, 1] * c - local[None, :, 2] * s
            z = local[None, :, 1] * s + local[None, :, 2] * c
            pts = np.stack((np.broadcast_to(local[None, :, 0], y.shape), y, z), axis=-1)
        else:
            pts = np.broadcast_to(local[None], (count,) + local.shape)
        pts = pts + pivot  # model units (pixels), y down
        mx = -pts[..., 0] / 16.0
        my = (1.501 * 16 - pts[..., 1]) / 16.0
        mz = pts[..., 2] / 16.0
        sc = scales[:, None]
        mx, my, mz = mx * sc, my * sc, mz * sc
        wx = mx * cos[:, None] + mz * sin[:, None]
        wz = -mx * sin[:, None] + mz * cos[:, None]
        world = np.stack((wx, my, wz), axis=-1) + positions[:, None, :]
        out_xyz.append(world.reshape(-1, 3))
        out_uv.append(np.broadcast_to(uvs.reshape(1, -1, 2), (count, len(local), 2)).reshape(-1, 2))
        out_owner.append(np.repeat(np.arange(count), len(local)))
    xyz, uv = np.concatenate(out_xyz).astype(np.float32), np.concatenate(out_uv).astype(np.float32)
    return (xyz, uv, np.concatenate(out_owner)) if owners else (xyz, uv)


def shade(xyz):
    """A per-vertex brightness from each quad's facing (no lighting in the
    editor): tops bright, sides a little darker, bottoms darkest."""
    quads = xyz.reshape(-1, 4, 3).astype(np.float64)
    normal = np.cross(quads[:, 1] - quads[:, 0], quads[:, 2] - quads[:, 0])
    length = np.linalg.norm(normal, axis=1)
    length[length == 0] = 1
    n = np.abs(normal / length[:, None])
    light = 0.62 * n[:, 2] + 0.75 * n[:, 0] + np.where(normal[:, 1] > 0, 1.0, 0.5) * n[:, 1]
    return np.repeat(np.clip(light, 0.4, 1.0), 4).astype(np.float32)


def build(records, kinds, variants):
    """Quads of every modelled entity, grouped by texture:
    {texture path: (xyz, uv, rgba)}, and the indices of entities with no
    model (drawn as boxes)."""
    groups = {}
    plain = []
    if not len(records):
        return groups, np.zeros(0, dtype=np.int64)
    kind_names = np.array(kinds, dtype=object)
    names = kind_names[records["kind"]]
    for kind in np.unique(names):
        rows = np.nonzero(names == kind)[0]
        model = MODELS.get(kind)
        if model is None:
            plain.append(rows)
            continue
        layers, base_scale = model
        chosen = records[rows]
        scales = np.where(chosen["baby"], 0.5, 1.0) * base_scale
        variant_names = np.array(variants, dtype=object)[chosen["variant"]]
        for variant in np.unique(variant_names):
            sub = np.nonzero(variant_names == variant)[0]
            picked = chosen[sub]
            for parts, tex_size, texture, tinted in layers:
                use = np.ones(len(picked), dtype=bool)
                if tinted:
                    use = ~picked["sheared"]
                if not use.any():
                    continue
                these = picked[use]
                xyz, uv, owner = model_quads(parts, tex_size, these["pos"], these["yaw"], these["pitch"],
                                             scales[sub][use], owners=True)
                light = shade(xyz)
                rgba = np.ones((len(xyz), 4), dtype=np.float32)
                rgba[:, :3] *= light[:, None]
                if tinted:
                    colors = np.array(WOOL_COLORS, dtype=np.float32)[np.clip(these["color"], 0, 15)] / 255.0
                    rgba[:, :3] *= colors[owner]
                path = texture(variant)
                old = groups.get(path)
                if old is None:
                    groups[path] = (xyz, uv, rgba)
                else:
                    groups[path] = (np.concatenate((old[0], xyz)), np.concatenate((old[1], uv)),
                                    np.concatenate((old[2], rgba)))
    plain_rows = np.concatenate(plain) if plain else np.zeros(0, dtype=np.int64)
    return groups, plain_rows


def hitboxes(records, kinds):
    """(n, 2, 3) low/high corners of each entity's real size."""
    lows = np.zeros((len(records), 3), dtype=np.float32)
    highs = np.zeros((len(records), 3), dtype=np.float32)
    sizes = {}
    for i, (kind, baby) in enumerate(zip(records["kind"], records["baby"])):
        key = (int(kind), bool(baby))
        size = sizes.get(key)
        if size is None:
            size = sizes[key] = hitbox(kinds[kind], baby)
        width, height = size
        x, y, z = records["pos"][i]
        lows[i] = (x - width / 2, y, z - width / 2)
        highs[i] = (x + width / 2, y + height, z + width / 2)
    return lows, highs


def box_quads(lows, highs):
    """(n * 24, 3) corners of the six faces of each box."""
    corners = np.array((((0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1)), ((0, 1, 0), (0, 1, 1), (1, 1, 1), (1, 1, 0)),
                        ((0, 0, 0), (0, 1, 0), (1, 1, 0), (1, 0, 0)), ((0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)),
                        ((0, 0, 0), (0, 0, 1), (0, 1, 1), (0, 1, 0)), ((1, 0, 0), (1, 1, 0), (1, 1, 1), (1, 0, 1))),
                       dtype=np.float32).reshape(-1, 3)
    size = (highs - lows)[:, None, :]
    return (lows[:, None, :] + corners[None] * size).reshape(-1, 3)


def box_edges(lows, highs):
    """(n * 24, 3) line ends of the twelve edges of each box."""
    edges = []
    for a, b in (((0, 0, 0), (1, 0, 0)), ((1, 0, 0), (1, 0, 1)), ((1, 0, 1), (0, 0, 1)), ((0, 0, 1), (0, 0, 0)),
                 ((0, 1, 0), (1, 1, 0)), ((1, 1, 0), (1, 1, 1)), ((1, 1, 1), (0, 1, 1)), ((0, 1, 1), (0, 1, 0)),
                 ((0, 0, 0), (0, 1, 0)), ((1, 0, 0), (1, 1, 0)), ((1, 0, 1), (1, 1, 1)), ((0, 0, 1), (0, 1, 1))):
        edges += [a, b]
    corners = np.array(edges, dtype=np.float32)
    size = (highs - lows)[:, None, :]
    return (lows[:, None, :] + corners[None] * size).reshape(-1, 3)


# ---------------------------------------------------------------------------
# Players: the game's default skins


DEFAULT_SKINS = tuple([f"player/slim/{n}.png" for n in ("alex", "ari", "efe", "kai", "makena", "noor", "steve",
                                                         "sunny", "zuri")]
                      + [f"player/wide/{n}.png" for n in ("alex", "ari", "efe", "kai", "makena", "noor", "steve",
                                                          "sunny", "zuri")])
PLAYER_WIDE = _humanoid()
PLAYER_SLIM = _humanoid(slim=True)


def default_skin(uuid_ints):
    """The default skin the game gives a player without one of their own:
    DefaultPlayerSkin.get(uuid) = SKINS[floorMod(uuid.hashCode(), 18)].
    Returns (texture path, slim). uuid_ints: the UUID's four ints, or None."""
    if not uuid_ints or len(uuid_ints) != 4:
        return "player/wide/steve.png", False
    most = ((int(uuid_ints[0]) & 0xFFFFFFFF) << 32) | (int(uuid_ints[1]) & 0xFFFFFFFF)
    least = ((int(uuid_ints[2]) & 0xFFFFFFFF) << 32) | (int(uuid_ints[3]) & 0xFFFFFFFF)
    hilo = most ^ least
    value = ((hilo >> 32) ^ hilo) & 0xFFFFFFFF
    if value >= 1 << 31:
        value -= 1 << 32
    path = DEFAULT_SKINS[value % len(DEFAULT_SKINS)]
    return path, "/slim/" in path
