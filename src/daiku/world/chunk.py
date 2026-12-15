"""Palette-based block access for modern Java chunks."""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass

import nbtlib
import numpy as np


AIR = nbtlib.Compound({"Name": nbtlib.String("minecraft:air")})


@dataclass(frozen=True)
class BlockState:
    name: str
    properties: tuple[tuple[str, str], ...] = ()

    @classmethod
    def from_tag(cls, tag) -> "BlockState":
        name = str(tag.get("Name", "minecraft:air"))
        props = tag.get("Properties", {})
        return cls(name, tuple(sorted((str(k), str(v)) for k, v in props.items())))

    def to_tag(self) -> nbtlib.Compound:
        tag = nbtlib.Compound({"Name": nbtlib.String(self.name)})
        if self.properties:
            tag["Properties"] = nbtlib.Compound(
                {key: nbtlib.String(value) for key, value in self.properties}
            )
        return tag


_default_states = None  # state -> the state with the game's defaults filled in
_placed_cache: dict = {}


def set_default_states(fill) -> None:
    """Set by the editor once the game's block states are known: a function
    giving a state with every property it leaves out set to the game's
    default (None: blocks are written as they are given)."""
    global _default_states
    _default_states = fill
    _placed_cache.clear()


def as_placed(state: BlockState) -> BlockState:
    """A block as written by the editor: with its whole state, as the game
    writes a block placed by a player. Left out, a property is read as the
    game's default anyway, but the editor's own tools (flip, the other half
    of a door...) would not see it. Leaves left without ``persistent`` would
    load as wild leaves far from any log and fall away within minutes, so
    they are written as placed by hand (persistent=true)."""
    found = _placed_cache.get(state)
    if found is not None:
        return found
    out = state
    if state.name.endswith("_leaves") and not any(key == "persistent" for key, _v in state.properties):
        out = BlockState(state.name, tuple(sorted(state.properties + (("persistent", "true"),))))
    if _default_states is not None:
        out = _default_states(out)
    if len(_placed_cache) > 20000:
        _placed_cache.clear()
    _placed_cache[state] = out
    return out


# Blocks the game keeps a block entity for (1.18+ names), and that entity's
# id. Without one a head, chest, bed, sign, banner or shulker box is not
# drawn at all (the game makes it only when something asks for it).
_ENTITY_EXACT = {
    "furnace": "furnace", "smoker": "smoker", "blast_furnace": "blast_furnace", "dispenser": "dispenser",
    "dropper": "dropper", "hopper": "hopper", "brewing_stand": "brewing_stand", "beacon": "beacon",
    "jukebox": "jukebox", "spawner": "mob_spawner", "enchanting_table": "enchanting_table",
    "end_portal": "end_portal", "end_gateway": "end_gateway", "daylight_detector": "daylight_detector",
    "comparator": "comparator", "structure_block": "structure_block", "barrel": "barrel", "lectern": "lectern",
    "bell": "bell", "jigsaw": "jigsaw", "beehive": "beehive", "bee_nest": "beehive", "conduit": "conduit",
    "sculk_catalyst": "sculk_catalyst", "sculk_shrieker": "sculk_shrieker", "sculk_sensor": "sculk_sensor",
    "calibrated_sculk_sensor": "calibrated_sculk_sensor", "chiseled_bookshelf": "chiseled_bookshelf",
    "suspicious_sand": "brushable_block", "suspicious_gravel": "brushable_block",
    "decorated_pot": "decorated_pot", "crafter": "crafter", "trial_spawner": "trial_spawner", "vault": "vault",
    "creaking_heart": "creaking_heart", "test_block": "test_block", "test_instance_block": "test_instance_block",
    "trapped_chest": "trapped_chest", "ender_chest": "ender_chest", "piston_head": None,
}
_ENTITY_SUFFIX = (
    ("chest", "chest"), ("hanging_sign", "hanging_sign"), ("_sign", "sign"), ("_banner", "banner"),
    ("_bed", "bed"), ("_skull", "skull"), ("_head", "skull"), ("shulker_box", "shulker_box"),
    ("_shelf", "shelf"), ("copper_golem_statue", "copper_golem_statue"), ("campfire", "campfire"),
    ("command_block", "command_block"),
)


