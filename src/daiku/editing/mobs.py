"""Filters for the mobs in the selection, after MCEdit's stock filters
(ChangeMobs, Invincible, AddPotionEffect, BanSlimes). They rewrite entity
chunks the way Delete Entities does, so undo and saving work the same.
"""
from __future__ import annotations

import zlib

import nbtlib

from daiku.world.entities import EntityChanges, _in_box, _tag_bytes, positions_in_nbt
from daiku.world.region import RegionFormatError

ACTIVE_EFFECTS_VERSION = 3578  # 1.20.2: "active_effects" with string ids

EFFECTS = ("speed", "slowness", "haste", "mining_fatigue", "strength", "instant_health", "instant_damage",
           "jump_boost", "nausea", "regeneration", "resistance", "fire_resistance", "water_breathing",
           "invisibility", "blindness", "night_vision", "hunger", "weakness", "poison", "wither",
           "health_boost", "absorption", "saturation", "glowing", "levitation", "luck", "unluck",
           "slow_falling", "conduit_power", "dolphins_grace", "bad_omen", "hero_of_the_village", "darkness",
           "wind_charged", "weaving", "oozing", "infested")

# Mobs for "Change to" (the spawn eggs of 1.21); the catalog adds any others it finds.
MOBS = ("allay", "armadillo", "axolotl", "bat", "bee", "blaze", "bogged", "breeze", "camel", "cat",
        "cave_spider", "chicken", "cod", "copper_golem", "cow", "creaking", "creeper", "dolphin", "donkey",
        "drowned", "elder_guardian", "ender_dragon", "enderman", "endermite", "evoker", "fox", "frog", "ghast",
        "glow_squid", "goat", "guardian", "happy_ghast", "hoglin", "horse", "husk", "iron_golem", "llama",
        "magma_cube", "mooshroom", "mule", "ocelot", "panda", "parrot", "phantom", "pig", "piglin",
        "piglin_brute", "pillager", "polar_bear", "pufferfish", "rabbit", "ravager", "salmon", "sheep",
        "shulker", "silverfish", "skeleton", "skeleton_horse", "slime", "sniffer", "snow_golem", "spider",
        "squid", "stray", "strider", "tadpole", "trader_llama", "tropical_fish", "turtle", "vex", "villager",
        "vindicator", "wandering_trader", "warden", "witch", "wither", "wither_skeleton", "wolf", "zoglin",
        "zombie", "zombie_horse", "zombie_villager", "zombified_piglin")


# Older worlds: (DataVersion the mob came in, mobs). 1.8 and older have no
# DataVersion; they count as 99 (1.8), 50 (1.7) or 0 (1.6).
_MOB_SINCE = (
    (99, ("endermite", "guardian", "rabbit")), (169, ("shulker",)), (510, ("polar_bear", "husk", "stray")),
    (819, ("llama", "vex", "vindicator", "evoker", "donkey", "mule", "skeleton_horse", "zombie_horse",
           "zombie_villager", "wither_skeleton", "elder_guardian")),
    (1139, ("parrot", "illusioner")),
    (1451, ("cod", "salmon", "pufferfish", "tropical_fish", "dolphin", "turtle", "phantom", "drowned")),
    (1952, ("cat", "fox", "panda", "pillager", "ravager", "trader_llama", "wandering_trader")),
    (2225, ("bee",)), (2566, ("hoglin", "piglin", "strider", "zoglin")), (2578, ("piglin_brute",)),
    (2724, ("axolotl", "glow_squid", "goat")), (3105, ("allay", "frog", "tadpole", "warden")),
    (3463, ("camel", "sniffer")), (3837, ("armadillo", "bogged", "breeze")), (4080, ("creaking",)),
    (4435, ("happy_ghast",)), (4554, ("copper_golem",)),
)
_MOB_ADDED = {mob: since for since, names in _MOB_SINCE for mob in names}
# Names 1.11 - 1.12 used (and zombie_pigman until 1.16).
_OLD_NAMES = (("zombified_piglin", "zombie_pigman", 2566), ("snow_golem", "snowman", 1451),
              ("iron_golem", "villager_golem", 1451), ("evoker", "evocation_illager", 1451),
              ("vindicator", "vindication_illager", 1451), ("illusioner", "illusion_illager", 1451))


def version_key(world) -> int:
    """A world's DataVersion; 1.8 and older counted as 99 / 50 / 0."""
    data_version = int(getattr(world, "data_version", 0) or 0)
    if data_version:
        return data_version
    release = getattr(getattr(world, "codec", None), "release", None) or (1, 7)
    return {(1, 8): 99, (1, 7): 50}.get(tuple(release), 0)


def world_mobs(key: int) -> list[str]:
    """Today's ids ("minecraft:cow") of the mobs a world of this version has."""
    return [f"minecraft:{m}" for m in MOBS if _MOB_ADDED.get(m, 0) <= key]


def world_mob_id(mob: str, key: int) -> str:
    """Today's mob id as the world writes it ("Cow" before 1.11)."""
    plain = today = mob.split(":", 1)[-1]
    for new, old, until in _OLD_NAMES:
        if plain == new and key < until:
            plain = old
    if key >= 819:
        return "minecraft:" + plain
    from daiku.formats.legacy_entities import OLD_ENTITY_IDS
    for old, new in OLD_ENTITY_IDS.items():  # "PigZombie" is today's zombified_piglin
        if new in (today, plain) and old[:1].isupper():
            return old
    return "".join(part.title() for part in plain.split("_"))


