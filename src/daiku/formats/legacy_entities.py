"""Pre-1.13 block entities, items and entities (MCEdit .schematic) to 1.21.

An old .schematic keeps chest contents, sign text, banner colours and
patterns, bed colours, flower pot plants, head types and so on in its
"TileEntities" list, in the format of its own Minecraft version (1.12 or
much older: ids such as "Trap" and numeric item ids). Some of these also
decide the block itself (a bed's colour, a pot's plant, a head's type),
as the game's own conversion does when it loads an old world.

Item ids are read from the game's data fixers in the client jar (see
legacy_ids.item_tables); the rest are small fixed tables of the old format.
"""
from __future__ import annotations

import json
import re

import nbtlib

from daiku.formats.legacy_ids import RENAMES, flattening_table, item_tables, legacy_block_names
from daiku.world.chunk import BlockState

COLORS = ("white", "orange", "magenta", "light_blue", "yellow", "lime", "pink", "gray", "light_gray",
          "cyan", "purple", "blue", "brown", "green", "red", "black")

# Block entity ids before 1.11 -> after.
OLD_BLOCK_ENTITY_IDS = {
    "Airportal": "end_portal", "Banner": "banner", "Beacon": "beacon", "Bed": "bed", "Cauldron": "brewing_stand",
    "Chest": "chest", "Comparator": "comparator", "Control": "command_block", "DLDetector": "daylight_detector",
    "Dropper": "dropper", "EnchantTable": "enchanting_table", "EndGateway": "end_gateway",
    "EnderChest": "ender_chest", "FlowerPot": "flower_pot", "Furnace": "furnace", "Hopper": "hopper",
    "MobSpawner": "mob_spawner", "Music": "noteblock", "Piston": "piston", "RecordPlayer": "jukebox",
    "Sign": "sign", "Skull": "skull", "Structure": "structure_block", "Trap": "dispenser",
}
# The block entity a current block carries (by the end of its name).
_ENTITY_OF_BLOCK = (
    ("trapped_chest", "trapped_chest"), ("ender_chest", "ender_chest"), ("chest", "chest"),
    ("furnace", "furnace"), ("dispenser", "dispenser"), ("dropper", "dropper"), ("hopper", "hopper"),
    ("brewing_stand", "brewing_stand"), ("beacon", "beacon"), ("jukebox", "jukebox"), ("spawner", "mob_spawner"),
    ("_sign", "sign"), ("_banner", "banner"), ("_bed", "bed"), ("_skull", "skull"), ("_head", "skull"),
    ("command_block", "command_block"), ("enchanting_table", "enchanting_table"), ("end_portal", "end_portal"),
    ("end_gateway", "end_gateway"), ("daylight_detector", "daylight_detector"), ("comparator", "comparator"),
    ("structure_block", "structure_block"), ("shulker_box", "shulker_box"),
)
_SKULLS = ("skeleton_skull", "wither_skeleton_skull", "zombie_head", "player_head", "creeper_head", "dragon_head")
_WALL_FACING = {2: "north", 3: "south", 4: "west", 5: "east"}
BANNER_PATTERNS = {
    "b": "base", "bl": "square_bottom_left", "br": "square_bottom_right", "tl": "square_top_left",
    "tr": "square_top_right", "bs": "stripe_bottom", "ts": "stripe_top", "ls": "stripe_left", "rs": "stripe_right",
    "cs": "stripe_center", "ms": "stripe_middle", "drs": "stripe_downright", "dls": "stripe_downleft",
    "ss": "small_stripes", "cr": "cross", "sc": "straight_cross", "bt": "triangle_bottom", "tt": "triangle_top",
    "bts": "triangles_bottom", "tts": "triangles_top", "ld": "diagonal_left", "rd": "diagonal_up_right",
    "lud": "diagonal_up_left", "rud": "diagonal_right", "mc": "circle", "mr": "rhombus", "vh": "half_vertical",
    "hh": "half_horizontal", "vhr": "half_vertical_right", "hhb": "half_horizontal_bottom", "bo": "border",
    "cbo": "curly_border", "gra": "gradient", "gru": "gradient_up", "bri": "bricks", "sku": "skull",
    "cre": "creeper", "flo": "flower", "moj": "mojang", "glb": "globe", "pig": "piglin",
}
EFFECTS = ("speed", "slowness", "haste", "mining_fatigue", "strength", "instant_health", "instant_damage",
           "jump_boost", "nausea", "regeneration", "resistance", "fire_resistance", "water_breathing",
           "invisibility", "blindness", "night_vision", "hunger", "weakness", "poison", "wither",
           "health_boost", "absorption", "saturation", "glowing", "levitation", "luck", "unluck")
