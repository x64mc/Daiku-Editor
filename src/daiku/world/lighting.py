"""Sky and block light for worlds that store it in their chunks (1.13 and
older). From 1.14 the game relights a chunk saved with isLightOn = 0; older
versions load the stored light as it is, so edited chunks (and the chunks
around them, which light reaches across borders) are relit here, the way
the game spreads light: sky light comes down from above and both kinds
spread one level dimmer per block, through blocks that let light through.

Block opacity and light levels are by block name; they follow the game
closely enough for the result to look right, and the game itself corrects
small differences as blocks update.
"""
from __future__ import annotations

import numpy as np

from daiku.world.legacy_chunks import pack_longs, pack_nibbles

_CLEAR_EXACT = {
    "air", "cave_air", "void_air", "glass", "iron_bars", "torch", "wall_torch", "redstone_torch",
    "redstone_wall_torch", "redstone_wire", "repeater", "comparator", "lever", "rail", "powered_rail",
    "detector_rail", "activator_rail", "ladder", "snow", "cake", "chest", "trapped_chest", "ender_chest",
    "enchanting_table", "brewing_stand", "cauldron", "water_cauldron", "hopper", "flower_pot", "anvil",
    "chipped_anvil", "damaged_anvil", "beacon", "daylight_detector", "end_rod", "end_portal",
    "nether_portal", "fire", "soul_fire", "tripwire", "tripwire_hook", "structure_void", "barrier",
    "dragon_egg", "slime_block", "honey_block", "chorus_plant", "chorus_flower", "end_gateway",
    "sugar_cane", "wheat", "carrots", "potatoes", "beetroots", "melon_stem", "pumpkin_stem",
    "attached_melon_stem", "attached_pumpkin_stem", "nether_wart", "vine", "lily_pad", "cocoa", "cactus",
    "dead_bush", "short_grass", "tall_grass", "fern", "large_fern", "dandelion", "poppy", "blue_orchid",
    "allium", "azure_bluet", "oxeye_daisy", "cornflower", "lily_of_the_valley", "wither_rose",
    "sunflower", "lilac", "rose_bush", "peony", "brown_mushroom", "red_mushroom", "sea_pickle",
    "conduit", "scaffolding", "bell", "lantern", "soul_lantern", "chain", "iron_chain", "lectern",
    "grindstone", "campfire", "soul_campfire", "turtle_egg", "bamboo", "sweet_berry_bush",
    "end_portal_frame", "piston_head", "moving_piston", "frosted_ice", "seagrass", "tall_seagrass",
    "kelp", "kelp_plant", "bubble_column", "light", "candle", "spawner",
}
_CLEAR_SUFFIX = ("_sapling", "_tulip", "_pane", "_glass", "_button", "_pressure_plate", "_sign",
                 "_banner", "_door", "_trapdoor", "_fence", "_fence_gate", "_wall", "_carpet", "_bed",
                 "_skull", "_head", "_coral", "_coral_fan", "_candle", "_rail", "_torch")
_CLEAR_PREFIX = ("potted_", "attached_")
_EMIT = {
    "torch": 14, "wall_torch": 14, "glowstone": 15, "lava": 15, "fire": 15, "soul_fire": 10,
    "sea_lantern": 15, "jack_o_lantern": 15, "beacon": 15, "end_rod": 14, "end_gateway": 15,
    "end_portal": 15, "nether_portal": 11, "magma_block": 3, "brewing_stand": 1, "brown_mushroom": 1,
    "dragon_egg": 1, "end_portal_frame": 1, "ender_chest": 7, "lantern": 15, "soul_lantern": 10,
    "shroomlight": 15, "conduit": 15, "crying_obsidian": 10, "soul_torch": 10, "soul_wall_torch": 10,
}
_EMIT_WHEN_LIT = {"redstone_torch": 7, "redstone_wall_torch": 7, "redstone_lamp": 15, "furnace": 13,
                  "blast_furnace": 13, "smoker": 13, "redstone_ore": 9, "campfire": 15, "soul_campfire": 10}
_cache: dict = {}