def block_entity_id(name: str) -> str | None:
    """The block entity id ("minecraft:skull") a vanilla block keeps, or None."""
    namespace, _, short = name.rpartition(":")
    if namespace not in ("", "minecraft"):
        return None
    if short in _ENTITY_EXACT:
        found = _ENTITY_EXACT[short]
    else:
        found = next((entity for end, entity in _ENTITY_SUFFIX if short.endswith(end)), None)
    return None if found is None else "minecraft:" + found


_UNPACK_PLACES: dict = {}  # bits per value -> (the long, the shift in it) of each of a section's 4096 values


class PaletteContainer:
    """A 4096-entry block-state palette stored with modern non-spanning longs."""

    def __init__(self, container: nbtlib.Compound, max_entries: int = 256, indices=None):
        self.container = container
        self.max_entries = max_entries
        self.palette_key = "palette" if "palette" in container else "Palette"
        self.data_key = "data" if self.palette_key == "palette" else "BlockStates"
        if self.palette_key not in container:
            raise ValueError("chunk section has no block-state palette")
        self.palette = container[self.palette_key]
        if not len(self.palette):
            raise ValueError("block-state palette is empty")
        if len(self.palette) > max_entries:
            raise NotImplementedError("global block-state palettes are not supported yet")
        self.bits = max(4, (len(self.palette) - 1).bit_length())
        self.values_per_long = 64 // self.bits
        self.mask = (1 << self.bits) - 1
        self.indices = self._unpack() if indices is None else np.asarray(indices, dtype=np.uint16)
        self._dirty = False

    @classmethod
    def from_indices(cls, container: nbtlib.Compound, indices, max_entries: int = 256):
        """A container for palette indices already known (older formats)."""
        return cls(container, max_entries, indices)

    def _unpack(self) -> np.ndarray:
        """Palette indices as a uint16 array in [y][z][x] order. Kept as numpy
        (not a list) so renderers can use it without a 4096-element copy."""
        if len(self.palette) == 1 and self.data_key not in self.container:
            return np.zeros(4096, dtype=np.uint16)
        data = self.container.get(self.data_key)
        if data is None:
            raise ValueError("block-state data is missing for a multi-entry palette")
        expected = math.ceil(4096 / self.values_per_long)
        if len(data) < expected:
            raise ValueError(f"block-state long array is short ({len(data)} < {expected})")
        words = np.asarray(data, dtype=np.uint64)
        where = _UNPACK_PLACES.get(self.bits)
        if where is None:  # (the same for every section with as many bits: worked out once)
            indices = np.arange(4096, dtype=np.uint32)
            where = _UNPACK_PLACES[self.bits] = (indices // self.values_per_long,
                                                 (indices % self.values_per_long) * self.bits)
        word_indices, shifts = where
        values = ((words[word_indices] >> shifts) & self.mask).astype(np.uint16)
        if np.any(values >= len(self.palette)):
            raise ValueError("block-state palette contains an invalid index")
        return values

    def state_at(self, index: int) -> BlockState:
        return BlockState.from_tag(self.palette[int(self.indices[index])])

    def set_state(self, index: int, state: BlockState) -> None:
        target = state.to_tag()
        target_state = BlockState.from_tag(target)
        palette_index = next(
            (i for i, existing in enumerate(self.palette)
             if BlockState.from_tag(existing) == target_state),
            None,
        )
        if palette_index is None:
            if len(self.palette) >= self.max_entries:
                raise NotImplementedError("local palette is full; global palette encoding is not supported")
            self.palette.append(target)
            palette_index = len(self.palette) - 1
            new_bits = max(4, (len(self.palette) - 1).bit_length())
            if new_bits != self.bits:
                self.bits = new_bits
                self.values_per_long = 64 // self.bits
                self.mask = (1 << self.bits) - 1
        self.indices[index] = palette_index
        self._dirty = True

    def flush(self) -> None:
        if self._dirty:
            self._repack()
            self._dirty = False

    def _repack(self) -> None:
        # Non-spanning packing: values_per_long entries per long, low bits first.
        word_count = math.ceil(4096 / self.values_per_long)
        padded = np.zeros(word_count * self.values_per_long, dtype=np.uint64)
        padded[:4096] = self.indices
        shifts = np.arange(self.values_per_long, dtype=np.uint64) * np.uint64(self.bits)
        # The shifted fields never overlap, so a sum is the bitwise OR.
        words = (padded.reshape(word_count, self.values_per_long) << shifts).sum(
            axis=1, dtype=np.uint64)
        self.container[self.data_key] = nbtlib.LongArray(words.view(np.int64).tolist())
        self.palette = self.container[self.palette_key]