# Item and entity names the 1.13+ updates changed after the flattening.
ITEM_RENAMES = {
    "minecraft:cactus_green": "minecraft:green_dye", "minecraft:rose_red": "minecraft:red_dye",
    "minecraft:dandelion_yellow": "minecraft:yellow_dye", "minecraft:zombie_pigman_spawn_egg":
    "minecraft:zombified_piglin_spawn_egg", "minecraft:scute": "minecraft:turtle_scute",
}
# Entity ids before 1.11 ("ItemFrame") and 1.11 names renamed later.
OLD_ENTITY_IDS = {
    "ArmorStand": "armor_stand", "Painting": "painting", "ItemFrame": "item_frame", "Item": "item",
    "XPOrb": "experience_orb", "LeashKnot": "leash_knot", "EnderCrystal": "end_crystal",
    "MinecartRideable": "minecart", "MinecartChest": "chest_minecart", "MinecartFurnace": "furnace_minecart",
    "MinecartTNT": "tnt_minecart", "MinecartHopper": "hopper_minecart", "MinecartSpawner": "spawner_minecart",
    "MinecartCommandBlock": "command_block_minecart", "Boat": "oak_boat", "PrimedTnt": "tnt",
    "FallingSand": "falling_block", "Creeper": "creeper", "Skeleton": "skeleton", "Spider": "spider",
    "Giant": "giant", "Zombie": "zombie", "Slime": "slime", "Ghast": "ghast", "PigZombie": "zombified_piglin",
    "Enderman": "enderman", "CaveSpider": "cave_spider", "Silverfish": "silverfish", "Blaze": "blaze",
    "LavaSlime": "magma_cube", "EnderDragon": "ender_dragon", "WitherBoss": "wither", "Bat": "bat",
    "Witch": "witch", "Endermite": "endermite", "Guardian": "guardian", "Shulker": "shulker", "Pig": "pig",
    "Sheep": "sheep", "Cow": "cow", "Chicken": "chicken", "Squid": "squid", "Wolf": "wolf",
    "MushroomCow": "mooshroom", "SnowMan": "snow_golem", "Ozelot": "ocelot", "VillagerGolem": "iron_golem",
    "EntityHorse": "horse", "Rabbit": "rabbit", "Villager": "villager", "PolarBear": "polar_bear",
    "zombie_pigman": "zombified_piglin", "evocation_illager": "evoker", "vindication_illager": "vindicator",
    "illusion_illager": "illusioner", "commandblock_minecart": "command_block_minecart", "boat": "oak_boat",
    "snowman": "snow_golem", "villager_golem": "iron_golem", "xp_orb": "experience_orb",
    "ender_crystal": "end_crystal", "fireworks_rocket": "firework_rocket", "evocation_fangs": "evoker_fangs",
}


def _plain(text: str) -> str:
    return re.sub(r"(?<!^)([A-Z])", r"_\1", text).lower()


def entity_id(old: str) -> str:
    name = str(old).split(":", 1)[-1]
    name = OLD_ENTITY_IDS.get(name, name)
    return "minecraft:" + (name if name.islower() or "_" in name else _plain(name))


# ---- Text ----

def text_component(value):
    """An old JSON (or pre-1.8 plain) text as a 1.21 NBT text component."""
    text = str(value)
    try:
        parsed = json.loads(text)
    except ValueError:
        return nbtlib.String(text)
    return _json_to_nbt(parsed)


