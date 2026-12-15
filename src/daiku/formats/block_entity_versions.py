"""Block entities (chest contents, sign text, banners, heads, spawners...)
between Minecraft versions.

A copy from an older world brings them to today's format (1.21.11), the
format the editor works in; a paste into an older world writes that world's
format. Each copied tag also keeps the tag as it was ("original" below), so a
copy and paste between worlds of the same version writes it back unchanged.

Versions are "keys": the DataVersion, or for 1.8 and older (no DataVersion)
99 = 1.8, 50 = 1.7, 0 = 1.6, as editing.mobs.version_key counts them.
"""
from __future__ import annotations

import copy
import json
import re
import uuid

import nbtlib

from daiku.formats.legacy_entities import (BANNER_PATTERNS, COLORS, EFFECTS, ITEM_RENAMES,
                                            OLD_BLOCK_ENTITY_IDS, convert_block_entity, entity_id,
                                            text_component)
from daiku.formats.legacy_ids import (POT_DATA_16, RENAMES, flattening_table, item_tables,
                                       legacy_block_names)
from daiku.world.chunk import BlockState

CURRENT = 4671        # 1.21.11, the format the editor works in
FLATTENING = 1451     # 1.13
NEW_IDS = 819         # 1.11: "minecraft:chest" (before: "Chest")
INT_UUIDS = 2566      # 1.16: UUIDs as four ints
SPAWN_ENTITY = 2860   # 1.18: SpawnData {entity: {...}}
SIGN_SIDES = 3463     # 1.20: front_text / back_text
EFFECT_NAMES = 3578   # 1.20.2: beacon effects by name
COMPONENTS = 3837     # 1.20.5: item components, banner "patterns", head "profile"
TEXT_NBT = 4325       # 1.21.5: text as NBT, not JSON strings; enchantments a plain map

ORIGINAL = "mcedit_next:original"  # the copied tag as it was, and its version

# Pre-1.13 enchantment numbers.
ENCHANTMENTS = {
    0: "protection", 1: "fire_protection", 2: "feather_falling", 3: "blast_protection",
    4: "projectile_protection", 5: "respiration", 6: "aqua_affinity", 7: "thorns", 8: "depth_strider",
    9: "frost_walker", 10: "binding_curse", 16: "sharpness", 17: "smite", 18: "bane_of_arthropods",
    19: "knockback", 20: "fire_aspect", 21: "looting", 22: "sweeping_edge", 32: "efficiency",
    33: "silk_touch", 34: "unbreaking", 35: "fortune", 48: "power", 49: "punch", 50: "flame",
    51: "infinity", 61: "luck_of_the_sea", 62: "lure", 70: "mending", 71: "vanishing_curse",
}
_ENCHANTMENT_NUMBERS = {name: number for number, name in ENCHANTMENTS.items()}
# Item names renamed since the flattening: (today's, older, first DataVersion with today's).
_ITEM_NAMES = (
    ("minecraft:short_grass", "minecraft:grass", 3698), ("minecraft:dirt_path", "minecraft:grass_path", 2700),
    ("minecraft:oak_sign", "minecraft:sign", 1952), ("minecraft:smooth_stone_slab", "minecraft:stone_slab", 1952),
    ("minecraft:iron_chain", "minecraft:chain", 4554), ("minecraft:turtle_scute", "minecraft:scute", 3837),
    ("minecraft:green_dye", "minecraft:cactus_green", 1952), ("minecraft:red_dye", "minecraft:rose_red", 1952),
    ("minecraft:yellow_dye", "minecraft:dandelion_yellow", 1952),
    ("minecraft:zombified_piglin_spawn_egg", "minecraft:zombie_pigman_spawn_egg", 2566),
)
# Numeric item ids (not blocks) newer than 1.6.
_ITEM_SINCE = {422: (1, 7)}
for _id in list(range(409, 417)) + list(range(423, 426)) + list(range(427, 432)):
    _ITEM_SINCE[_id] = (1, 8)
for _id in [426] + list(range(432, 449)):
    _ITEM_SINCE[_id] = (1, 9)
for _id in range(449, 453):
    _ITEM_SINCE[_id] = (1, 11)
_ITEM_SINCE[453] = (1, 12)
_SKULL_TYPES = ("skeleton", "wither_skeleton", "zombie", "player", "creeper", "dragon")


def release_of_key(key: int, release=None):
    if release:
        return tuple(release)
    for limit, value in ((1139, (1, 12)), (819, (1, 11)), (510, (1, 10)), (169, (1, 9)), (99, (1, 8)),
                         (50, (1, 7))):
        if key >= limit:
            return value
    return (1, 6)


def chunk_format(chunk) -> tuple[int, tuple | None]:
    """(version key, release) of the block entities a chunk stores."""
    codec = getattr(chunk, "codec", None)
    if codec is None:
        return int(chunk.root.get("DataVersion", CURRENT) or CURRENT), None
    release = getattr(codec, "release", None)
    key = int(codec.data_version or 0)
    if not key and release:
        key = {(1, 8): 99, (1, 7): 50}.get(tuple(release), 0)
    if key < FLATTENING:
        release = release_of_key(key, release)
    return key, (tuple(release) if release else None)


# ---- Text ----

def _nbt_to_json(value):
    if isinstance(value, nbtlib.String):
        return str(value)
    if isinstance(value, nbtlib.Byte):
        return bool(int(value))
    if isinstance(value, (nbtlib.Short, nbtlib.Int, nbtlib.Long)):
        return int(value)
    if isinstance(value, (nbtlib.Float, nbtlib.Double)):
        return float(value)
    if isinstance(value, nbtlib.Compound):
        return {k: _nbt_to_json(v) for k, v in value.items()}
    if isinstance(value, (nbtlib.List, list)):
        return [_nbt_to_json(v) for v in value]
    return str(value)


def text_json(value) -> nbtlib.String:
    """A 1.21.5+ NBT text component as an older JSON string."""
    return nbtlib.String(json.dumps(_nbt_to_json(value), ensure_ascii=False))


def text_plain(value) -> str:
    """Only the words of a text component (1.12 names, 1.7 signs)."""
    if isinstance(value, (str, nbtlib.String)):
        return str(value)
    if isinstance(value, nbtlib.Compound):
        out = str(value.get("text", value.get("translate", "")))
        return out + "".join(text_plain(v) for v in value.get("extra") or ())
    if isinstance(value, (nbtlib.List, list)):
        return "".join(text_plain(v) for v in value)
    return str(value)


def _text_in(value, key):
    """An older stored text as today's: JSON before 1.21.5 (plain before 1.13 names)."""
    if key >= TEXT_NBT or not isinstance(value, (str, nbtlib.String)):
        return value
    return text_component(value)


def _text_out(value, key, plain=False):
    if plain:
        return nbtlib.String(text_plain(value))
    if key >= TEXT_NBT:
        return value
    return text_json(value)


# ---- Items ----

def _name_up(name: str) -> str:
    name = name if ":" in name else "minecraft:" + name
    for new, old, _since in _ITEM_NAMES:
        if name == old:
            name = new
    return ITEM_RENAMES.get(name, RENAMES.get(name, name))


def _name_down(name: str, key: int) -> str:
    for new, old, since in reversed(_ITEM_NAMES):
        if name == new and key < since:
            name = old
    return name


def _enchantments_in(old, numeric: bool):
    levels = {}
    for entry in old or ():
        raw = entry.get("id")
        if raw is None:
            continue
        if numeric or isinstance(raw, (nbtlib.Short, nbtlib.Int)):
            name = ENCHANTMENTS.get(int(raw))
            if name is None:
                continue
            name = "minecraft:" + name
        else:
            name = str(raw) if ":" in str(raw) else "minecraft:" + str(raw)
        levels[name] = nbtlib.Int(int(entry.get("lvl", 1)))
    return nbtlib.Compound(levels) if levels else None