def is_mob(entity) -> bool:
    """Living entities (they have health); not items, arrows, boats, frames."""
    return "Health" in entity and str(entity.get("id", "")) not in (
        "minecraft:player", "minecraft:armor_stand", "ArmorStand")


def entity_counts(world, dimension, low, high, mobs_only=True) -> dict:
    """{entity id: how many} inside the box."""
    counts = {}
    for entity in _entities_in_box(world, dimension, low, high):
        if mobs_only and not is_mob(entity):
            continue
        name = str(entity.get("id", "?"))
        counts[name] = counts.get(name, 0) + 1
    return counts


def _entities_in_box(world, dimension, low, high):
    for chunk_x in range(low[0] >> 4, (high[0] >> 4) + 1):
        for chunk_z in range(low[2] >> 4, (high[2] >> 4) + 1):
            try:
                tag = world.read_entity_chunk(chunk_x, chunk_z, dimension)
            except (OSError, RegionFormatError):
                continue
            for entity in (tag or {}).get("Entities") or ():
                if _in_box(entity.get("Pos", ()), low, high):
                    yield entity


def edit_entities_in_box(world, dimension, low, high, edit) -> tuple[EntityChanges, dict, int]:
    """Run edit(entity) on every entity in the box: it changes the entity in
    place and returns True, returns "remove" to delete it, or False. Returns
    the undo record, {(chunk_x, chunk_z): positions} for the display, and
    the number of entities changed or removed."""
    changes = EntityChanges(dimension)
    shown = {}
    total = 0
    for chunk_x in range(low[0] >> 4, (high[0] >> 4) + 1):
        for chunk_z in range(low[2] >> 4, (high[2] >> 4) + 1):
            try:
                tag = world.read_entity_chunk(chunk_x, chunk_z, dimension)
            except (OSError, RegionFormatError):
                continue
            if tag is None or not tag.get("Entities"):
                continue
            before = _tag_bytes(tag)
            kept, edited, removed = [], 0, 0
            for entity in tag["Entities"]:
                result = edit(entity) if _in_box(entity.get("Pos", ()), low, high) else False
                if result == "remove":
                    removed += 1
                    continue
                if result:
                    edited += 1
                kept.append(entity)
            if not (edited or removed):
                continue
            tag["Entities"] = nbtlib.List[nbtlib.Compound](kept)
            after = _tag_bytes(tag)
            if after == before:
                continue
            world.write_entity_chunk(chunk_x, chunk_z, tag, dimension)
            changes.chunks.append((chunk_x, chunk_z, zlib.compress(before, 1), zlib.compress(after, 1)))
            changes.changed += edited
            changes.removed += removed
            total += edited + removed
            shown[(chunk_x, chunk_z)] = positions_in_nbt(after)
    return changes, shown, total


def _matches(entity, mob_type):
    if not is_mob(entity):
        return False
    return mob_type in (None, "", "any") or str(entity.get("id")) == mob_type


def change_type(mob_type, new_type):
    """MCEdit's ChangeMobs: the mobs (of one type, or all) become new_type."""
    def edit(entity):
        if not _matches(entity, mob_type) or str(entity.get("id")) == new_type:
            return False
        entity["id"] = nbtlib.String(new_type)
        return True
    return edit


def set_flag(mob_type, key, on=True):
    """Invulnerable, PersistenceRequired, NoAI, Silent, NoGravity... as a byte."""
    def edit(entity):
        if not _matches(entity, mob_type):
            return False
        value = nbtlib.Byte(1 if on else 0)
        if key in entity and int(entity[key]) == int(value):
            return False
        entity[key] = value
        return True
    return edit


def add_effect(mob_type, effect, amplifier=0, seconds=60, data_version=4671, particles=True):
    """MCEdit's AddPotionEffect; seconds -1 lasts forever."""
    if data_version < ACTIVE_EFFECTS_VERSION:
        raise ValueError("this world is older than 1.20.2; potion effects are not supported for it")
    effect_id = effect if ":" in effect else f"minecraft:{effect}"

    def edit(entity):
        if not _matches(entity, mob_type):
            return False
        effects = [e for e in (entity.get("active_effects") or ()) if str(e.get("id")) != effect_id]
        effects.append(nbtlib.Compound({
            "id": nbtlib.String(effect_id),
            "amplifier": nbtlib.Byte(max(0, min(255, int(amplifier))) - (256 if amplifier > 127 else 0)),
            "duration": nbtlib.Int(-1 if seconds < 0 else int(seconds * 20)),
            "show_particles": nbtlib.Byte(1 if particles else 0),
            "show_icon": nbtlib.Byte(1),
            "ambient": nbtlib.Byte(0)}))
        entity["active_effects"] = nbtlib.List[nbtlib.Compound](effects)
        return True
    return edit


def remove_type(mob_type):
    """MCEdit's BanSlimes, for any type: remove those mobs."""
    return lambda entity: "remove" if _matches(entity, mob_type) else False