def _json_to_nbt(value):
    if isinstance(value, str):
        return nbtlib.String(value)
    if isinstance(value, bool):
        return nbtlib.Byte(1 if value else 0)
    if isinstance(value, int):
        return nbtlib.Int(value)
    if isinstance(value, float):
        return nbtlib.Double(value)
    if isinstance(value, list):
        items = [_json_to_nbt(v) for v in value]
        if not items:
            return nbtlib.String("")
        if all(isinstance(i, nbtlib.String) for i in items):
            return nbtlib.List[nbtlib.String](items)
        return nbtlib.List[nbtlib.Compound]([i if isinstance(i, nbtlib.Compound)
                                              else nbtlib.Compound({"text": i}) for i in items])
    if isinstance(value, dict):
        if set(value) == {"text"} and isinstance(value["text"], str):
            return nbtlib.String(value["text"])
        return nbtlib.Compound({k: _json_to_nbt(v) for k, v in value.items() if v is not None})
    return nbtlib.String("" if value is None else str(value))


# ---- Items ----

def item_name(old_id, damage=0):
    """(current item id, damage left for durability) of a pre-1.13 item."""
    numeric, flattened = item_tables()
    if isinstance(old_id, int) or str(old_id).lstrip("-").isdigit():
        number = int(old_id)
        name = numeric.get(number)
        if name is None and 0 < number < 256:
            state = flattening_table().get(number << 4 | (damage & 15) if damage < 16 else number << 4)
            return (state.name, 0) if state else (None, 0)
        if name is None:
            return None, 0
    else:
        name = str(old_id)
        if ":" not in name:
            name = "minecraft:" + name
        name = name.lower()
    flat = flattened.get(f"{name}.{damage}")
    if flat is not None:
        damage = 0
        name = flat
    elif name in legacy_block_names() and damage < 16:
        state = flattening_table().get(legacy_block_names()[name] << 4 | damage)
        if state is not None:
            name, damage = state.name, 0
    name = ITEM_RENAMES.get(name, RENAMES.get(name, name))
    return name, damage


def convert_item(old) -> nbtlib.Compound | None:
    """A pre-1.13 item stack ({id, Damage, Count, tag}) as a 1.21 one."""
    if not isinstance(old, nbtlib.Compound) or "id" not in old:
        return None
    raw_id = old["id"]
    raw_id = int(raw_id) if isinstance(raw_id, (nbtlib.Short, nbtlib.Int, nbtlib.Byte)) else str(raw_id)
    damage = int(old.get("Damage", 0))
    name, damage = item_name(raw_id, damage)
    if not name or name == "minecraft:air":
        return None
    item = nbtlib.Compound({"id": nbtlib.String(name), "count": nbtlib.Int(max(1, int(old.get("Count", 1))))})
    components = {}
    if damage > 0:
        components["minecraft:damage"] = nbtlib.Int(damage)
    display = (old.get("tag") or {}).get("display") or {}
    if "Name" in display:
        components["minecraft:custom_name"] = text_component(display["Name"])
    if components:
        item["components"] = nbtlib.Compound(components)
    return item


def convert_items(items, slots=True):
    out = []
    for old in items or ():
        new = convert_item(old)
        if new is None:
            continue
        if slots and "Slot" in old:
            new["Slot"] = nbtlib.Byte(int(old["Slot"]))
        out.append(new)
    return nbtlib.List[nbtlib.Compound](out)


# ---- Block entities ----

def block_entity_of(name: str) -> str | None:
    short = name.split(":", 1)[-1]
    for end, entity in _ENTITY_OF_BLOCK:
        if short.endswith(end):
            return entity
    return None


def _flower_pot_plant(item, data):
    if item in (None, "", 0, "minecraft:air"):
        return None
    if isinstance(item, int) or str(item).isdigit():
        number = int(item)
    else:
        number = legacy_block_names().get(str(item) if ":" in str(item) else "minecraft:" + str(item))
    if number is None:
        return None
    state = flattening_table().get(number << 4 | (int(data) & 15)) or flattening_table().get(number << 4)
    return None if state is None else "minecraft:potted_" + state.name.split(":", 1)[1]