class BiomePaletteContainer:
    """The 64 biome samples stored for one 16x16x16 chunk section."""

    def __init__(self, container: nbtlib.Compound):
        self.palette = container.get("palette", container.get("Palette", ()))
        self.data = container.get("data", container.get("BlockStates"))
        self.bits = max(1, (len(self.palette) - 1).bit_length())
        self.values_per_long = 64 // self.bits
        self.mask = (1 << self.bits) - 1

    def state_at(self, index: int) -> str:
        if not self.palette:
            return "minecraft:plains"
        if len(self.palette) == 1 or self.data is None:
            return str(self.palette[0])
        if index // self.values_per_long >= len(self.data):
            return str(self.palette[0])
        word = int(self.data[index // self.values_per_long]) & 0xFFFFFFFFFFFFFFFF
        palette_index = (word >> ((index % self.values_per_long) * self.bits)) & self.mask
        if palette_index >= len(self.palette):
            return str(self.palette[0])
        return str(self.palette[palette_index])


class JavaChunk:
    """A modern Java chunk NBT with access to 1.18+ section block palettes."""

    def __init__(self, root: nbtlib.File, region, local_x: int, local_z: int, codec=None):
        self.root = root
        self.region = region
        self.local_x = local_x
        self.local_z = local_z
        self.chunk_x = region.region_x * 32 + local_x
        self.chunk_z = region.region_z * 32 + local_z
        # Older worlds (legacy_chunks): self.root is a 1.18-shaped view of
        # the chunk; raw_root is the chunk as stored, rewritten on save.
        self.codec = codec
        self.palette_limit = 256
        self._palette_cache = {}
        self._biome_palette_cache = {}
        if codec is not None:
            codec.load(self, root)
        self.chunk_tag = self.root.get("Level", self.root)
        self.sections_key = "sections" if "sections" in self.chunk_tag else "Sections"
        self.sections = self.chunk_tag.get(self.sections_key)
        if self.sections is None:
            self.sections = nbtlib.List[nbtlib.Compound]()
            self.chunk_tag[self.sections_key] = self.sections
        self._sections_by_y = {int(section["Y"]): section for section in self.sections if "Y" in section}
        self.dirty = False

    def _section_allowed(self, section_y: int) -> bool:
        """Older worlds hold y 0..255 only."""
        codec = self.codec
        return codec is None or codec.min_section <= section_y <= codec.max_section

    @staticmethod
    def _block_index(local_x: int, y_in_section: int, local_z: int) -> int:
        return (y_in_section << 8) | (local_z << 4) | local_x

    def get_block(self, local_x: int, y: int, local_z: int) -> BlockState:
        if not (0 <= local_x < 16 and 0 <= local_z < 16):
            raise ValueError("local x/z must be in the range 0..15")
        section_y, y_in_section = divmod(int(y), 16)
        section = self._sections_by_y.get(section_y)
        if section is None:
            return BlockState.from_tag(AIR)
        container = section.get("block_states", section.get("BlockStates"))
        if container is None:
            return BlockState.from_tag(AIR)
        palette = self._palette_cache.get(section_y)
        if palette is None:
            palette = self._palette_cache[section_y] = PaletteContainer(container, self.palette_limit)
        index = self._block_index(local_x, y_in_section, local_z)
        return palette.state_at(index)

    def get_biome(self, local_x: int, y: int, local_z: int) -> str:
        if not (0 <= local_x < 16 and 0 <= local_z < 16):
            raise ValueError("local x/z must be in the range 0..15")
        section_y, y_in_section = divmod(int(y), 16)
        section = self._sections_by_y.get(section_y)
        if section is None:
            return "minecraft:plains"
        biome_tag = section.get("biomes")
        if biome_tag is None:
            return "minecraft:plains"
        palette = self._biome_palette_cache.get(section_y)
        if palette is None:
            palette = self._biome_palette_cache[section_y] = BiomePaletteContainer(biome_tag)
        index = ((y_in_section // 4) << 4) | ((local_z // 4) << 2) | (local_x // 4)
        return palette.state_at(index)

    def read_biomes(self, section_y: int):
        """The section's 64 biome cells ([y][z][x], 4x4x4) as names, or None
        when the section is not stored."""
        section = self._sections_by_y.get(section_y)
        if section is None or section.get("biomes") is None:
            return None
        palette = BiomePaletteContainer(section["biomes"])
        return [palette.state_at(i) for i in range(64)]

    def write_biomes(self, section_y: int, cells) -> None:
        """Store 64 biome names ([y][z][x] cells) for a section, creating it
        if needed; the palette is packed the way the game writes it."""
        if not self._section_allowed(section_y):
            return
        section = self._sections_by_y.get(section_y)
        if section is None:
            section = self._new_section(section_y)
        names = []
        for name in cells:
            if name not in names:
                names.append(name)
        biomes = nbtlib.Compound({"palette": nbtlib.List[nbtlib.String]([nbtlib.String(n) for n in names])})
        if len(names) > 1:
            bits = (len(names) - 1).bit_length()
            per_long = 64 // bits
            words = [0] * math.ceil(64 / per_long)
            for i, name in enumerate(cells):
                words[i // per_long] |= names.index(name) << ((i % per_long) * bits)
            biomes["data"] = nbtlib.LongArray([w - (1 << 64) if w >= 1 << 63 else w for w in words])
        section["biomes"] = biomes
        self._biome_palette_cache.pop(section_y, None)
        self.dirty = True

    def set_block(self, local_x: int, y: int, local_z: int, state: BlockState) -> None:
        if not (0 <= local_x < 16 and 0 <= local_z < 16):
            raise ValueError("local x/z must be in the range 0..15")
        section_y, y_in_section = divmod(int(y), 16)
        if not self._section_allowed(section_y):
            return
        section = self._sections_by_y.get(section_y)
        if section is None:
            section = self._new_section(section_y)
        container = section.get("block_states", section.get("BlockStates"))
        if container is None:
            container = nbtlib.Compound({"palette": nbtlib.List[nbtlib.Compound]([copy.deepcopy(AIR)])})
            section["block_states"] = container
        palette = self._palette_cache.get(section_y)
        if palette is None:
            palette = self._palette_cache[section_y] = PaletteContainer(container, self.palette_limit)
        index = self._block_index(local_x, y_in_section, local_z)
        palette.set_state(index, as_placed(state))
        self.dirty = True

    def prune_block_entities(self) -> int:
        """Drop chest/sign/spawner data left where its block is now air or a
        fluid (deleted or replaced). Done when saving to disk, so undo before
        that still brings the block back with its contents."""
        entities = self.chunk_tag.get("block_entities")
        if not entities:
            return 0
        empty = ("minecraft:air", "minecraft:cave_air", "minecraft:void_air",
                 "minecraft:water", "minecraft:lava")
        keep = []
        for entity in entities:
            x, y, z = (int(entity.get(axis, 0)) for axis in ("x", "y", "z"))
            local_x, local_z = x - self.chunk_x * 16, z - self.chunk_z * 16
            if (0 <= local_x < 16 and 0 <= local_z < 16
                    and self.get_block(local_x, y, local_z).name in empty):
                continue
            keep.append(entity)
        removed = len(entities) - len(keep)
        if removed:
            entities[:] = keep
            self.dirty = True
        return removed

    def complete_block_entities(self) -> int:
        """Give each block that needs a block entity (a head, chest, bed,
        sign...) and has none an empty one, as placing it in the game does;
        one left from another kind of block is replaced. Done when saving a
        1.18+ chunk; others are kept as they are."""
        wanted = {}
        for section_y, section in self._sections_by_y.items():
            container = section.get("block_states", section.get("BlockStates"))
            if container is None:
                continue
            palette = self._palette_cache.get(section_y)
            if palette is None:
                palette = self._palette_cache[section_y] = PaletteContainer(container, self.palette_limit)
            ids = {i: block_entity_id(str(tag.get("Name", ""))) for i, tag in enumerate(palette.palette)}
            ids = {i: entity for i, entity in ids.items() if entity}
            if not ids:
                continue
            where = np.nonzero(np.isin(palette.indices, list(ids)))[0]
            for k in where.tolist():
                pos = (self.chunk_x * 16 + (k & 15), section_y * 16 + (k >> 8), self.chunk_z * 16 + ((k >> 4) & 15))
                wanted[pos] = ids[int(palette.indices[k])]
        if not wanted:
            return 0
        # A list of compounds (an empty one may be stored as a list of End).
        entities = nbtlib.List[nbtlib.Compound](list(self.chunk_tag.get("block_entities") or ()))
        at = {}
        for n, entity in enumerate(entities):
            try:
                at[(int(entity["x"]), int(entity["y"]), int(entity["z"]))] = n
            except (KeyError, ValueError, TypeError):
                continue
        changed = 0
        for pos, entity_id in wanted.items():
            n = at.get(pos)
            if n is not None:
                old_id = str(entities[n].get("id", ""))
                if ("minecraft:" + old_id if ":" not in old_id else old_id) == entity_id:
                    continue
            entity = nbtlib.Compound({"id": nbtlib.String(entity_id), "x": nbtlib.Int(pos[0]),
                                      "y": nbtlib.Int(pos[1]), "z": nbtlib.Int(pos[2]),
                                      "keepPacked": nbtlib.Byte(0)})
            if n is None:
                entities.append(entity)
            else:
                entities[n] = entity
            changed += 1
        if changed:
            self.chunk_tag["block_entities"] = entities
            self.dirty = True
        return changed

    def _section_palette(self, section_y: int, create: bool = False):
        section = self._sections_by_y.get(section_y)
        if section is None:
            if not create or not self._section_allowed(section_y):
                return None
            section = self._new_section(section_y)
        container = section.get("block_states", section.get("BlockStates"))
        if container is None:
            if not create:
                return None
            container = nbtlib.Compound({"palette": nbtlib.List[nbtlib.Compound]([copy.deepcopy(AIR)])})
            section["block_states"] = container
        palette = self._palette_cache.get(section_y)
        if palette is None:
            palette = self._palette_cache[section_y] = PaletteContainer(container, self.palette_limit)
        return palette

    def read_section(self, section_y: int):
        """(indices, states) of one 16-block section, or None when it is not
        stored (all air). indices is a (16, 16, 16) [y][z][x] view into the
        section's palette ``states``; unsaved edits are included."""
        palette = self._section_palette(section_y)
        if palette is None:
            return None
        return palette.indices.reshape(16, 16, 16), [BlockState.from_tag(tag) for tag in palette.palette]

    def write_section(self, section_y: int, mask: np.ndarray, ids: np.ndarray, states):
        """Bulk set: where ``mask`` (16, 16, 16 bools, [y][z][x]) is True the
        block becomes ``states[ids[...]]``. Returns (flat indices changed,
        old palette indices, new palette indices, section states) so callers
        can record undo."""
        palette = self._section_palette(section_y, create=True)
        if palette is None:  # outside an older world's 0..255
            empty = np.zeros(0, dtype=np.int64)
            return empty, empty.astype(np.uint16), empty.astype(np.uint16), [BlockState.from_tag(AIR)]
        flat_mask = mask.reshape(-1)
        wanted = ids.reshape(-1)[flat_mask].astype(np.int64)
        section_states = [BlockState.from_tag(tag) for tag in palette.palette]
        existing = {}
        for index, state in enumerate(section_states):
            existing.setdefault(state, index)
        used = np.unique(wanted)
        mapping = np.zeros(int(used.max()) + 1 if used.size else 1, dtype=np.uint16)
        original_length = len(palette.palette)
        for global_id in used.tolist():
            state = as_placed(states[global_id])
            index = existing.get(state)
            if index is None:
                if len(palette.palette) >= self.palette_limit:
                    # Leave the section exactly as it was.
                    while len(palette.palette) > original_length:
                        palette.palette.pop()
                    raise NotImplementedError(
                        f"a chunk section would need more than {self.palette_limit} block states")
                palette.palette.append(state.to_tag())
                section_states.append(state)
                index = existing[state] = len(section_states) - 1
            mapping[global_id] = index
        bits = max(4, (len(palette.palette) - 1).bit_length())
        if bits != palette.bits:
            palette.bits = bits
            palette.values_per_long = 64 // bits
            palette.mask = (1 << bits) - 1
        positions = np.nonzero(flat_mask)[0]
        new_indices = mapping[wanted] if wanted.size else np.zeros(0, dtype=np.uint16)
        old_indices = palette.indices[positions]
        changed = old_indices != new_indices
        positions = positions[changed]
        if positions.size:
            palette.indices[positions] = new_indices[changed]
            palette._dirty = True
            self.dirty = True
        return positions, old_indices[changed], new_indices[changed], section_states

    def _new_section(self, section_y: int):
        section = nbtlib.Compound({
            "Y": nbtlib.Byte(section_y),
            "block_states": nbtlib.Compound({
                "palette": nbtlib.List[nbtlib.Compound]([copy.deepcopy(AIR)])
            }),
        })
        neighbor = min(self._sections_by_y, key=lambda y: abs(y - section_y), default=None)
        if neighbor is not None:
            neighbor_biomes = self._sections_by_y[neighbor].get("biomes")
            if neighbor_biomes is not None:
                section["biomes"] = copy.deepcopy(neighbor_biomes)
        else:
            section["biomes"] = nbtlib.Compound({
                "palette": nbtlib.List[nbtlib.String]([nbtlib.String("minecraft:plains")])
            })
        self.sections.append(section)
        self._sections_by_y[section_y] = section
        self._palette_cache.pop(section_y, None)
        self._biome_palette_cache.pop(section_y, None)
        return section

    def invalidate_light(self) -> None:
        """Make Minecraft rebuild this chunk's light and height maps on load.

        Stored SkyLight/BlockLight no longer match edited blocks (removing a
        hill would leave its inside dark). With isLightOn = 0 the game treats
        the light as not computed and relights the chunk; height maps that
        are missing are recalculated from the blocks.
        """
        self.chunk_tag["isLightOn"] = nbtlib.Byte(0)
        for section in self.sections:
            section.pop("SkyLight", None)
            section.pop("BlockLight", None)
        self.chunk_tag.pop("Heightmaps", None)
        self.dirty = True

    def save(self) -> None:
        if not self.dirty:
            return
        if self.codec is not None:
            # Light is the codec's (isLightOn = 0, or lighting.relight).
            for palette in self._palette_cache.values():
                palette.flush()
            self.region.set_chunk(self.local_x, self.local_z, self.codec.save(self))
        else:
            self.invalidate_light()
            for palette in self._palette_cache.values():
                palette.flush()
            self.region.set_chunk(self.local_x, self.local_z, self.root)
        # World.open_chunk keeps a cached copy only while it matches the
        # region's record; this object now is that record.
        self._record = self.region.records.get(self.region.chunk_index(self.local_x, self.local_z))
        self.dirty = False
