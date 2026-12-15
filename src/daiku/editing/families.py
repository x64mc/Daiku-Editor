"""Block families for Replace: the blocks that differ only by colour or wood
type (all wool, every kind of planks, the stained glass panes...).

A block's family is its name with the colour or wood replaced by ``*``:
``red_wool`` -> ``*_wool``, ``stripped_dark_oak_log`` -> ``stripped_*_log``;
the colour or wood is its variant. Replace can then find a whole family at
once, and keep each block's colour while changing the material
(``red_wool`` -> ``red_terracotta``, ``blue_wool`` -> ``blue_terracotta``).
"""
from __future__ import annotations

import fnmatch
from functools import lru_cache

from daiku.world.chunk import BlockState

DYES = ("white", "orange", "magenta", "light_blue", "yellow", "lime", "pink", "gray", "light_gray",
        "cyan", "purple", "blue", "brown", "green", "red", "black")
WOODS = ("oak", "spruce", "birch", "jungle", "acacia", "dark_oak", "mangrove", "cherry", "pale_oak",
         "bamboo", "crimson", "warped")
# Longest first: dark_oak before oak, light_blue before blue.
VARIANTS = tuple(sorted(DYES + WOODS, key=len, reverse=True))


@lru_cache(maxsize=4096)
def split(name: str):
    """(family, variant) of a block ID, or (None, None) if it has no colour or wood."""
    namespace, _, short = name.rpartition(":")
    tokens = short.split("_")
    for variant in VARIANTS:
        parts = variant.split("_")
        n = len(parts)
        for i in range(len(tokens) - n + 1):
            if tokens[i:i + n] == parts and len(tokens) > n:
                family = "_".join(tokens[:i] + ["*"] + tokens[i + n:])
                return (f"{namespace or 'minecraft'}:{family}", variant)
    return (None, None)


def family_of(name: str) -> str | None:
    return split(name)[0]


def members(name: str, known) -> list[str]:
    """The blocks of ``name``'s family among ``known`` (just ``name`` if it has none)."""
    family = family_of(name)
    if family is None:
        return [name]
    return sorted(n for n in known if family_of(n) == family)


def family_matcher(name: str):
    """A mask: any block of ``name``'s family (any state)."""
    family = family_of(name)
    if family is None:
        return lambda block: block.name == name
    return lambda block: family_of(block.name) == family


def glob_matcher(pattern: str):
    """A mask for a name with ``*`` in it (``*_wool``, ``minecraft:*_planks``)."""
    full = pattern if ":" in pattern else f"minecraft:{pattern}"
    seen = {}  # name -> bool: a world has few block names, and masks run per block

    def test(block):
        hit = seen.get(block.name)
        if hit is None:
            hit = seen[block.name] = fnmatch.fnmatchcase(block.name, full)
        return hit
    return test


def keep_variant(target: BlockState, found: str, known) -> BlockState:
    """``target`` in the colour or wood of the block ``found``: the material
    changes, the colour stays. ``target`` itself when that block does not exist."""
    family = family_of(target.name)
    variant = split(found)[1]
    if family is None or variant is None:
        return target
    name = family.replace("*", variant, 1)
    if known is not None and name not in known:
        return target
    return BlockState(name, target.properties)