def _enchantments_out(levels, numeric: bool):
    out = []
    for name, level in (levels or {}).items():
        short = str(name).split(":", 1)[-1]
        if numeric:
            number = _ENCHANTMENT_NUMBERS.get(short)
            if number is None:
                continue
            out.append(nbtlib.Compound({"id": nbtlib.Short(number), "lvl": nbtlib.Short(int(level))}))
        else:
            out.append(nbtlib.Compound({"id": nbtlib.String(str(name)), "lvl": nbtlib.Short(int(level))}))
    return nbtlib.List[nbtlib.Compound](out)


def _levels(value):
    """The enchantment map of a components item (1.20.5 - 1.21.4 wrap it in "levels")."""
    if isinstance(value, nbtlib.Compound) and isinstance(value.get("levels"), nbtlib.Compound):
        return value["levels"]
    return value


def upgrade_item(old, key: int):
    """An item stack of an older version as today's, or None (air, unknown)."""
    if not isinstance(old, nbtlib.Compound) or "id" not in old:
        return None
    if key < FLATTENING:
        from daiku.formats.legacy_entities import item_name
        raw_id = old["id"]
        raw_id = int(raw_id) if isinstance(raw_id, (nbtlib.Short, nbtlib.Int, nbtlib.Byte)) else str(raw_id)
        name, damage = item_name(raw_id, int(old.get("Damage", 0)))
    elif "count" in old or "components" in old or key >= COMPONENTS:
        item = copy.deepcopy(old)
        item["id"] = nbtlib.String(_name_up(str(old["id"])))
        components = item.get("components")
        if isinstance(components, nbtlib.Compound) and key < TEXT_NBT:
            for k in ("minecraft:custom_name", "minecraft:item_name"):
                if k in components:
                    components[k] = _text_in(components[k], key)
            if "minecraft:lore" in components:
                components["minecraft:lore"] = _text_list(components["minecraft:lore"], key)
            for k in ("minecraft:enchantments", "minecraft:stored_enchantments"):
                if k in components:
                    components[k] = _levels(components[k])
        if isinstance(components, nbtlib.Compound) and "minecraft:container" in components:
            components["minecraft:container"] = _container_up(components["minecraft:container"], key)
        return item
    else:
        name, damage = _name_up(str(old["id"])), 0
    if not name or name == "minecraft:air":
        return None
    item = nbtlib.Compound({"id": nbtlib.String(name), "count": nbtlib.Int(max(1, int(old.get("Count", 1))))})
    tag = copy.deepcopy(old.get("tag")) if isinstance(old.get("tag"), nbtlib.Compound) else nbtlib.Compound()
    components = {}
    damage = int(tag.pop("Damage", damage) or 0)
    if damage > 0:
        components["minecraft:damage"] = nbtlib.Int(damage)
    display = tag.pop("display", None) or {}
    if "Name" in display:
        components["minecraft:custom_name"] = text_component(display["Name"])
    if display.get("Lore"):
        components["minecraft:lore"] = _text_list(display["Lore"], 0)
    numeric = key < FLATTENING
    for old_key, new_key in (("ench", "minecraft:enchantments"), ("Enchantments", "minecraft:enchantments"),
                             ("StoredEnchantments", "minecraft:stored_enchantments")):
        if old_key in tag:
            levels = _enchantments_in(tag.pop(old_key), numeric)
            if levels is not None:
                components[new_key] = levels
    if tag.pop("Unbreakable", 0):
        components["minecraft:unbreakable"] = nbtlib.Compound()
    block_tag = tag.pop("BlockEntityTag", None)
    if isinstance(block_tag, nbtlib.Compound) and block_tag.get("Items"):
        slots = []
        for entry in block_tag["Items"]:
            inner = upgrade_item(entry, key)
            if inner is not None:
                slots.append(nbtlib.Compound({"slot": nbtlib.Int(int(entry.get("Slot", 0))), "item": inner}))
        if slots:
            components["minecraft:container"] = nbtlib.List[nbtlib.Compound](slots)
    if len(tag) and not numeric:
        components["minecraft:custom_data"] = tag  # what the game keeps of unknown item NBT
    if components:
        item["components"] = nbtlib.Compound(components)
    return item


def _text_list(values, key):
    texts = [text_component(v) if key < TEXT_NBT and isinstance(v, (str, nbtlib.String)) else v
             for v in values or ()]
    if texts and all(isinstance(t, nbtlib.String) for t in texts):
        return nbtlib.List[nbtlib.String](texts)
    return nbtlib.List[nbtlib.Compound]([t if isinstance(t, nbtlib.Compound) else nbtlib.Compound({"text": t})
                                         for t in texts])


def _container_up(slots, key):
    out = []
    for entry in slots or ():
        inner = upgrade_item(entry.get("item"), key)
        if inner is not None:
            out.append(nbtlib.Compound({"slot": nbtlib.Int(int(entry.get("slot", 0))), "item": inner}))
    return nbtlib.List[nbtlib.Compound](out)


_OLD_ITEMS = None


def _old_items():
    """({today's item name: (pre-1.13 name, damage)}, {pre-1.13 name: numeric id})."""
    global _OLD_ITEMS
    if _OLD_ITEMS is None:
        numeric, flattened = item_tables()
        back = {}
        for old, new in sorted(flattened.items(), key=lambda kv: (kv[0].rsplit(".", 1)[0],
                                                                    int(kv[0].rsplit(".", 1)[1]))):
            name, damage = old.rsplit(".", 1)
            back.setdefault(new, (name, int(damage)))
        ids = {name: number for number, name in numeric.items()}
        for name, number in legacy_block_names().items():
            ids.setdefault(name, number)
        _OLD_ITEMS = (back, ids)
    return _OLD_ITEMS


def _legacy_item_name(name: str):
    """(pre-1.13 name, damage) of today's item, or None."""
    back, ids = _old_items()
    for new, old, _since in _ITEM_NAMES:  # back to the 1.13 name the flattening table gives
        if name == new:
            name = old
    found = back.get(name)
    if found is not None:
        return found
    if name in ids:
        return name, 0
    # A block item with no item entry: the block's own id and data.
    raw = _reverse_table().lookup(BlockState(name))
    if raw is not None:
        for old_name, number in legacy_block_names().items():
            if number == raw[0]:
                return old_name, raw[1]
    return None


_REVERSE = None


def _reverse_table():
    global _REVERSE
    if _REVERSE is None:
        from daiku.formats.legacy_ids import ReverseTable
        _REVERSE = ReverseTable(flattening_table())
    return _REVERSE


def _item_available(number: int, damage: int, release) -> bool:
    from daiku.world.legacy_chunks import _available
    if number < 256:
        return _available(number, damage, release)
    return release >= _ITEM_SINCE.get(number, (1, 0))


