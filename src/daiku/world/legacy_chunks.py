"""Chunks of worlds older than 1.18, shown to the editor in the 1.18 shape.

The editor works on 1.18+ chunks: "sections" with "block_states" palettes
and 4x4x4 "biomes" palettes, "block_entities", current block names. Older
worlds are read into that shape (a *view*) and written back in their own
format when a chunk is saved; nothing that was not edited changes:

* 1.13 - 1.17 (``FlatCodec``): Level.Sections with Palette/BlockStates
  (spanning longs before 1.16), numeric Biomes, TileEntities, and (before
  1.17) Entities in the chunk. Block names are brought up to date
  (grass -> short_grass, sign -> oak_sign...) and put back on saving.
* 1.2 - 1.12 (``NumericCodec``): Blocks/Add/Data numeric ids. Each
  section's palette entry remembers the exact id:data it came from, so
  unedited blocks keep it; edited blocks get the id the game's own 1.13
  conversion table gives the state. Modded blocks (Forge) are kept as
  they are and shown with their registry name.

Light: from 1.14 the game relights a chunk saved with isLightOn = 0. 1.13
and older keep light in the chunk; ``daiku.world.lighting`` computes it
before saving.
"""
from __future__ import annotations

import copy
import math

import nbtlib
import numpy as np

from daiku.world.chunk import BlockState, PaletteContainer

FLATTENING = 1451        # 17w47a: block states
LIGHT_ON = 1952          # 1.14: isLightOn, the game relights on load
BIOMES_3D = 2203         # 19w36a: 1024 biome cells
NON_SPANNING = 2527      # 20w17a: values do not span two longs
ENTITY_FILES = 2681      # 20w45a: entities/r.X.Z.mca
FIRST_NATIVE = 2860      # 1.18

LEGACY_DATA = "legacy_data"
LEGACY_ID = "legacy_id"

# ---- Biomes (numeric ids before 1.18) ----

# id -> name the view uses: today's name where 1.18 only renamed the biome,
# the old name where 1.18 removed it (it still exists in this world).
BIOME_IDS = {
    0: "ocean", 1: "plains", 2: "desert", 3: "windswept_hills", 4: "forest", 5: "taiga", 6: "swamp",
    7: "river", 8: "nether_wastes", 9: "the_end", 10: "frozen_ocean", 11: "frozen_river",
    12: "snowy_plains", 13: "snowy_mountains", 14: "mushroom_fields", 15: "mushroom_field_shore",
    16: "beach", 17: "desert_hills", 18: "wooded_hills", 19: "taiga_hills", 20: "mountain_edge",
    21: "jungle", 22: "jungle_hills", 23: "sparse_jungle", 24: "deep_ocean", 25: "stony_shore",
    26: "snowy_beach", 27: "birch_forest", 28: "birch_forest_hills", 29: "dark_forest",
    30: "snowy_taiga", 31: "snowy_taiga_hills", 32: "old_growth_pine_taiga", 33: "giant_tree_taiga_hills",
    34: "windswept_forest", 35: "savanna", 36: "savanna_plateau", 37: "badlands", 38: "wooded_badlands",
    39: "badlands_plateau", 40: "small_end_islands", 41: "end_midlands", 42: "end_highlands",
    43: "end_barrens", 44: "warm_ocean", 45: "lukewarm_ocean", 46: "cold_ocean", 47: "deep_warm_ocean",
    48: "deep_lukewarm_ocean", 49: "deep_cold_ocean", 50: "deep_frozen_ocean", 127: "the_void",
    129: "sunflower_plains", 130: "desert_lakes", 131: "windswept_gravelly_hills", 132: "flower_forest",
    133: "taiga_mountains", 134: "swamp_hills", 140: "ice_spikes", 149: "modified_jungle",
    151: "modified_jungle_edge", 155: "old_growth_birch_forest", 156: "tall_birch_hills",
    157: "dark_forest_hills", 158: "snowy_taiga_mountains", 160: "old_growth_spruce_taiga",
    161: "giant_spruce_taiga_hills", 162: "modified_gravelly_mountains", 163: "windswept_savanna",
    164: "shattered_savanna_plateau", 165: "eroded_badlands", 166: "modified_wooded_badlands_plateau",
    167: "modified_badlands_plateau", 168: "bamboo_jungle", 169: "bamboo_jungle_hills",
    170: "soul_sand_valley", 171: "crimson_forest", 172: "warped_forest", 173: "basalt_deltas",
    174: "dripstone_caves", 175: "lush_caves",
}
BIOME_IDS = {k: "minecraft:" + v for k, v in BIOME_IDS.items()}
BIOME_NUMBERS = {v: k for k, v in BIOME_IDS.items()}
# Removed biomes drawn with the colours of the one 1.18 turned them into.
BIOME_COLOR_ALIASES = {"minecraft:" + k: "minecraft:" + v for k, v in {
    "snowy_mountains": "snowy_plains", "mushroom_field_shore": "mushroom_fields", "desert_hills": "desert",
    "wooded_hills": "forest", "taiga_hills": "taiga", "mountain_edge": "windswept_hills",
    "jungle_hills": "jungle", "birch_forest_hills": "birch_forest", "snowy_taiga_hills": "snowy_taiga",
    "giant_tree_taiga_hills": "old_growth_pine_taiga", "badlands_plateau": "badlands",
    "deep_warm_ocean": "warm_ocean", "desert_lakes": "desert", "taiga_mountains": "taiga",
    "swamp_hills": "swamp", "modified_jungle": "jungle", "modified_jungle_edge": "sparse_jungle",
    "tall_birch_hills": "old_growth_birch_forest", "dark_forest_hills": "dark_forest",
    "snowy_taiga_mountains": "snowy_taiga", "giant_spruce_taiga_hills": "old_growth_spruce_taiga",
    "modified_gravelly_mountains": "windswept_gravelly_hills",
    "shattered_savanna_plateau": "windswept_savanna", "modified_wooded_badlands_plateau": "wooded_badlands",
    "modified_badlands_plateau": "badlands", "bamboo_jungle_hills": "bamboo_jungle",
}.items()}