def block_light_info(name: str, properties=()) -> tuple[int, int]:
    """(opacity 0..15, light level 0..15) of a block state."""
    key = (name, properties)
    found = _cache.get(key)
    if found is not None:
        return found
    block = name.partition(":")[2]
    props = dict(properties)
    if block in _CLEAR_EXACT or block.endswith(_CLEAR_SUFFIX) or block.startswith(_CLEAR_PREFIX):
        opacity = 0
    elif block.endswith("_leaves") or block == "cobweb":
        opacity = 1
    elif block in ("water", "ice"):
        opacity = 2
    else:
        opacity = 15
    if props.get("waterlogged") == "true" and opacity == 0:
        opacity = 2
    light = _EMIT.get(block, 0)
    if block in _EMIT_WHEN_LIT and props.get("lit", "true" if block.endswith("torch") else "false") == "true":
        light = _EMIT_WHEN_LIT[block]
    if block == "sea_pickle" and props.get("waterlogged") == "true":
        light = 3 * int(props.get("pickles", "1")) + 3
    found = _cache[key] = (opacity, light)
    return found


def _section_luts(palette):
    from daiku.world.chunk import BlockState
    opacity = np.zeros(len(palette.palette), dtype=np.int16)
    light = np.zeros(len(palette.palette), dtype=np.int16)
    for i, tag in enumerate(palette.palette):
        state = BlockState.from_tag(tag)
        opacity[i], light[i] = block_light_info(state.name, state.properties)
    return opacity, light


def chunk_columns(chunk, top: int):
    """(opacity, light) as (top * 16, 16, 16) [y][z][x] int16 arrays."""
    opacity = np.zeros((top * 16, 16, 16), dtype=np.int16)
    light = np.zeros_like(opacity)
    for section_y in chunk._sections_by_y:
        if not 0 <= section_y < top:
            continue
        palette = chunk._section_palette(section_y)
        if palette is None:
            continue
        op_lut, light_lut = _section_luts(palette)
        indices = palette.indices.reshape(16, 16, 16)
        rows = slice(section_y * 16, section_y * 16 + 16)
        opacity[rows] = op_lut[indices]
        light[rows] = light_lut[indices]
    return opacity, light


def height_map(chunk) -> np.ndarray:
    """Pre-1.13 HeightMap: per column (z * 16 + x), one above the highest
    block that light does not pass freely."""
    top = max((y for y in chunk._sections_by_y if 0 <= y < 16), default=-1) + 1
    if top <= 0:
        return np.zeros(256, dtype=np.int32)
    opacity, _light = chunk_columns(chunk, top)
    return _highest(opacity > 0)


def _highest(mask: np.ndarray) -> np.ndarray:
    """Per column (z * 16 + x): 1 + the highest y where mask, else 0."""
    any_set = mask.any(axis=0)
    top = mask.shape[0] - np.argmax(mask[::-1], axis=0)
    return np.where(any_set, top, 0).astype(np.int32).reshape(-1)


def write_heightmaps_113(chunk, level) -> None:
    """1.13 keeps height maps in the chunk (9-bit values, spanning longs)."""
    import nbtlib
    maps = level.get("Heightmaps")
    if not maps:
        return
    top = max((y for y in chunk._sections_by_y if 0 <= y < 16), default=-1) + 1
    if top <= 0:
        values = {name: np.zeros(256, dtype=np.int32) for name in maps}
    else:
        from daiku.world.chunk import BlockState
        opacity, _light = chunk_columns(chunk, top)
        solid = np.zeros_like(opacity, dtype=bool)
        leaves = np.zeros_like(solid)
        filled = np.zeros_like(solid)
        for section_y in chunk._sections_by_y:
            palette = chunk._section_palette(section_y) if 0 <= section_y < top else None
            if palette is None:
                continue
            names = [BlockState.from_tag(tag).name.partition(":")[2] for tag in palette.palette]
            indices = palette.indices.reshape(16, 16, 16)
            rows = slice(section_y * 16, section_y * 16 + 16)
            filled[rows] = np.array([n not in ("air", "cave_air", "void_air") for n in names])[indices]
            leaves[rows] = np.array([n.endswith("_leaves") for n in names])[indices]
        solid = opacity >= 15
        moving = (opacity > 0)
        values = {"WORLD_SURFACE": _highest(filled), "WORLD_SURFACE_WG": _highest(filled),
                  "OCEAN_FLOOR": _highest(solid), "OCEAN_FLOOR_WG": _highest(solid),
                  "LIGHT_BLOCKING": _highest(moving), "MOTION_BLOCKING": _highest(moving),
                  "MOTION_BLOCKING_NO_LEAVES": _highest(moving & ~leaves)}
    for name in list(maps.keys()):
        if name in values:
            maps[name] = pack_longs(values[name].astype(np.uint64), 9, True)
    level["Heightmaps"] = nbtlib.Compound(maps)


# ---- Relighting ----