def downgrade_item(item, key: int, release=None):
    """Today's item stack in an older version's format, or None when that
    version has no such item."""
    if not isinstance(item, nbtlib.Compound) or "id" not in item:
        return None
    if key >= TEXT_NBT:
        return copy.deepcopy(item)
    components = item.get("components") or nbtlib.Compound()
    name = str(item["id"])
    count = int(item.get("count", item.get("Count", 1)))
    if key >= COMPONENTS:
        out = copy.deepcopy(item)
        out["id"] = nbtlib.String(_name_down(name, key))
        comps = out.get("components")
        if isinstance(comps, nbtlib.Compound):
            for k in ("minecraft:custom_name", "minecraft:item_name"):
                if k in comps:
                    comps[k] = text_json(comps[k])
            if "minecraft:lore" in comps:
                comps["minecraft:lore"] = nbtlib.List[nbtlib.String]([text_json(v) for v in comps["minecraft:lore"]])
            for k in ("minecraft:enchantments", "minecraft:stored_enchantments"):
                if k in comps:
                    comps[k] = nbtlib.Compound({"levels": _levels(comps[k])})
            if "minecraft:container" in comps:
                comps["minecraft:container"] = _container_down(comps["minecraft:container"], key, release)
        return out
    numeric = key < FLATTENING
    damage = int(components.get("minecraft:damage", 0))
    if numeric:
        found = _legacy_item_name(name)
        if found is None:
            return None
        old_name, data = found
        damage = damage or data
        number = _old_items()[1].get(old_name)
        release = release_of_key(key, release)
        if number is None or not _item_available(number, damage, release):
            return None
        out = nbtlib.Compound({"id": nbtlib.Short(number) if release <= (1, 7) else nbtlib.String(old_name),
                               "Count": nbtlib.Byte(max(1, min(64, count))), "Damage": nbtlib.Short(damage)})
        tag = nbtlib.Compound()
    else:
        out = nbtlib.Compound({"id": nbtlib.String(_name_down(name, key)),
                               "Count": nbtlib.Byte(max(1, min(127, count)))})
        tag = copy.deepcopy(components.get("minecraft:custom_data")) or nbtlib.Compound()
        if damage:
            tag["Damage"] = nbtlib.Int(damage)
    display = nbtlib.Compound()
    if "minecraft:custom_name" in components:
        display["Name"] = _text_out(components["minecraft:custom_name"], 0, plain=numeric)
    if components.get("minecraft:lore"):
        display["Lore"] = nbtlib.List[nbtlib.String]([_text_out(v, 0, plain=numeric)
                                                      for v in components["minecraft:lore"]])
    if display:
        tag["display"] = display
    for new_key, old_key in (("minecraft:enchantments", "ench" if numeric else "Enchantments"),
                             ("minecraft:stored_enchantments", "StoredEnchantments")):
        if components.get(new_key):
            listed = _enchantments_out(_levels(components[new_key]), numeric)
            if listed:
                tag[old_key] = listed
    if "minecraft:unbreakable" in components:
        tag["Unbreakable"] = nbtlib.Byte(1)
    if components.get("minecraft:container"):
        items = []
        for entry in components["minecraft:container"]:
            inner = downgrade_item(entry.get("item"), key, release)
            if inner is not None:
                inner["Slot"] = nbtlib.Byte(int(entry.get("slot", 0)))
                items.append(inner)
        if items:
            tag["BlockEntityTag"] = nbtlib.Compound({"Items": nbtlib.List[nbtlib.Compound](items)})
    if len(tag):
        out["tag"] = tag
    return out


def _container_down(slots, key, release):
    out = []
    for entry in slots or ():
        inner = downgrade_item(entry.get("item"), key, release)
        if inner is not None:
            out.append(nbtlib.Compound({"slot": nbtlib.Int(int(entry.get("slot", 0))), "item": inner}))
    return nbtlib.List[nbtlib.Compound](out)


def _items_down(items, key, release):
    out = []
    for entry in items or ():
        inner = downgrade_item(entry, key, release)
        if inner is None:
            continue
        if "Slot" in entry:
            inner["Slot"] = nbtlib.Byte(int(entry["Slot"]))
        inner.pop("slot", None)
        out.append(inner)
    return nbtlib.List[nbtlib.Compound](out)


def _items_up(items, key):
    out = []
    for entry in items or ():
        inner = upgrade_item(entry, key)
        if inner is None:
            continue
        if "Slot" in entry:
            inner["Slot"] = nbtlib.Byte(int(entry["Slot"]))
        out.append(inner)
    return nbtlib.List[nbtlib.Compound](out)


# ---- Heads ----

def _uuid_ints(value):
    """A UUID string or int array as four ints."""
    if isinstance(value, nbtlib.IntArray):
        return value
    try:
        number = uuid.UUID(str(value)).int
    except ValueError:
        return None
    parts = [(number >> shift) & 0xFFFFFFFF for shift in (96, 64, 32, 0)]
    return nbtlib.IntArray([p - (1 << 32) if p >= 1 << 31 else p for p in parts])


def _uuid_string(value):
    if isinstance(value, (str, nbtlib.String)):
        return str(value)
    number = 0
    for part in value:
        number = (number << 32) | (int(part) & 0xFFFFFFFF)
    return str(uuid.UUID(int=number))


def _profile_from_owner(owner):
    if not isinstance(owner, nbtlib.Compound):
        return nbtlib.Compound({"name": nbtlib.String(str(owner))}) if str(owner) else None
    profile = nbtlib.Compound()
    if owner.get("Name"):
        profile["name"] = nbtlib.String(str(owner["Name"]))
    if "Id" in owner:
        ints = _uuid_ints(owner["Id"])
        if ints is not None:
            profile["id"] = ints
    textures = (owner.get("Properties") or {}).get("textures") or ()
    props = [nbtlib.Compound({"name": nbtlib.String("textures"), "value": nbtlib.String(str(t.get("Value", ""))),
                              **({"signature": nbtlib.String(str(t["Signature"]))} if "Signature" in t else {})})
             for t in textures]
    if props:
        profile["properties"] = nbtlib.List[nbtlib.Compound](props)
    return profile or None


def _owner_from_profile(profile, key):
    if not isinstance(profile, nbtlib.Compound):
        return None
    owner = nbtlib.Compound()
    if profile.get("name"):
        owner["Name"] = nbtlib.String(str(profile["name"]))
    if "id" in profile:
        owner["Id"] = profile["id"] if key >= INT_UUIDS else nbtlib.String(_uuid_string(profile["id"]))
    textures = [nbtlib.Compound({"Value": nbtlib.String(str(p.get("value", ""))),
                                 **({"Signature": nbtlib.String(str(p["signature"]))} if "signature" in p else {})})
                for p in profile.get("properties") or () if str(p.get("name", "")) == "textures"]
    if textures:
        owner["Properties"] = nbtlib.Compound({"textures": nbtlib.List[nbtlib.Compound](textures)})
    return owner or None


# ---- Block entities ----

def _short_id(tag) -> str:
    short = str(tag.get("id", "")).split(":", 1)[-1]
    return OLD_BLOCK_ENTITY_IDS.get(short, short)