def convert_block_entity(old: nbtlib.Compound, state: BlockState, data: int | None = None):
    """(block state, 1.21 block entity tag or None) for one old TileEntities
    entry at a block of ``state`` (as the id/data table made it); ``data`` is
    the block's old data value (a head's floor/wall side)."""
    old_id = str(old.get("id", "")).split(":", 1)[-1]
    old_id = OLD_BLOCK_ENTITY_IDS.get(old_id, old_id)
    name = state.name
    props = dict(state.properties)

    if old_id == "flower_pot":
        potted = _flower_pot_plant(old.get("Item"), old.get("Data", 0))
        return (BlockState(potted) if potted else state), None
    if old_id == "noteblock" and name == "minecraft:note_block":
        props["note"] = str(max(0, min(24, int(old.get("note", 0)))))
        return BlockState(name, tuple(sorted(props.items()))), None
    if old_id == "bed" and name.endswith("_bed"):
        color = COLORS[int(old.get("color", 14)) % 16]
        state = BlockState(f"minecraft:{color}_bed", state.properties)
    if old_id == "banner" and name.endswith("_banner"):
        color = COLORS[15 - int(old.get("Base", 15)) % 16]
        wall = name.endswith("_wall_banner")
        state = BlockState(f"minecraft:{color}_{'wall_' if wall else ''}banner", state.properties)
    if old_id == "skull" and (name.endswith(("_skull", "_head"))):
        kind = _SKULLS[int(old.get("SkullType", 0)) % len(_SKULLS)]
        side = _WALL_FACING.get(data & 7) if data is not None else props.get("facing")
        if side:
            base = kind.replace("_skull", "_wall_skull").replace("_head", "_wall_head")
            state = BlockState("minecraft:" + base, (("facing", side), ("powered", "false")))
        else:
            state = BlockState("minecraft:" + kind, (("powered", "false"),
                                                     ("rotation", str(int(old.get("Rot", 0)) % 16))))

    entity = block_entity_of(state.name)
    if entity is None:
        return state, None
    tag = nbtlib.Compound({"id": nbtlib.String("minecraft:" + entity)})
    if "CustomName" in old and str(old["CustomName"]):
        tag["CustomName"] = text_component(old["CustomName"])
    if "Items" in old:
        tag["Items"] = convert_items(old["Items"])
    if entity == "sign":
        messages = [text_component(old.get(f"Text{i}", "")) for i in range(1, 5)]
        side = lambda lines: nbtlib.Compound({
            "messages": nbtlib.List[type(lines[0])](lines) if len({type(m) for m in lines}) == 1
            else nbtlib.List[nbtlib.Compound]([m if isinstance(m, nbtlib.Compound) else
                                               nbtlib.Compound({"text": m}) for m in lines]),
            "color": nbtlib.String("black"), "has_glowing_text": nbtlib.Byte(0)})
        tag["front_text"] = side(messages)
        tag["back_text"] = side([nbtlib.String("")] * 4)
        tag["is_waxed"] = nbtlib.Byte(0)
    elif entity == "banner":
        patterns = []
        for p in old.get("Patterns") or ():
            code = BANNER_PATTERNS.get(str(p.get("Pattern", "")))
            if code:
                patterns.append(nbtlib.Compound({"pattern": nbtlib.String("minecraft:" + code),
                                                 "color": nbtlib.String(COLORS[15 - int(p.get("Color", 0)) % 16])}))
        if patterns:
            tag["patterns"] = nbtlib.List[nbtlib.Compound](patterns)
    elif entity == "skull":
        owner = old.get("Owner")
        name_ = owner.get("Name") if isinstance(owner, nbtlib.Compound) else old.get("ExtraType")
        if name_:
            tag["profile"] = nbtlib.Compound({"name": nbtlib.String(str(name_))})
    elif entity == "beacon":
        for key, new in (("Primary", "primary_effect"), ("Secondary", "secondary_effect")):
            effect = int(old.get(key, 0))
            if 1 <= effect <= len(EFFECTS):
                tag[new] = nbtlib.String("minecraft:" + EFFECTS[effect - 1])
    elif entity == "jukebox" and "RecordItem" in old:
        record = convert_item(old["RecordItem"])
        if record is not None:
            tag["RecordItem"] = record
    elif entity == "command_block":
        tag["Command"] = nbtlib.String(str(old.get("Command", "")))
        tag["auto"] = nbtlib.Byte(int(old.get("auto", 0)))
        tag["TrackOutput"] = nbtlib.Byte(int(old.get("TrackOutput", 1)))
    elif entity == "mob_spawner":
        spawn = old.get("SpawnData")
        mob = (spawn.get("id") if isinstance(spawn, nbtlib.Compound) else None) or old.get("EntityId")
        if mob:
            tag["SpawnData"] = nbtlib.Compound({"entity": nbtlib.Compound({"id": nbtlib.String(entity_id(mob))})})
        for key in ("Delay", "MinSpawnDelay", "MaxSpawnDelay", "SpawnCount", "MaxNearbyEntities",
                    "RequiredPlayerRange", "SpawnRange"):
            if key in old:
                tag[key] = nbtlib.Short(int(old[key]))
    elif entity == "comparator" and "OutputSignal" in old:
        tag["OutputSignal"] = nbtlib.Int(int(old["OutputSignal"]))
    return state, tag