def biome_color_name(name: str) -> str:
    return BIOME_COLOR_ALIASES.get(name, name)


def _biome_name(number: int) -> str:
    return BIOME_IDS.get(number) or f"mcedit:biome_{number}"


def _biome_number(name: str) -> int:
    found = BIOME_NUMBERS.get(str(name))
    if found is not None:
        return found
    if str(name).startswith("mcedit:biome_"):
        try:
            return int(str(name)[13:])
        except ValueError:
            pass
    return 1  # plains


def biome_names(data_version: int, release=None) -> list[str]:
    """The biomes a world of this version can hold (for the Biome tool)."""
    if data_version >= ENTITY_FILES:
        top = 175  # 1.17
    elif data_version >= 2566:
        top = 173  # 1.16: nether biomes
    elif data_version >= 1952:
        top = 169  # 1.14: bamboo jungles
    else:
        top = 167
    numbers = [n for n in BIOME_IDS if n <= top]
    if data_version < FLATTENING:
        numbers = [n for n in numbers if n < 40 or n >= 127]  # 1.13 added 40 - 50
        if data_version < 169:  # 1.9 added "the_void"
            numbers = [n for n in numbers if n != 127]
        if release is not None and release < (1, 7):
            numbers = [n for n in numbers if n <= 22]
    return sorted(BIOME_IDS[n] for n in numbers)


# ---- Packed long arrays ----