def upgrade(tag, key: int, state: BlockState):
    """(block state, today's block entity tag or None) of a block entity
    stored by an older version at a block of ``state``."""
    if key >= CURRENT:
        return state, tag
    if key < FLATTENING:
        new_state, new = convert_block_entity(tag, state)
        if new is not None:
            for k in ("x", "y", "z"):
                if k in tag:
                    new[k] = nbtlib.Int(int(tag[k]))
            if "Items" in tag:  # the full item conversion (enchantments, lore, shulker contents)
                new["Items"] = _items_up(tag["Items"], key)
            if _short_id(tag) == "skull":
                owner = tag.get("Owner")
                profile = _profile_from_owner(owner) if owner is not None else None
                if profile is not None:
                    new["profile"] = profile
        return new_state, new
    out = copy.deepcopy(tag)
    out.pop("keepPacked", None)
    short = _short_id(tag)
    if "CustomName" in out:
        out["CustomName"] = _text_in(out["CustomName"], key)
    if "Items" in out:
        out["Items"] = _items_up(out["Items"], key)
    for k in ("RecordItem", "Book", "item"):
        if isinstance(out.get(k), nbtlib.Compound):
            inner = upgrade_item(out[k], key)
            if inner is None:
                out.pop(k)
            else:
                out[k] = inner
    if "Text1" in out:
        lines = [text_component(out.pop(f"Text{i}", '""')) for i in range(1, 5)]
        color = nbtlib.String(str(out.pop("Color", "black")))
        glowing = nbtlib.Byte(int(out.pop("GlowingText", 0)))
        out["front_text"] = nbtlib.Compound({"messages": _text_list(lines, CURRENT), "color": color,
                                             "has_glowing_text": glowing})
        out["back_text"] = nbtlib.Compound({"messages": nbtlib.List[nbtlib.String]([nbtlib.String("")] * 4),
                                            "color": nbtlib.String("black"), "has_glowing_text": nbtlib.Byte(0)})
        out["is_waxed"] = nbtlib.Byte(0)
    elif key < TEXT_NBT:
        for side in ("front_text", "back_text"):
            text = out.get(side)
            if isinstance(text, nbtlib.Compound):
                for k in ("messages", "filtered_messages"):
                    if k in text:
                        text[k] = _text_list(text[k], key)
    if "Patterns" in out:
        patterns = []
        for p in out.pop("Patterns") or ():
            code = BANNER_PATTERNS.get(str(p.get("Pattern", "")))
            if code:
                patterns.append(nbtlib.Compound({"pattern": nbtlib.String("minecraft:" + code),
                                                 "color": nbtlib.String(COLORS[int(p.get("Color", 0)) % 16])}))
        if patterns:
            out["patterns"] = nbtlib.List[nbtlib.Compound](patterns)
    for owner_key in ("SkullOwner", "Owner"):
        if owner_key in out:
            profile = _profile_from_owner(out.pop(owner_key))
            if profile is not None:
                out["profile"] = profile
    for old_key, new_key in (("Primary", "primary_effect"), ("Secondary", "secondary_effect")):
        if old_key in out:
            effect = int(out.pop(old_key))
            if 1 <= effect <= len(EFFECTS):
                out[new_key] = nbtlib.String("minecraft:" + EFFECTS[effect - 1])
    if short == "mob_spawner":
        spawn = out.get("SpawnData")
        if isinstance(spawn, nbtlib.Compound) and "entity" not in spawn:
            if "id" in spawn:
                spawn["id"] = nbtlib.String(entity_id(str(spawn["id"])))
            out["SpawnData"] = nbtlib.Compound({"entity": spawn})
        potentials = []
        for p in out.get("SpawnPotentials") or ():
            if "Entity" in p:
                entity = copy.deepcopy(p["Entity"])
                if "id" in entity:
                    entity["id"] = nbtlib.String(entity_id(str(entity["id"])))
                potentials.append(nbtlib.Compound({"weight": nbtlib.Int(int(p.get("Weight", 1))),
                                                   "data": nbtlib.Compound({"entity": entity})}))
            else:
                potentials.append(p)
        if "SpawnPotentials" in out:
            out["SpawnPotentials"] = nbtlib.List[nbtlib.Compound](potentials)
    return state, out


def downgrade(tag, key: int, release=None):
    """Today's block entity tag as an older version stores it, or None when
    that version has no such block entity."""
    if key >= CURRENT:
        return copy.deepcopy(tag)
    short = str(tag.get("id", "")).split(":", 1)[-1]
    if key < FLATTENING:
        return _downgrade_numeric(tag, short, key, release_of_key(key, release))
    out = copy.deepcopy(tag)
    if "CustomName" in out:
        out["CustomName"] = _text_out(out["CustomName"], key)
    if "Items" in out:
        out["Items"] = _items_down(out["Items"], key, release)
    for k in ("RecordItem", "Book", "item"):
        if isinstance(out.get(k), nbtlib.Compound):
            inner = downgrade_item(out[k], key, release)
            if inner is None:
                out.pop(k)
            else:
                out[k] = inner
    if "front_text" in out and key < SIGN_SIDES:
        front = out.pop("front_text")
        out.pop("back_text", None)
        out.pop("is_waxed", None)
        lines = list(front.get("messages") or ())
        for i in range(4):
            out[f"Text{i + 1}"] = text_json(lines[i] if i < len(lines) else nbtlib.String(""))
        out["Color"] = nbtlib.String(str(front.get("color", "black")))
        out["GlowingText"] = nbtlib.Byte(int(front.get("has_glowing_text", 0)))
    elif key < TEXT_NBT:
        for side in ("front_text", "back_text"):
            text = out.get(side)
            if isinstance(text, nbtlib.Compound):
                for k in ("messages", "filtered_messages"):
                    if k in text:
                        text[k] = nbtlib.List[nbtlib.String]([text_json(v) for v in text[k]])
    if key < COMPONENTS:
        if "patterns" in out:
            out["Patterns"] = _patterns_down(out.pop("patterns"), inverted=False)
        if "profile" in out:
            owner = _owner_from_profile(out.pop("profile"), key)
            if owner is not None:
                out["SkullOwner"] = owner
    if key < EFFECT_NAMES:
        for new_key, old_key in (("primary_effect", "Primary"), ("secondary_effect", "Secondary")):
            if new_key in out:
                name = str(out.pop(new_key)).split(":", 1)[-1]
                if name in EFFECTS:
                    out[old_key] = nbtlib.Int(EFFECTS.index(name) + 1)
    if short == "mob_spawner" and key < SPAWN_ENTITY:
        _spawner_down(out, key)
    return out


def _patterns_down(patterns, inverted):
    codes = {v: k for k, v in BANNER_PATTERNS.items()}
    out = []
    for p in patterns or ():
        code = codes.get(str(p.get("pattern", "")).split(":", 1)[-1])
        color = str(p.get("color", "white"))
        if code is None or color not in COLORS:
            continue
        number = COLORS.index(color)
        out.append(nbtlib.Compound({"Pattern": nbtlib.String(code),
                                    "Color": nbtlib.Int(15 - number if inverted else number)}))
    return nbtlib.List[nbtlib.Compound](out)


def _spawner_down(out, key):
    from daiku.editing.mobs import world_mob_id
    spawn = out.get("SpawnData")
    mob = None
    if isinstance(spawn, nbtlib.Compound):
        entity = spawn.get("entity") if isinstance(spawn.get("entity"), nbtlib.Compound) else spawn
        entity = copy.deepcopy(entity)
        if "id" in entity:
            mob = world_mob_id(str(entity["id"]), key)
            entity["id"] = nbtlib.String(mob)
        out["SpawnData"] = entity
    potentials = []
    for p in out.get("SpawnPotentials") or ():
        data = p.get("data")
        entity = data.get("entity") if isinstance(data, nbtlib.Compound) else None
        if not isinstance(entity, nbtlib.Compound) or "id" not in entity:
            continue
        entity = copy.deepcopy(entity)
        entity["id"] = nbtlib.String(world_mob_id(str(entity["id"]), key))
        potentials.append(nbtlib.Compound({"Weight": nbtlib.Int(int(p.get("weight", 1))), "Entity": entity}))
    if "SpawnPotentials" in out:
        if potentials:
            out["SpawnPotentials"] = nbtlib.List[nbtlib.Compound](potentials)
        else:
            out.pop("SpawnPotentials")
    return mob


# Today's block entity id -> the id before 1.11.
_OLD_IDS = {new: old for old, new in OLD_BLOCK_ENTITY_IDS.items()}