# ---- Entities ----

def convert_entity(old: nbtlib.Compound):
    """((x, y, z), 1.21 tag without Pos) of an old entity, or None."""
    pos = old.get("Pos")
    if pos is None or len(pos) != 3 or "id" not in old:
        return None
    new_id = entity_id(str(old["id"]))
    tag = nbtlib.Compound({"id": nbtlib.String(new_id)})
    for key in ("Rotation", "Motion", "Invisible", "NoGravity", "Silent", "Invulnerable", "CustomNameVisible",
                "ShowArms", "Small", "NoBasePlate", "Marker", "Pose", "DisabledSlots", "Fixed",
                "ItemRotation", "ItemDropChance", "Age", "Health", "PersistenceRequired", "NoAI"):
        if key in old:
            tag[key] = old[key]
    if "CustomName" in old and str(old["CustomName"]):
        tag["CustomName"] = text_component(old["CustomName"])
    if new_id.endswith("item_frame") or new_id == "minecraft:painting":
        facing = int(old.get("Facing", old.get("Direction", old.get("Dir", 0))))
        if new_id == "minecraft:painting":
            tag["facing"] = nbtlib.Byte(facing % 4)
            motive = str(old.get("Motive", "kebab"))
            tag["variant"] = nbtlib.String("minecraft:" + (_plain(motive) if not motive.islower() else motive))
        else:
            # Before 1.13 frames hung on one of four sides (south, west, north, east); now 3D.
            tag["Facing"] = nbtlib.Byte((3, 4, 2, 5)[facing % 4])
        if all(k in old for k in ("TileX", "TileY", "TileZ")):
            tag["block_pos"] = nbtlib.IntArray([int(old["TileX"]), int(old["TileY"]), int(old["TileZ"])])
        if "Item" in old:
            item = convert_item(old["Item"])
            if item is not None:
                tag["Item"] = item
    elif new_id == "minecraft:item" and "Item" in old:
        item = convert_item(old["Item"])
        if item is None:
            return None
        tag["Item"] = item
    equipment = {}
    for key, slots in (("ArmorItems", ("feet", "legs", "chest", "head")), ("HandItems", ("mainhand", "offhand")),
                       ("Equipment", ("mainhand", "feet", "legs", "chest", "head"))):
        for slot, item in zip(slots, old.get(key) or ()):
            new = convert_item(item)
            if new is not None:
                equipment[slot] = new
    if equipment:
        tag["equipment"] = nbtlib.Compound(equipment)
    return (float(pos[0]), float(pos[1]), float(pos[2])), tag