def unpack_longs(data, bits: int, count: int, spanning: bool) -> np.ndarray:
    words = np.asarray(data).astype(np.int64).view(np.uint64)
    mask = np.uint64((1 << bits) - 1)
    if not spanning:
        per = 64 // bits
        if len(words) < math.ceil(count / per):
            raise ValueError("block-state long array is short")
        index = np.arange(count, dtype=np.uint64)
        shift = (index % np.uint64(per)) * np.uint64(bits)
        return ((words[(index // np.uint64(per)).astype(np.int64)] >> shift) & mask).astype(np.uint16)
    if len(words) < math.ceil(count * bits / 64):
        raise ValueError("block-state long array is short")
    bit = np.arange(count, dtype=np.uint64) * np.uint64(bits)
    word = (bit >> np.uint64(6)).astype(np.int64)
    offset = bit & np.uint64(63)
    low = words[word] >> offset
    spill = offset + np.uint64(bits) > np.uint64(64)
    upper = words[np.minimum(word + 1, len(words) - 1)]
    shift = np.where(spill, np.uint64(64) - offset, np.uint64(0))
    high = np.where(spill, upper << shift, np.uint64(0))
    return ((low | high) & mask).astype(np.uint16)


def pack_longs(values: np.ndarray, bits: int, spanning: bool) -> nbtlib.LongArray:
    values = np.asarray(values, dtype=np.uint64)
    count = len(values)
    if not spanning:
        per = 64 // bits
        words = math.ceil(count / per)
        padded = np.zeros(words * per, dtype=np.uint64)
        padded[:count] = values
        shifts = np.arange(per, dtype=np.uint64) * np.uint64(bits)
        packed = (padded.reshape(words, per) << shifts).sum(axis=1, dtype=np.uint64)
    else:
        words = math.ceil(count * bits / 64)
        packed = np.zeros(words + 1, dtype=np.uint64)
        bit = np.arange(count, dtype=np.uint64) * np.uint64(bits)
        word = (bit >> np.uint64(6)).astype(np.int64)
        offset = bit & np.uint64(63)
        np.bitwise_or.at(packed, word, values << offset)
        spill = offset + np.uint64(bits) > np.uint64(64)
        if spill.any():
            np.bitwise_or.at(packed, word[spill] + 1, values[spill] >> (np.uint64(64) - offset[spill]))
        packed = packed[:words]
    return nbtlib.LongArray(packed.view(np.int64))


def nibbles(tag, count: int = 4096) -> np.ndarray:
    raw = np.asarray(tag).astype(np.int8).view(np.uint8)
    if len(raw) * 2 < count:
        raw = np.concatenate((raw, np.zeros(count // 2 - len(raw), dtype=np.uint8)))
    out = np.empty(count, dtype=np.uint8)
    out[0::2] = raw[:count // 2] & 15
    out[1::2] = raw[:count // 2] >> 4
    return out


def pack_nibbles(values: np.ndarray) -> nbtlib.ByteArray:
    values = np.asarray(values, dtype=np.uint8).reshape(-1)
    packed = (values[0::2] & 15) | ((values[1::2] & 15) << 4)
    return nbtlib.ByteArray(packed.astype(np.uint8).view(np.int8))


# ---- Block names that changed after 1.13 ----

_RENAMES = (  # (name in the world, name today, first DataVersion with today's name)
    ("minecraft:sign", "minecraft:oak_sign", 1952),
    ("minecraft:wall_sign", "minecraft:oak_wall_sign", 1952),
    ("minecraft:stone_slab", "minecraft:smooth_stone_slab", 1952),
    ("minecraft:grass_path", "minecraft:dirt_path", 2700),
    ("minecraft:grass", "minecraft:short_grass", 3698),
    ("minecraft:chain", "minecraft:iron_chain", 4554),
)
_WALL_SIDES = ("east", "west", "north", "south")


class NameMapper:
    """Block states of one world version <-> today's, one-to-one."""

    def __init__(self, data_version: int):
        self.data_version = data_version
        self.forward = {old: new for old, new, since in _RENAMES if data_version < since}
        self.backward = {new: old for old, new in self.forward.items()}
        self._up, self._down = {}, {}

    def up(self, state: BlockState) -> BlockState:
        found = self._up.get(state)
        if found is None:
            found = self._up[state] = self._convert(state, True)
        return found

    def down(self, state: BlockState) -> BlockState:
        found = self._down.get(state)
        if found is None:
            found = self._down[state] = self._convert(state, False)
        return found

    def _convert(self, state: BlockState, up: bool) -> BlockState:
        names = self.forward if up else self.backward
        name = names.get(state.name, state.name)
        props = dict(state.properties)
        if self.data_version < 2700:  # 1.17: water_cauldron
            if up and name == "minecraft:cauldron":
                level = props.pop("level", "0")
                if level != "0":
                    name, props = "minecraft:water_cauldron", {"level": level}
            elif not up and name == "minecraft:water_cauldron":
                name = "minecraft:cauldron"
            elif not up and name == "minecraft:cauldron":
                props["level"] = "0"
        if self.data_version < 2566 and name.endswith("_wall") and any(s in props for s in _WALL_SIDES):
            for side in _WALL_SIDES:
                if side in props:
                    if up:
                        props[side] = "low" if props[side] == "true" else "none"
                    else:
                        props[side] = "false" if props[side] == "none" else "true"
        if name == state.name and props == dict(state.properties):
            return state
        return BlockState(name, tuple(sorted(props.items())))


# ---- Shared view building ----

def _view_container(tags, indices: np.ndarray, limit: int):
    """A 1.18 block_states compound and its PaletteContainer (indices kept)."""
    container = nbtlib.Compound({"palette": nbtlib.List[nbtlib.Compound](tags)})
    palette = PaletteContainer.from_indices(container, indices, limit)
    if len(tags) > 1:
        palette._repack()
    return container, palette


def _biome_cells_3d(values: np.ndarray, section_y: int) -> list[str]:
    return [_biome_name(int(v)) for v in values[section_y * 64:section_y * 64 + 64]]


def _biome_cells_2d(columns: np.ndarray) -> list[str]:
    """64 cells of a section from a 16x16 column grid (z * 16 + x): each
    cell takes the column at its corner; the same for every height."""
    grid = columns.reshape(16, 16)[::4, ::4]  # [z][x]
    layer = [_biome_name(int(v)) for v in grid.reshape(-1)]
    return layer * 4


def _biome_container(cells: list[str]) -> nbtlib.Compound:
    names = list(dict.fromkeys(cells))
    biomes = nbtlib.Compound({"palette": nbtlib.List[nbtlib.String]([nbtlib.String(n) for n in names])})
    if len(names) > 1:
        bits = (len(names) - 1).bit_length()
        lookup = {n: i for i, n in enumerate(names)}
        biomes["data"] = pack_longs(np.array([lookup[c] for c in cells]), bits, False)
    return biomes


class _Codec:
    """What both old formats share: biomes, entity lists, writing back."""

    own_light = False      # 1.13 and older: lighting.relight() before saving
    palette_limit = 4096
    min_section, max_section = 0, 15

    def __init__(self, world):
        self.world = world
        self.data_version = int(world.data_version or 0)

    def load(self, chunk, root):
        level = root.get("Level")
        if level is None:
            raise ValueError("chunk has no Level compound")
        chunk.raw_root = root
        view = nbtlib.Compound({
            "xPos": level.get("xPos", nbtlib.Int(chunk.chunk_x)),
            "zPos": level.get("zPos", nbtlib.Int(chunk.chunk_z)),
            "sections": nbtlib.List[nbtlib.Compound](),
        })
        if "isLightOn" in level:
            view["isLightOn"] = level["isLightOn"]
        entities = level.get("TileEntities")
        if entities is None:
            entities = level["TileEntities"] = nbtlib.List[nbtlib.Compound]()
        view["block_entities"] = entities
        if self.data_version < ENTITY_FILES:
            mobs = level.get("Entities")
            if mobs is None:
                mobs = level["Entities"] = nbtlib.List[nbtlib.Compound]()
            view["Entities"] = mobs
        chunk.root = view
        chunk.palette_limit = self.palette_limit
        chunk.light = {}
        biomes = level.get("Biomes")
        chunk.raw_biomes = None if biomes is None else np.asarray(biomes).astype(np.int64) & (
            0xFF if self.data_version < FLATTENING else 0xFFFFFFFF)
        return view, level

    def _view_biomes(self, chunk, section_y):
        biomes = chunk.raw_biomes
        if biomes is None:
            return None
        if len(biomes) >= 1024:
            return _biome_cells_3d(biomes, section_y)
        if len(biomes) >= 256:
            return _biome_cells_2d(biomes[:256])
        return None

    def _add_view_section(self, chunk, section_y, tags, indices):
        container, palette = _view_container(tags, indices, self.palette_limit)
        section = nbtlib.Compound({"Y": nbtlib.Byte(section_y), "block_states": container})
        cells = self._view_biomes(chunk, section_y)
        if cells is not None:
            section["biomes"] = _biome_container(cells)
        chunk.root["sections"].append(section)
        chunk._palette_cache[section_y] = palette

    def _write_biomes(self, chunk, level):
        """Biome cells changed in the view go back into Level.Biomes."""
        original = chunk.raw_biomes
        if original is None or not any(s.get("biomes") is not None for s in chunk.sections):
            return
        values = original.copy()
        three_d = len(values) >= 1024
        changed = False
        for section_y, section in chunk._sections_by_y.items():
            if section.get("biomes") is None or not 0 <= section_y < 16:
                continue
            cells = chunk.read_biomes(section_y)
            before = self._view_biomes(chunk, section_y)
            if before == cells:
                continue
            for index, (old, new) in enumerate(zip(before or [None] * 64, cells)):
                if old == new:
                    continue
                number = _biome_number(new)
                if three_d:
                    values[section_y * 64 + index] = number
                else:  # every column of the 4x4 cell
                    cz, cx = (index >> 2) & 3, index & 3
                    for dz in range(4):
                        start = (cz * 4 + dz) * 16 + cx * 4
                        values[start:start + 4] = number
                changed = True
        if not changed:
            return
        if self.data_version < FLATTENING:
            level["Biomes"] = nbtlib.ByteArray(values.astype(np.uint8).view(np.int8))
        else:
            level["Biomes"] = nbtlib.IntArray(values.astype(np.uint32).view(np.int32))
        chunk.raw_biomes = values
        if not three_d:
            # One biome per column: every height shows the new one, so a
            # later save does not take the other sections' old cells back.
            for section_y, section in chunk._sections_by_y.items():
                if section.get("biomes") is not None:
                    section["biomes"] = _biome_container(self._view_biomes(chunk, section_y))
                    chunk._biome_palette_cache.pop(section_y, None)

    def _write_lists(self, chunk, level):
        level["TileEntities"] = chunk.root.get("block_entities") or nbtlib.List[nbtlib.Compound]()
        if self.data_version < ENTITY_FILES:
            level["Entities"] = chunk.root.get("Entities") or nbtlib.List[nbtlib.Compound]()


class FlatCodec(_Codec):
    """1.13 - 1.17 chunks."""

    # Block entities have today's ids and are read and written as they are,
    # so blocks placed without one get theirs as in a 1.18+ world.
    completes_block_entities = True

    def __init__(self, world):
        super().__init__(world)
        self.names = NameMapper(self.data_version)
        self.spanning = self.data_version < NON_SPANNING
        self.own_light = self.data_version < LIGHT_ON

    def load(self, chunk, root):
        view, level = super().load(chunk, root)
        for section in level.get("Sections") or ():
            if "Palette" not in section or "Y" not in section:
                continue
            section_y = int(section["Y"])
            if not self.min_section <= section_y <= self.max_section:
                continue
            old = section["Palette"]
            if not len(old):
                continue
            bits = max(4, (len(old) - 1).bit_length())
            if "BlockStates" in section:
                indices = unpack_longs(section["BlockStates"], bits, 4096, self.spanning)
            elif len(old) == 1:
                indices = np.zeros(4096, dtype=np.uint16)
            else:
                raise ValueError("block states are missing for a multi-entry palette")
            if int(indices.max()) >= len(old):
                raise ValueError("block-state palette contains an invalid index")
            tags = [self.names.up(BlockState.from_tag(tag)).to_tag() for tag in old]
            self._add_view_section(chunk, section_y, tags, indices)
        return view

    def save(self, chunk):
        root = chunk.raw_root
        level = root["Level"]
        old_sections = {int(s["Y"]): s for s in level.get("Sections") or () if "Y" in s}
        sections = nbtlib.List[nbtlib.Compound]()
        written = set()
        for section_y in sorted(set(old_sections) | set(chunk._sections_by_y)):
            palette = chunk._palette_cache.get(section_y) if section_y in chunk._sections_by_y else None
            if palette is None:
                if section_y in old_sections:
                    sections.append(old_sections[section_y])
                continue
            section = old_sections.get(section_y)
            section = nbtlib.Compound() if section is None else section
            section["Y"] = nbtlib.Byte(section_y)
            used, indices = np.unique(palette.indices, return_inverse=True)
            states = [self.names.down(BlockState.from_tag(palette.palette[int(i)])) for i in used]
            # Equal states in one palette are merged.
            merged = list(dict.fromkeys(states))
            if len(merged) != len(states):
                remap = np.array([merged.index(s) for s in states], dtype=np.uint16)
                indices = remap[indices]
            if len(merged) == 1 and merged[0].name in ("minecraft:air", "minecraft:cave_air") \
                    and section_y not in old_sections:
                continue  # a new section that stayed empty
            section["Palette"] = nbtlib.List[nbtlib.Compound]([s.to_tag() for s in merged])
            bits = max(4, (len(merged) - 1).bit_length())
            section["BlockStates"] = pack_longs(indices.astype(np.uint16), bits, self.spanning)
            if self.own_light:
                light = chunk.light.get(section_y)
                if light is not None:
                    section["SkyLight"], section["BlockLight"] = light
                else:
                    section.setdefault("SkyLight", pack_nibbles(np.full(4096, 15, np.uint8)))
                    section.setdefault("BlockLight", pack_nibbles(np.zeros(4096, np.uint8)))
            sections.append(section)
            written.add(section_y)
        level["Sections"] = sections
        self._write_biomes(chunk, level)
        self._write_lists(chunk, level)
        if self.own_light:
            from daiku.world import lighting
            lighting.write_heightmaps_113(chunk, level)
        else:
            level["isLightOn"] = nbtlib.Byte(0)
            for section in sections:
                section.pop("SkyLight", None)
                section.pop("BlockLight", None)
            level.pop("Heightmaps", None)
        return root


class NumericCodec(_Codec):
    """1.2 - 1.12 chunks (numeric block ids)."""

    own_light = True

    def __init__(self, world, release=None):
        super().__init__(world)
        from daiku.formats.legacy_ids import ReverseTable, flattening_table
        self.release = release
        self.table = flattening_table()
        self.reverse = ReverseTable(self.table)
        self.modded = _forge_block_names(world.level_data)
        self._states = {}
        self._entity_blocks = {}
        self.missing = 0  # edited states with no id in this version (written as air)

    def state_for(self, raw: int) -> BlockState:
        found = self._states.get(raw)
        if found is None:
            from daiku.formats.legacy_ids import legacy_to_state
            block_id, data = raw >> 4, raw & 15
            found = legacy_to_state(self.table, block_id, data) if block_id < 256 or not self.modded else None
            if found is None or block_id in self.modded:
                name = self.modded.get(block_id) or f"minecraft:legacy_{block_id}"
                if ":" not in name:
                    name = "minecraft:" + name
                found = BlockState(name, ((LEGACY_DATA, str(data)), (LEGACY_ID, str(block_id))))
            self._states[raw] = found
        return found

    @property
    def world_release(self):
        return tuple(self.release) if self.release else _release_of(self.data_version)

    def entity_block(self, state: BlockState):
        """((id, data), block entity fields) of a bed, banner, head, pot or
        note block (their kind or colour is in the block entity), else None."""
        found = self._entity_blocks.get(state, False)
        if found is False:
            from daiku.formats.block_entity_versions import legacy_block
            found = self._entity_blocks[state] = legacy_block(state, self.world_release)
        return found

    def raw_for(self, state: BlockState) -> int:
        props = dict(state.properties)
        if LEGACY_ID in props:
            try:
                return int(props[LEGACY_ID]) << 4 | (int(props.get(LEGACY_DATA, 0)) & 15)
            except ValueError:
                pass
        special = self.entity_block(state)
        found = special[0] if special is not None else self.reverse.lookup(state)
        if found is None or not _available(found[0], found[1], self.world_release):
            self.missing += 1  # newer than this world's version
            return 0
        return found[0] << 4 | found[1]

    # Block entities that decide their block's kind or colour, and the ids of those blocks.
    _ENTITY_KINDS = {"bed": (26,), "banner": (176, 177), "skull": (144,), "flower_pot": (140,),
                     "noteblock": (25,)}

    def _kind_entities(self, level):
        """{section y: [(index in the section, TileEntities entry)]} of those block entities."""
        from daiku.formats.legacy_entities import OLD_BLOCK_ENTITY_IDS
        out = {}
        for entity in level.get("TileEntities") or ():
            short = str(entity.get("id", "")).split(":", 1)[-1]
            short = OLD_BLOCK_ENTITY_IDS.get(short, short)
            if short not in self._ENTITY_KINDS:
                continue
            try:
                x, y, z = (int(entity[k]) for k in ("x", "y", "z"))
            except (KeyError, ValueError):
                continue
            out.setdefault(y >> 4, []).append((((y & 15) << 8) | ((z & 15) << 4) | (x & 15), short, entity))
        return out

    def load(self, chunk, root):
        view, level = super().load(chunk, root)
        from daiku.formats.legacy_entities import convert_block_entity
        kinds = self._kind_entities(level)
        chunk.raw_pairs = {}
        for section in level.get("Sections") or ():
            if "Blocks" not in section or "Y" not in section:
                continue
            section_y = int(section["Y"])
            if not self.min_section <= section_y <= self.max_section:
                continue
            blocks = np.asarray(section["Blocks"]).astype(np.int8).view(np.uint8).astype(np.uint16)
            if len(blocks) != 4096:
                raise ValueError("section Blocks is not 4096 bytes")
            raw = blocks << 4
            if "Add" in section:
                raw |= nibbles(section["Add"]).astype(np.uint16) << 12
            if "Data" in section:
                raw |= nibbles(section["Data"]).astype(np.uint16)
            used, indices = np.unique(raw, return_inverse=True)
            pairs = [int(v) for v in used]
            tags = [self.state_for(v).to_tag() for v in pairs]
            # A bed's colour, a banner's colour, a head's kind, a pot's plant
            # and a note block's note are in their block entity: shown here,
            # while the stored id and data stay as they are.
            extra = {}
            for i, short, entity in kinds.get(section_y, ()):
                value = int(raw[i])
                if value >> 4 not in self._ENTITY_KINDS[short]:
                    continue  # left over from a block that is gone
                base = self.state_for(value)
                try:
                    state, _tag = convert_block_entity(entity, base, value & 15)
                except (KeyError, ValueError, TypeError, IndexError):
                    continue
                if state == base:
                    continue
                j = extra.get((state, value))
                if j is None:
                    j = extra[(state, value)] = len(pairs)
                    pairs.append(value)
                    tags.append(state.to_tag())
                indices[i] = j
            chunk.raw_pairs[section_y] = pairs
            self._add_view_section(chunk, section_y, tags, indices.astype(np.uint16))
        return view

    def save(self, chunk):
        from daiku.world import lighting
        root = chunk.raw_root
        level = root["Level"]
        old_sections = {int(s["Y"]): s for s in level.get("Sections") or () if "Y" in s}
        sections = nbtlib.List[nbtlib.Compound]()
        for section_y in sorted(set(old_sections) | set(chunk._sections_by_y)):
            palette = chunk._palette_cache.get(section_y) if section_y in chunk._sections_by_y else None
            if palette is None:
                if section_y in old_sections:
                    sections.append(old_sections[section_y])
                continue
            pairs = chunk.raw_pairs.get(section_y, [])
            lookup = np.array([pairs[i] if i < len(pairs) else
                               self.raw_for(BlockState.from_tag(tag))
                               for i, tag in enumerate(palette.palette)], dtype=np.uint16)
            raw = lookup[palette.indices]
            self._write_kind_entities(chunk, section_y, palette)
            if not raw.any():
                continue  # all air: the game does not store the section
            section = old_sections.get(section_y)
            section = nbtlib.Compound() if section is None else section
            section["Y"] = nbtlib.Byte(section_y)
            section["Blocks"] = nbtlib.ByteArray(((raw >> 4) & 0xFF).astype(np.uint8).view(np.int8))
            section["Data"] = pack_nibbles((raw & 15).astype(np.uint8))
            add = (raw >> 12).astype(np.uint8)
            if add.any():
                section["Add"] = pack_nibbles(add)
            else:
                section.pop("Add", None)
            light = chunk.light.get(section_y)
            if light is not None:
                section["SkyLight"], section["BlockLight"] = light
            else:
                section.setdefault("SkyLight", pack_nibbles(np.full(4096, 15, np.uint8)))
                section.setdefault("BlockLight", pack_nibbles(np.zeros(4096, np.uint8)))
            sections.append(section)
        level["Sections"] = sections
        self._write_biomes(chunk, level)
        self._write_lists(chunk, level)
        level["HeightMap"] = nbtlib.IntArray(lighting.height_map(chunk).astype(np.int32))
        level["LightPopulated"] = nbtlib.Byte(0)  # the game checks the light again too
        return root

    def _write_kind_entities(self, chunk, section_y, palette):
        """Beds, banners, heads, pots and note blocks get the block entity
        that says their colour, kind, plant or note (one already there keeps
        everything else, such as a head's owner or a banner's patterns)."""
        fields_of = {}
        for i, tag in enumerate(palette.palette):
            special = self.entity_block(BlockState.from_tag(tag))
            if special is not None and special[1]:
                fields_of[i] = special[1]
        if not fields_of:
            return
        from daiku.formats.block_entity_versions import chunk_format, legacy_entity_id
        from daiku.formats.legacy_entities import OLD_BLOCK_ENTITY_IDS
        key = chunk_format(chunk)[0]
        indices = np.asarray(palette.indices).reshape(-1)
        where = np.nonzero(np.isin(indices, list(fields_of)))[0]
        if not where.size:
            return
        entities = list(chunk.root.get("block_entities") or ())
        at = {}
        for n, entity in enumerate(entities):
            try:
                at[(int(entity["x"]), int(entity["y"]), int(entity["z"]))] = n
            except (KeyError, ValueError, TypeError):
                continue
        changed = False
        for k in where.tolist():
            fields = fields_of[int(indices[k])]
            pos = (chunk.chunk_x * 16 + (k & 15), section_y * 16 + (k >> 8), chunk.chunk_z * 16 + ((k >> 4) & 15))
            n = at.get(pos)
            entity = entities[n] if n is not None else None
            if entity is not None:
                short = str(entity.get("id", "")).split(":", 1)[-1]
                if OLD_BLOCK_ENTITY_IDS.get(short, short) != fields["id"]:
                    entity = None  # another block's: replaced
            if entity is None:
                entity = nbtlib.Compound({"id": nbtlib.String(legacy_entity_id(fields["id"], key)),
                                          "x": nbtlib.Int(pos[0]), "y": nbtlib.Int(pos[1]), "z": nbtlib.Int(pos[2])})
                if n is None:
                    at[pos] = len(entities)
                    entities.append(entity)
                else:
                    entities[n] = entity
                changed = True
            for name, value in fields.items():
                if name == "id":
                    continue
                old = entity.get(name)
                if old is None or type(old) is not type(value) or old != value:
                    entity[name] = value
                    changed = True
        if changed:
            chunk.root["block_entities"] = nbtlib.List[nbtlib.Compound](entities)

    # ---- Blocks of this version (the block picker) ----

    def block_names(self) -> list[str]:
        release = self.release or _release_of(self.data_version)
        names = []
        for key in sorted(self.table):
            block_id, data = key >> 4, key & 15
            if _available(block_id, data, release):
                names.append(self.table[key].name)
        return list(dict.fromkeys(names))


def _forge_block_names(level_data) -> dict[int, str]:
    """{numeric id: registry name} of the blocks Forge registered (mods)."""
    fml = level_data.get("FML") if level_data is not None else None
    out = {}
    if not fml:
        return out
    try:
        registry = (fml.get("Registries") or {}).get("minecraft:blocks")
        if registry is not None:
            for entry in registry.get("ids") or ():
                out[int(entry["V"])] = str(entry["K"])
        for entry in fml.get("ItemData") or ():  # 1.7: "\x01" marks a block
            key = str(entry["K"])
            if key.startswith("\x01"):
                out[int(entry["V"])] = key[1:]
    except (KeyError, TypeError, ValueError):
        return {}
    return {k: v for k, v in out.items() if not v.startswith("minecraft:")}


# ---- Which numeric ids each release has ----

_ID_SINCE = {}
for _ids, _release in (((159, 170, 171, 172, 173), (1, 6)),
                       ((95, 160, 161, 162, 163, 164, 174, 175), (1, 7)),
                       (tuple(range(165, 170)) + tuple(range(176, 198)), (1, 8)),
                       (tuple(range(198, 213)) + (255,), (1, 9)),
                       (tuple(range(213, 218)), (1, 10)),
                       (tuple(range(218, 235)), (1, 11)),
                       (tuple(range(235, 253)), (1, 12))):
    for _id in _ids:
        _ID_SINCE[_id] = _release
_VARIANT_SINCE = {(3, 2): (1, 7), (5, 4): (1, 7), (5, 5): (1, 7), (6, 4): (1, 7), (6, 5): (1, 7),
                  (12, 1): (1, 7), (125, 4): (1, 7), (125, 5): (1, 7), (126, 4): (1, 7),
                  (126, 5): (1, 7), (126, 12): (1, 7), (126, 13): (1, 7), (19, 1): (1, 8), (3, 1): (1, 8),
                  (97, 3): (1, 8), (97, 4): (1, 8), (97, 5): (1, 8)}
for _data in range(1, 9):
    _VARIANT_SINCE[(38, _data)] = (1, 7)
# Buttons on the floor or ceiling came in 1.8 (14w04a); before, data 0 and 5 do not exist.
for _block in (77, 143):
    for _data in (0, 5, 8, 13):
        _VARIANT_SINCE[(_block, _data)] = (1, 8)
for _data in range(1, 7):
    _VARIANT_SINCE[(1, _data)] = (1, 8)


def _available(block_id: int, data: int, release) -> bool:
    if block_id in (253, 254):
        return False
    return (release >= _ID_SINCE.get(block_id, (1, 0))
            and release >= _VARIANT_SINCE.get((block_id, data), (1, 0)))


def _release_of(data_version: int):
    for limit, release in ((1139, (1, 12)), (819, (1, 11)), (510, (1, 10)), (169, (1, 9))):
        if data_version >= limit:
            return release
    return (1, 8)


def release_guess(level_data):
    """(major, minor) of a world without a DataVersion (1.8 and older), or
    None when the world does not say (1.6 or 1.7)."""
    data = level_data.get("Data", {})
    if "BorderSize" in data or "BorderCenterX" in data:
        return (1, 8)
    # Forge worlds list Forge's version: 9.x is 1.6, 10.x 1.7, 11.x 1.8.
    for mod in (level_data.get("FML") or {}).get("ModList") or ():
        if str(mod.get("ModId", "")) == "Forge":
            major = str(mod.get("ModVersion", "")).split(".")[0]
            if major.isdigit() and 9 <= int(major) <= 11:
                return (1, int(major) - 3)
    return None


def codec_for(world, release=None):
    """The codec for a world's chunks, or None for 1.18+ (native)."""
    data_version = int(world.data_version or 0)
    if data_version >= FIRST_NATIVE:
        return None
    if data_version >= FLATTENING:
        return FlatCodec(world)
    return NumericCodec(world, release)