def _downgrade_numeric(tag, short, key, release):
    if short == "trapped_chest":
        short = "chest"
    if short in ("shulker_box",) and release < (1, 11):
        return None
    if short == "bed" and release < (1, 12):
        return None
    if short == "flower_pot" and release < (1, 7):
        return None
    if key >= NEW_IDS:
        new_id = "minecraft:" + short
    else:
        new_id = _OLD_IDS.get(short)
        if new_id is None:
            return None
    out = nbtlib.Compound({"id": nbtlib.String(new_id)})
    for k in ("x", "y", "z"):
        if k in tag:
            out[k] = nbtlib.Int(int(tag[k]))
    if "CustomName" in tag:
        out["CustomName"] = nbtlib.String(text_plain(tag["CustomName"]))
    if "Lock" in tag:
        out["Lock"] = tag["Lock"]
    if "Items" in tag:
        out["Items"] = _items_down(tag["Items"], key, release)
    if short == "sign":
        front = tag.get("front_text") or {}
        lines = list(front.get("messages") or ())
        for i in range(4):
            line = lines[i] if i < len(lines) else nbtlib.String("")
            out[f"Text{i + 1}"] = text_json(line) if release >= (1, 8) else nbtlib.String(text_plain(line)[:15])
    elif short == "banner" and tag.get("patterns"):
        out["Patterns"] = _patterns_down(tag["patterns"], inverted=True)
    elif short == "skull" and isinstance(tag.get("profile"), nbtlib.Compound):
        # Before 1.13 the game looks the skin up only for a head given by
        # "ExtraType" (a name); "Owner" is read as it is, so it needs the skin.
        owner = _owner_from_profile(tag["profile"], 0)
        if owner is not None and "Properties" in owner and release >= (1, 8):
            out["Owner"] = owner
        elif owner is not None and owner.get("Name"):
            out["ExtraType"] = nbtlib.String(str(owner["Name"]))
    elif short == "mob_spawner":
        spawn = copy.deepcopy(tag)
        mob = _spawner_down(spawn, key)
        if mob:
            out["EntityId"] = nbtlib.String(mob)
            if release >= (1, 8):
                out["SpawnData"] = spawn["SpawnData"]
        for k in ("Delay", "MinSpawnDelay", "MaxSpawnDelay", "SpawnCount", "MaxNearbyEntities",
                  "RequiredPlayerRange", "SpawnRange"):
            if k in tag:
                out[k] = nbtlib.Short(int(tag[k]))
    elif short == "command_block":
        out["Command"] = nbtlib.String(str(tag.get("Command", "")))
        out["TrackOutput"] = nbtlib.Byte(int(tag.get("TrackOutput", 1)))
        if release >= (1, 9):
            out["auto"] = nbtlib.Byte(int(tag.get("auto", 0)))
    elif short == "beacon":
        for new_key, old_key in (("primary_effect", "Primary"), ("secondary_effect", "Secondary")):
            name = str(tag.get(new_key, "")).split(":", 1)[-1]
            if name in EFFECTS:
                out[old_key] = nbtlib.Int(EFFECTS.index(name) + 1)
    elif short == "jukebox" and isinstance(tag.get("RecordItem"), nbtlib.Compound):
        record = downgrade_item(tag["RecordItem"], key, release)
        if record is not None:
            out["RecordItem"] = record
            if isinstance(record["id"], nbtlib.Short):
                out["Record"] = nbtlib.Int(int(record["id"]))
    elif short == "comparator" and "OutputSignal" in tag:
        out["OutputSignal"] = nbtlib.Int(int(tag["OutputSignal"]))
    return out


# ---- Blocks whose kind lived in their block entity before 1.13 ----

def legacy_block(state: BlockState, release):
    """((id, data), block entity fields) for a bed, banner, head, potted plant
    or note block in a 1.12-or-older world, or None for any other block (or
    one that version lacks). The fields go into the block's TileEntities entry."""
    name = state.name
    short = name.split(":", 1)[-1]
    props = dict(state.properties)
    if short.endswith("_bed"):
        found = _reverse_table().lookup(BlockState("minecraft:red_bed", state.properties))
        color = short[:-4]
        if found is None or color not in COLORS:
            return None
        return found, ({"id": "bed", "color": nbtlib.Int(COLORS.index(color))} if release >= (1, 12) else {})
    if short.endswith("_banner"):
        if release < (1, 8):
            return None
        wall = short.endswith("_wall_banner")
        color = short[:-len("_wall_banner")] if wall else short[:-len("_banner")]
        if color not in COLORS:
            return None
        base = BlockState("minecraft:white_wall_banner" if wall else "minecraft:white_banner", state.properties)
        found = _reverse_table().lookup(base)
        return (found, {"id": "banner", "Base": nbtlib.Int(15 - COLORS.index(color))}) if found else None
    for number, kind in enumerate(_SKULL_TYPES):
        wall_names = (f"{kind}_wall_skull", f"{kind}_wall_head")
        floor_names = (f"{kind}_skull", f"{kind}_head")
        if short in wall_names:
            facing = {"north": 2, "south": 3, "west": 4, "east": 5}.get(props.get("facing"), 2)
            if kind == "dragon" and release < (1, 9):
                return None
            return (144, facing), {"id": "skull", "SkullType": nbtlib.Byte(number)}
        if short in floor_names:
            if kind == "dragon" and release < (1, 9):
                return None
            return (144, 1), {"id": "skull", "SkullType": nbtlib.Byte(number),
                              "Rot": nbtlib.Byte(int(props.get("rotation", 0)) % 16)}
    if short == "flower_pot":
        return (140, 0), ({"id": "flower_pot", "Item": _pot_item(None, release), "Data": nbtlib.Int(0)}
                          if release >= (1, 7) else {})
    if short.startswith("potted_"):
        plant = short[len("potted_"):]
        if release < (1, 7):
            data = {v: k for k, v in POT_DATA_16.items()}.get(plant)
            return ((140, data), {}) if data is not None else None
        found = _reverse_table().lookup(BlockState("minecraft:" + plant))
        if found is None:
            return None
        from daiku.world.legacy_chunks import _available
        if not _available(found[0], found[1], release):
            return None
        return (140, 0), {"id": "flower_pot", "Item": _pot_item(found[0], release), "Data": nbtlib.Int(found[1])}
    if short == "note_block":
        return (25, 0), {"id": "noteblock", "note": nbtlib.Byte(int(props.get("note", 0)) % 25)}
    return None


def _pot_item(number, release):
    if release < (1, 8):
        return nbtlib.Int(number or 0)
    if not number:
        return nbtlib.String("minecraft:air")
    for name, value in legacy_block_names().items():
        if value == number:
            return nbtlib.String(name)
    return nbtlib.String("minecraft:air")


def legacy_entity_id(short: str, key: int) -> str:
    """A block entity id ("bed", "noteblock"...) as an old world writes it."""
    if key >= NEW_IDS:
        return "minecraft:" + short
    return _OLD_IDS.get(short, short)


# ---- Copy and paste ----

def copied(tag, key: int, release, state: BlockState):
    """(state, today's tag or None) for a block entity copied out of a chunk
    of version ``key``; the tag keeps the original for a paste into the same version."""
    if key >= CURRENT:
        return state, copy.deepcopy(tag)
    new_state, new = upgrade(copy.deepcopy(tag), key, state)
    if new is None and not state.name.startswith("minecraft:"):
        new = copy.deepcopy(tag)  # a mod's block: its data as it is
    if new is not None:
        original = copy.deepcopy(tag)
        original.pop(ORIGINAL, None)
        new[ORIGINAL] = nbtlib.Compound({
            "key": nbtlib.Int(key), "release": nbtlib.String(".".join(map(str, release)) if release else ""),
            "tag": original})
    return new_state, new


def for_paste(tag, key: int, release):
    """The tag to write into a chunk of version ``key``, or None."""
    original = tag.get(ORIGINAL)
    clean = copy.deepcopy(tag)
    clean.pop(ORIGINAL, None)
    if isinstance(original, nbtlib.Compound):
        same = int(original.get("key", -1)) == key and \
            str(original.get("release", "")) == (".".join(map(str, release)) if release else "")
        if same:
            return copy.deepcopy(original["tag"])
    return downgrade(clean, key, release)


def world_format(world, entity_chunk=None) -> tuple[int, tuple | None]:
    """(version key, release) of the entities a world (an entity chunk of it) stores."""
    codec = getattr(world, "codec", None)
    if codec is not None:
        class _Chunk:  # chunk_format reads only the codec
            pass
        holder = _Chunk()
        holder.codec = codec
        return chunk_format(holder)
    if entity_chunk is not None and "DataVersion" in entity_chunk:
        return int(entity_chunk["DataVersion"]), None
    return int(getattr(world, "data_version", 0) or CURRENT), None


# ---- Entities (mobs, armor stands, item frames, paintings, items, boats...) ----