_TILE = 6  # chunks to write per pass (plus one around for the light coming in)


def relight(world, dimension: str, chunk_keys) -> int:
    """Compute light for these chunks and every chunk next to them, and
    store it in them (chunk.light, written by the codec on save). Returns the
    number of chunks relit."""
    wanted = set()
    for cx, cz in chunk_keys:
        for dx in (-1, 0, 1):
            for dz in (-1, 0, 1):
                wanted.add((cx + dx, cz + dz))
    if not wanted:
        return 0
    has_sky = dimension == "Overworld"
    done = 0
    pending = sorted(wanted)
    while pending:
        x0, z0 = pending[0]
        x0 -= x0 % _TILE  # tiles on a grid
        z0 -= z0 % _TILE
        tile = [k for k in pending if x0 <= k[0] < x0 + _TILE and z0 <= k[1] < z0 + _TILE]
        pending = [k for k in pending if k not in set(tile)]
        done += _relight_tile(world, dimension, tile, x0, z0, has_sky)
    return done


def _relight_tile(world, dimension, tile, x0, z0, has_sky) -> int:
    span = _TILE + 2
    chunks = {}
    for cx in range(x0 - 1, x0 + _TILE + 1):
        for cz in range(z0 - 1, z0 + _TILE + 1):
            try:
                chunks[(cx, cz)] = world.open_chunk(cx, cz, dimension)
            except Exception:
                chunks[(cx, cz)] = None
    top = max((y for c in chunks.values() if c is not None for y in c._sections_by_y if 0 <= y < 16),
              default=-1) + 1
    if top <= 0:
        return 0
    height = top * 16
    opacity = np.zeros((height + 1, span * 16, span * 16), dtype=np.int16)
    emitted = np.zeros_like(opacity)
    for (cx, cz), chunk in chunks.items():
        if chunk is None:
            continue
        op, light = chunk_columns(chunk, top)
        xs = slice((cx - x0 + 1) * 16, (cx - x0 + 2) * 16)
        zs = slice((cz - z0 + 1) * 16, (cz - z0 + 2) * 16)
        opacity[:height, zs, xs] = op
        emitted[:height, zs, xs] = light
    step = np.maximum(opacity, 1)
    if has_sky:
        # Straight down from the sky: dimmed only by blocks that dim light.
        dimming = np.cumsum(opacity[::-1], axis=0)[::-1]
        sky = _spread(np.clip(15 - dimming, 0, 15).astype(np.int16), step, opacity)
    else:
        sky = None
    block = _spread(emitted.copy(), step, opacity, keep=emitted)
    count = 0
    for cx, cz in tile:
        chunk = chunks.get((cx, cz))
        if chunk is None or chunk.codec is None:
            continue
        xs = slice((cx - x0 + 1) * 16, (cx - x0 + 2) * 16)
        zs = slice((cz - z0 + 1) * 16, (cz - z0 + 2) * 16)
        light = {}
        for section_y in chunk._sections_by_y:
            if not 0 <= section_y < top:
                continue
            rows = slice(section_y * 16, section_y * 16 + 16)
            sky_part = sky[rows, zs, xs] if sky is not None else np.zeros((16, 16, 16), np.int16)
            light[section_y] = (pack_nibbles(sky_part.astype(np.uint8)),
                                pack_nibbles(block[rows, zs, xs].astype(np.uint8)))
        chunk.light = light
        chunk.dirty = True
        chunk.save()
        count += 1
    return count


def _spread(level: np.ndarray, step: np.ndarray, opacity: np.ndarray, keep=None) -> np.ndarray:
    """Spread light to the six neighbours, one level per block (more through
    dimming blocks), until nothing changes. Opaque blocks hold no light but
    their own."""
    opaque = opacity >= 15
    level[opaque] = 0 if keep is None else keep[opaque]
    for _ in range(15):
        best = np.zeros_like(level)
        np.maximum(best[1:], level[:-1], out=best[1:])
        np.maximum(best[:-1], level[1:], out=best[:-1])
        np.maximum(best[:, 1:], level[:, :-1], out=best[:, 1:])
        np.maximum(best[:, :-1], level[:, 1:], out=best[:, :-1])
        np.maximum(best[:, :, 1:], level[:, :, :-1], out=best[:, :, 1:])
        np.maximum(best[:, :, :-1], level[:, :, 1:], out=best[:, :, :-1])
        best -= step
        best[opaque] = 0
        grown = np.maximum(level, best)
        if np.array_equal(grown, level):
            break
        level = grown
    return level