BOAT_SPLIT = 4080      # 1.21.2: "oak_boat" (before: "boat" with "Type")
LEGACY_EFFECTS = 3578  # before 1.20.2: "ActiveEffects" with numeric ids
VILLAGER_DATA = 1952   # 1.14
FIRST_PASSENGERS = 169  # 1.9 (before: "Riding")
_SLOTS_OLD = ("mainhand", "feet", "legs", "chest", "head")   # 1.8 "Equipment"
_HAND = ("mainhand", "offhand")
_ARMOR = ("feet", "legs", "chest", "head")
_HORSES = ("horse", "donkey", "mule", "zombie_horse", "skeleton_horse")
_PROFESSIONS = {0: "farmer", 1: "librarian", 2: "cleric", 3: "armorer", 4: "butcher", 5: "nitwit"}
_WOODS_SINCE = {"mangrove": 3105, "cherry": 3463, "bamboo": 3463, "pale_oak": 4080}
_ENTITY_SINCE = {"armor_stand": 99, "glow_item_frame": 2724, "marker": 2724, "chest_boat": 3105}
_PAINTINGS_OLD = ("kebab", "aztec", "alban", "aztec2", "bomb", "plant", "wasteland", "pool", "courbet", "sea",
                  "sunset", "creebet", "wanderer", "graham", "match", "bust", "stage", "void", "skull_and_roses",
                  "wither", "fighters", "pointer", "pigscene", "burning_skull", "skeleton", "donkey_kong")
_FRAME_3D_TO_2D = {3: 0, 4: 1, 2: 2, 5: 3}
# Numeric effect ids as stored up to 1.20.1 ("ActiveEffects" Id): 1-27, then 1.13-1.19 additions.
_NUMBERED_EFFECTS = EFFECTS + ("slow_falling", "conduit_power", "dolphins_grace", "bad_omen",
                               "hero_of_the_village", "darkness")
# Before 1.11 these were a field on another mob: the first version of that mob.
_SPLIT_SINCE = {"elder_guardian": 99, "wither_skeleton": 0, "stray": 510, "husk": 510, "zombie_villager": 0,
                "donkey": 0, "mule": 0, "zombie_horse": 0, "skeleton_horse": 0}


def _camel(name: str) -> str:
    return "".join(part.title() for part in name.split("_"))


OLD_HANGING = 99  # before 1.8 paintings and item frames say "Direction"


_OLD_HEIGHTS = {"item": 0.25, "xporb": 0.5, "experience_orb": 0.5, "primedtnt": 0.98, "tnt": 0.98,
                "fallingsand": 0.98, "falling_block": 0.98, "endercrystal": 2.0, "end_crystal": 2.0}
OLD_Y_MARGIN = 1e-5  # written this much above the floor: never a hair inside it


def old_y_offset(entity_id, key: int, writing: bool = False) -> float:
    """Before 1.8 some entities saved Pos[1] as their feet plus a "yOffset"
    (half their height): the game puts the feet that much below Pos. Add it
    when writing a 1.7 or older world, take it off when reading one.

    The game keeps yOffset as a 32-bit float (a boat's 0.3 is 0.30000001...),
    so the same float is used; when writing a small margin is added, since
    an entity whose box starts a hair inside a block falls through it."""
    if key >= 99:
        return 0.0
    import numpy as np
    name = str(entity_id).split(":", 1)[-1].lower()
    if "boat" in name or "raft" in name:
        height = 0.6
    elif "minecart" in name:
        height = 0.7
    else:
        height = _OLD_HEIGHTS.get(name)
        if height is None:
            return 0.0
    offset = float(np.float32(height) / np.float32(2.0))
    return offset + (OLD_Y_MARGIN if writing else 0.0)


_SIDE_STEP = {0: (0, 0, 1), 1: (-1, 0, 0), 2: (0, 0, -1), 3: (1, 0, 0)}  # south, west, north, east


def _old_tile_shift(out, side: int, sign: int):
    """Before 1.8 a painting's or item frame's TileX/Y/Z is the wall block it
    hangs on; since 1.8 it is the block in front of the wall that the entity
    is in, one step towards where it faces."""
    step = _SIDE_STEP.get(int(side) % 4, (0, 0, 0))
    for k, d in zip(("TileX", "TileY", "TileZ"), step):
        if k in out:
            out[k] = nbtlib.Int(int(out[k]) + sign * d)


def _entity_basics(out, numeric: bool):
    """The fields every entity is saved with. 1.6 reads Motion and Rotation
    without a check: an entity without them fails its whole chunk, which the
    game then generates again."""
    if not (isinstance(out.get("Motion"), nbtlib.List) and len(out["Motion"]) == 3):
        out["Motion"] = nbtlib.List[nbtlib.Double]([nbtlib.Double(0.0)] * 3)
    if not (isinstance(out.get("Rotation"), nbtlib.List) and len(out["Rotation"]) == 2):
        out["Rotation"] = nbtlib.List[nbtlib.Float]([nbtlib.Float(0.0)] * 2)
    if numeric:
        defaults = {"FallDistance": nbtlib.Float(0.0), "Fire": nbtlib.Short(-1), "Air": nbtlib.Short(300),
                    "OnGround": nbtlib.Byte(0), "Dimension": nbtlib.Int(0), "Invulnerable": nbtlib.Byte(0),
                    "PortalCooldown": nbtlib.Int(0)}
        for k, v in defaults.items():
            out.setdefault(k, v)


def _effect_since(number: int) -> int:
    """The first version key with this numeric effect id: 1.6 has 1-23,
    glowing..bad luck came in 1.9, slow falling..dolphin's grace in 1.13,
    bad omen and hero of the village in 1.14, darkness in 1.19."""
    for last, since in ((23, 0), (27, FIRST_PASSENGERS), (30, FLATTENING), (32, VILLAGER_DATA), (33, 3105)):
        if number <= last:
            return since
    return CURRENT


def _mob_since(plain: str) -> int:
    from daiku.editing.mobs import _MOB_ADDED
    if plain in _MOB_ADDED:
        return _MOB_ADDED[plain]
    return _ENTITY_SINCE.get(plain, 0)


def _uuid_array_to_string(value):
    try:
        return nbtlib.String(_uuid_string(value))
    except (TypeError, ValueError):
        return None


def upgrade_entity(tag, key: int):
    """An entity stored by an older version (no Pos), in today's format."""
    out = copy.deepcopy(tag)
    raw = str(out.get("id", ""))
    if ":" in raw and not raw.startswith("minecraft:"):
        return out  # a mod's: kept as it is
    plain = raw.split(":", 1)[-1]
    # Before 1.11 several mobs were one id with a type field.
    if key < NEW_IDS:
        if plain == "EntityHorse":
            plain = _HORSES[int(out.pop("Type", 0)) % 5]
        elif plain == "Skeleton":
            plain = {1: "wither_skeleton", 2: "stray"}.get(int(out.pop("SkeletonType", 0)), "skeleton")
        elif plain == "Zombie":
            kind = int(out.pop("ZombieType", 0))
            if int(out.pop("IsVillager", 0)) or 1 <= kind <= 5:
                plain = "zombie_villager"
            elif kind == 6:
                plain = "husk"
        elif plain == "Guardian" and int(out.pop("Elder", 0)):
            plain = "elder_guardian"
    new_id = entity_id(plain)
    short = new_id.split(":", 1)[-1]
    if short in ("boat", "chest_boat") or (short == "oak_boat" and key < BOAT_SPLIT):
        wood = str(out.pop("Type", "oak")) or "oak"
        new_id = f"minecraft:{wood}_{'chest_boat' if short == 'chest_boat' else 'boat'}"
        if wood == "bamboo":
            new_id = new_id.replace("bamboo_boat", "bamboo_raft").replace("bamboo_chest_boat", "bamboo_chest_raft")
        short = new_id.split(":", 1)[-1]
    out["id"] = nbtlib.String(new_id)
    if "CustomName" in out:
        name = out["CustomName"]
        out["CustomName"] = nbtlib.String(str(name)) if key < FLATTENING else _text_in(name, key)
        if key < FLATTENING and not str(name):
            out.pop("CustomName")
    if "HealF" in out:
        out["Health"] = nbtlib.Float(float(out.pop("HealF")))
    if isinstance(out.get("Item"), nbtlib.Compound):
        item = upgrade_item(out["Item"], key)
        if item is None:
            out.pop("Item")
            if short == "item":
                return None
        else:
            out["Item"] = item
    if "Items" in out:
        out["Items"] = _items_up(out["Items"], key)
    # Equipment
    equipment = {}
    chances = {}
    for list_key, chance_key, slots in (("Equipment", "DropChances", _SLOTS_OLD), ("HandItems", "HandDropChances", _HAND),
                                        ("ArmorItems", "ArmorDropChances", _ARMOR)):
        for slot, item in zip(slots, out.pop(list_key, None) or ()):
            new = upgrade_item(item, key)
            if new is not None:
                equipment[slot] = new
        for slot, chance in zip(slots, out.pop(chance_key, None) or ()):
            if abs(float(chance) - 0.085) > 1e-4:
                chances[slot] = nbtlib.Float(float(chance))
    for old_key, slot in (("body_armor_item", "body"), ("ArmorItem", "body"), ("DecorItem", "body"),
                          ("SaddleItem", "saddle")):
        if old_key in out:
            new = upgrade_item(out.pop(old_key), key)
            if new is not None:
                equipment[slot] = new
    if "body_armor_drop_chance" in out:
        chances["body"] = nbtlib.Float(float(out.pop("body_armor_drop_chance")))
    if int(out.pop("Saddle", 0) or 0):
        equipment["saddle"] = nbtlib.Compound({"id": nbtlib.String("minecraft:saddle"), "count": nbtlib.Int(1)})
    if equipment:
        merged = out.get("equipment") if isinstance(out.get("equipment"), nbtlib.Compound) else nbtlib.Compound()
        merged.update(equipment)
        out["equipment"] = merged
    if chances:
        out["drop_chances"] = nbtlib.Compound(chances)
    # Effects
    if "ActiveEffects" in out:
        effects = []
        for effect in out.pop("ActiveEffects") or ():
            number = int(effect.get("Id", 0))
            if 1 <= number <= len(_NUMBERED_EFFECTS):
                effects.append(nbtlib.Compound({
                    "id": nbtlib.String("minecraft:" + _NUMBERED_EFFECTS[number - 1]),
                    "amplifier": nbtlib.Byte(int(effect.get("Amplifier", 0))),
                    "duration": nbtlib.Int(int(effect.get("Duration", 0))),
                    "ambient": nbtlib.Byte(int(effect.get("Ambient", 0))),
                    "show_particles": nbtlib.Byte(int(effect.get("ShowParticles", 1))),
                    "show_icon": nbtlib.Byte(int(effect.get("ShowIcon", 1)))}))
        if effects:
            out["active_effects"] = nbtlib.List[nbtlib.Compound](effects)
    # Item frames and paintings
    if short in ("painting", "item_frame", "glow_item_frame") and "Dir" in out and not (
            "Facing" in out or "Direction" in out):
        out["Direction"] = nbtlib.Byte((2, 1, 0, 3)[int(out["Dir"]) % 4])  # before 1.5: other order
    out.pop("Dir", None)
    if short in ("painting", "item_frame") and key < OLD_HANGING and "Direction" in out:
        _old_tile_shift(out, int(out["Direction"]), 1)  # the wall block -> the block in front
    if short in ("item_frame", "glow_item_frame") and key < FLATTENING:
        out["Facing"] = nbtlib.Byte((3, 4, 2, 5)[int(out.get("Facing", out.get("Direction", 0))) % 4])
        out.pop("Direction", None)
    if short == "painting":
        if "Motive" in out:
            motive = str(out.pop("Motive")).split(":", 1)[-1]
            out["variant"] = nbtlib.String("minecraft:" + (motive if motive.islower() else
                                                           re.sub(r"(?<!^)(?<![0-9])([A-Z])", r"_\1", motive).lower()))
        for old_key in ("Facing", "Direction", "Dir"):
            if old_key in out:
                out["facing"] = nbtlib.Byte(int(out.pop(old_key)) % 4)
                break
    if all(k in out for k in ("TileX", "TileY", "TileZ")):
        out["block_pos"] = nbtlib.IntArray([int(out.pop(k)) for k in ("TileX", "TileY", "TileZ")])
    # Villagers
    if short == "villager" and "Profession" in out and key < VILLAGER_DATA:
        profession = _PROFESSIONS.get(int(out.pop("Profession")), "none")
        out.pop("Career", None)
        out.pop("CareerLevel", None)
        out["VillagerData"] = nbtlib.Compound({"type": nbtlib.String("minecraft:plains"),
                                               "profession": nbtlib.String("minecraft:" + profession),
                                               "level": nbtlib.Int(1)})
    _offers(out, lambda item: upgrade_item(item, key))
    # Owners of tamed animals
    if "OwnerUUID" in out:
        ints = _uuid_ints(out.pop("OwnerUUID"))
        if ints is not None:
            out["Owner"] = ints
    elif isinstance(out.get("Owner"), nbtlib.String):
        ints = _uuid_ints(out["Owner"])
        if ints is None:
            out.pop("Owner")
        else:
            out["Owner"] = ints
    # Version-bound data the game rebuilds
    for k in ("Attributes", "attributes", "Brain", "Leash", "Riding", "FallDistance", "Dimension", "WorldUUIDMost",
              "WorldUUIDLeast", "Spigot.ticksLived", "Bukkit.updateLevel"):
        out.pop(k, None)
    passengers = []
    for rider in out.get("Passengers") or ():
        new = upgrade_entity(rider, key)
        if new is not None:
            passengers.append(new)
    if "Passengers" in out:
        out["Passengers"] = nbtlib.List[nbtlib.Compound](passengers)
    return out


def _offers(entity, convert):
    offers = entity.get("Offers")
    if not isinstance(offers, nbtlib.Compound):
        return
    kept = []
    for recipe in offers.get("Recipes") or ():
        ok = True
        for k in ("buy", "buyB", "sell"):
            if isinstance(recipe.get(k), nbtlib.Compound) and len(recipe[k]):
                new = convert(recipe[k])
                if new is None:
                    if k == "buyB":
                        recipe.pop(k)
                        continue
                    ok = False
                    break
                recipe[k] = new
        if ok:
            kept.append(recipe)
    offers["Recipes"] = nbtlib.List[nbtlib.Compound](kept)


def downgrade_entity(tag, key: int, release=None):
    """Today's entity (no Pos) as an older version stores it, or None when
    that version has no such entity."""
    if key >= CURRENT:
        return copy.deepcopy(tag)
    from daiku.editing.mobs import world_mob_id
    out = copy.deepcopy(tag)
    raw = str(out.get("id", ""))
    if ":" in raw and not raw.startswith("minecraft:"):
        return out  # a mod's: kept as it is
    short = raw.split(":", 1)[-1]
    numeric = key < FLATTENING
    release = release_of_key(key, release) if numeric else release
    extra = {}
    # Boats: one id with a wood "Type" before 1.21.2.
    if short.endswith(("_boat", "_raft")) and key < BOAT_SPLIT:
        chest = "chest_" in short
        wood = short.replace("_chest_boat", "").replace("_chest_raft", "").replace("_boat", "").replace("_raft", "")
        if key < _WOODS_SINCE.get(wood, 0) or (numeric and wood not in ("oak", "spruce", "birch", "jungle",
                                                                       "acacia", "dark_oak")):
            wood = "oak"
        if chest and key < 3105:
            return None
        short = "chest_boat" if chest else "boat"
        if key >= FIRST_PASSENGERS:
            extra["Type"] = nbtlib.String(wood)
    if short == "glow_item_frame" and key < 2724:
        short = "item_frame"
    # Before 1.11: one id with a type field.
    old_id = None
    if key < (_SPLIT_SINCE[short] if key < NEW_IDS and short in _SPLIT_SINCE else _mob_since(short)):
        return None
    if key < NEW_IDS:
        if short in _HORSES:
            old_id, extra["Type"] = "EntityHorse", nbtlib.Int(_HORSES.index(short))
        elif short in ("wither_skeleton", "stray"):
            if short == "stray" and key < 510:
                return None
            old_id, extra["SkeletonType"] = "Skeleton", nbtlib.Byte(1 if short == "wither_skeleton" else 2)
        elif short in ("zombie_villager", "husk"):
            if short == "husk" and key < 510:
                return None
            old_id = "Zombie"
            if key >= 510:
                extra["ZombieType"] = nbtlib.Int(6 if short == "husk" else 1)
            else:
                extra["IsVillager"] = nbtlib.Byte(1)
        elif short == "elder_guardian":
            old_id, extra["Elder"] = "Guardian", nbtlib.Byte(1)
    if old_id is None:
        old_id = world_mob_id("minecraft:" + short, key)
    out["id"] = nbtlib.String(old_id)
    out.update(extra)
    if "CustomName" in out:
        out["CustomName"] = _text_out(out["CustomName"], key, plain=numeric)
    if isinstance(out.get("Item"), nbtlib.Compound):
        item = downgrade_item(out["Item"], key, release)
        if item is None:
            out.pop("Item")
            if short == "item":
                return None
        else:
            out["Item"] = item
    if "Items" in out:
        out["Items"] = _items_down(out["Items"], key, release)
    # Equipment
    equipment = out.pop("equipment", None) if key < TEXT_NBT else None
    chances = out.pop("drop_chances", None) if key < TEXT_NBT else None
    if isinstance(equipment, nbtlib.Compound):
        def item_in(slot):
            item = downgrade_item(equipment.get(slot), key, release) if slot in equipment else None
            return item if item is not None else nbtlib.Compound()

        def chance(slot):
            return nbtlib.Float(float((chances or {}).get(slot, 0.085)))
        if key < FIRST_PASSENGERS:
            out["Equipment"] = nbtlib.List[nbtlib.Compound]([item_in(s) for s in _SLOTS_OLD])
            if chances:
                out["DropChances"] = nbtlib.List[nbtlib.Float]([chance(s) for s in _SLOTS_OLD])
        else:
            out["HandItems"] = nbtlib.List[nbtlib.Compound]([item_in(s) for s in _HAND])
            out["ArmorItems"] = nbtlib.List[nbtlib.Compound]([item_in(s) for s in _ARMOR])
            if chances:
                out["HandDropChances"] = nbtlib.List[nbtlib.Float]([chance(s) for s in _HAND])
                out["ArmorDropChances"] = nbtlib.List[nbtlib.Float]([chance(s) for s in _ARMOR])
        body = downgrade_item(equipment["body"], key, release) if "body" in equipment else None
        if body is not None:
            if key >= COMPONENTS:
                out["body_armor_item"] = body
            elif short in ("llama", "trader_llama"):
                out["DecorItem"] = body
            elif short in _HORSES:
                out["ArmorItem"] = body
        saddle = downgrade_item(equipment["saddle"], key, release) if "saddle" in equipment else None
        if saddle is not None:
            if short in ("pig", "strider"):
                out["Saddle"] = nbtlib.Byte(1)
            else:
                out["SaddleItem"] = saddle
    # Effects
    if key < LEGACY_EFFECTS and "active_effects" in out:
        effects = []
        for effect in out.pop("active_effects") or ():
            name = str(effect.get("id", "")).split(":", 1)[-1]
            number = _NUMBERED_EFFECTS.index(name) + 1 if name in _NUMBERED_EFFECTS else 0
            if number and key >= _effect_since(number):
                effects.append(nbtlib.Compound({
                    "Id": nbtlib.Byte(number),
                    "Amplifier": nbtlib.Byte(int(effect.get("amplifier", 0))),
                    "Duration": nbtlib.Int(int(effect.get("duration", 0))),
                    "Ambient": nbtlib.Byte(int(effect.get("ambient", 0))),
                    "ShowParticles": nbtlib.Byte(int(effect.get("show_particles", 1))),
                    **({"ShowIcon": nbtlib.Byte(int(effect.get("show_icon", 1)))} if key >= FLATTENING else {})}))
        if effects:
            out["ActiveEffects"] = nbtlib.List[nbtlib.Compound](effects)
    # Item frames and paintings
    if short == "item_frame" and numeric:
        side = _FRAME_3D_TO_2D.get(int(out.get("Facing", 3)))
        if side is None:
            return None  # on a floor or ceiling: only 1.13+
        out["Facing"] = nbtlib.Byte(side)
    if short == "painting" and key < 3105:
        variant = str(out.pop("variant", "minecraft:kebab")).split(":", 1)[-1]
        if variant not in _PAINTINGS_OLD:
            return None
        out["Motive"] = nbtlib.String(_camel(variant) if numeric else "minecraft:" + variant)
        out["Facing"] = nbtlib.Byte(int(out.pop("facing", 0)))
    if short in ("painting", "item_frame") and key < OLD_HANGING:
        out["Direction"] = nbtlib.Byte(int(out.pop("Facing", 0)))  # 1.8 renamed it "Facing"
    if key < TEXT_NBT and "block_pos" in out:
        for k, v in zip(("TileX", "TileY", "TileZ"), out.pop("block_pos")):
            out[k] = nbtlib.Int(int(v))
    if short in ("painting", "item_frame") and key < OLD_HANGING and "Direction" in out:
        _old_tile_shift(out, int(out["Direction"]), -1)  # the block in front -> the wall block
    # Villagers
    if short == "villager" and key < VILLAGER_DATA:
        data = out.pop("VillagerData", None) or {}
        profession = str(data.get("profession", "")).split(":", 1)[-1]
        numbers = {v: k for k, v in _PROFESSIONS.items()}
        out["Profession"] = nbtlib.Int(numbers.get(profession, 0))
    _offers(out, lambda item: downgrade_item(item, key, release))
    # Owners of tamed animals
    if isinstance(out.get("Owner"), nbtlib.IntArray) and key < INT_UUIDS:
        owner = _uuid_array_to_string(out.pop("Owner"))
        if owner is not None:
            if numeric and release < (1, 7):
                pass  # 1.6 keeps the owner's player name only: left untamed
            else:
                out["OwnerUUID"] = owner
    for k in ("Attributes", "attributes", "Brain", "leash", "fall_distance", "home_pos", "home_radius"):
        if key < CURRENT:
            out.pop(k, None)
    _entity_basics(out, numeric)
    passengers = []
    for rider in out.get("Passengers") or ():
        new = downgrade_entity(rider, key, release)
        if new is not None:
            passengers.append(new)
    if "Passengers" in out:
        if key < FIRST_PASSENGERS or not passengers:
            out.pop("Passengers")
        else:
            out["Passengers"] = nbtlib.List[nbtlib.Compound](passengers)
    return out


def entity_copied(tag, key: int, release):
    """Today's form of an entity copied out of a world of version ``key``
    (keeping the original for a paste into the same version), or None."""
    if key >= CURRENT:
        return copy.deepcopy(tag)
    new = upgrade_entity(tag, key)
    if new is not None:
        original = copy.deepcopy(tag)
        original.pop(ORIGINAL, None)
        new[ORIGINAL] = nbtlib.Compound({
            "key": nbtlib.Int(key), "release": nbtlib.String(".".join(map(str, release)) if release else ""),
            "tag": original})
    return new


def entity_for_paste(tag, key: int, release):
    """The entity to write into a world of version ``key``, or None."""
    original = tag.get(ORIGINAL)
    if isinstance(original, nbtlib.Compound) and int(original.get("key", -1)) == key and \
            str(original.get("release", "")) == (".".join(map(str, release)) if release else ""):
        return copy.deepcopy(original["tag"])
    clean = copy.deepcopy(tag)
    clean.pop(ORIGINAL, None)
    return downgrade_entity(clean, key, release)


def without_original(tag):
    """The tag without the kept original (for files)."""
    if ORIGINAL not in tag:
        return tag
    clean = copy.deepcopy(tag)
    clean.pop(ORIGINAL, None)
    return clean
