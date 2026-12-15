"""Items, enchantments, sign text and container slots, for the friendly
editors of signs and containers (chests, barrels, shulker boxes...).

Names, item ids, icons and enchantment levels come from the installed game
(the 1.21.11 client jar); a small built-in list stands in without it.

Item stacks are kept in the format of the chunk they live in, by its
DataVersion:
  * 1.21.5+ (4325): components, enchantments as {"minecraft:sharpness": 5},
    names as text components in NBT (a plain string is plain text);
  * 1.20.5 - 1.21.4 (3837): components, enchantments under "levels", names
    as JSON text;
  * older: Count (byte) and tag.Enchantments / tag.display.Name.
Only what the editor changes is rewritten; everything else on an item (other
components, damage, lore...) is kept as it was.
"""
from __future__ import annotations

import copy
import io
import json
import zipfile

import nbtlib

COMPONENTS_VERSION = 3837   # 1.20.5: item components
NBT_TEXT_VERSION = 4325     # 1.21.5: text components and flat enchantments in NBT
SIGN_SIDES_VERSION = 3463   # 1.20: front_text / back_text

DYE_COLORS = ("white", "orange", "magenta", "light_blue", "yellow", "lime", "pink", "gray",
              "light_gray", "cyan", "purple", "blue", "brown", "green", "red", "black")
DYE_RGB = {"white": (249, 255, 254), "orange": (249, 128, 29), "magenta": (199, 78, 189),
           "light_blue": (58, 179, 218), "yellow": (254, 216, 61), "lime": (128, 199, 31),
           "pink": (243, 139, 170), "gray": (71, 79, 82), "light_gray": (157, 157, 151),
           "cyan": (22, 156, 156), "purple": (137, 50, 184), "blue": (60, 68, 170),
           "brown": (131, 84, 50), "green": (94, 124, 22), "red": (176, 46, 38), "black": (29, 29, 33)}

FALLBACK_ENCHANTMENTS = {
    "aqua_affinity": 1, "bane_of_arthropods": 5, "binding_curse": 1, "blast_protection": 4, "breach": 4,
    "channeling": 1, "density": 5, "depth_strider": 3, "efficiency": 5, "feather_falling": 4,
    "fire_aspect": 2, "fire_protection": 4, "flame": 1, "fortune": 3, "frost_walker": 2, "impaling": 5,
    "infinity": 1, "knockback": 2, "looting": 3, "loyalty": 3, "luck_of_the_sea": 3, "lunge": 3, "lure": 3,
    "mending": 1, "multishot": 1, "piercing": 4, "power": 5, "projectile_protection": 4, "protection": 4,
    "punch": 2, "quick_charge": 3, "respiration": 3, "riptide": 3, "sharpness": 5, "silk_touch": 1,
    "smite": 5, "soul_speed": 3, "sweeping_edge": 3, "swift_sneak": 3, "thorns": 3, "unbreaking": 3,
    "vanishing_curse": 1, "wind_burst": 3}
FALLBACK_ITEMS = (
    "diamond", "iron_ingot", "gold_ingot", "emerald", "netherite_ingot", "coal", "redstone", "lapis_lazuli",
    "diamond_sword", "diamond_pickaxe", "diamond_axe", "diamond_shovel", "diamond_hoe", "netherite_sword",
    "netherite_pickaxe", "iron_sword", "iron_pickaxe", "bow", "crossbow", "trident", "shield", "arrow",
    "diamond_helmet", "diamond_chestplate", "diamond_leggings", "diamond_boots", "elytra", "totem_of_undying",
    "enchanted_book", "book", "bread", "cooked_beef", "golden_apple", "golden_carrot", "ender_pearl",
    "firework_rocket", "torch", "bucket", "water_bucket", "lava_bucket", "map", "compass", "clock", "name_tag")

# Items that do not stack (64 otherwise; see max_stack).
_SINGLE_SUFFIXES = ("_sword", "_pickaxe", "_axe", "_shovel", "_hoe", "_helmet", "_chestplate", "_leggings",
                    "_boots", "_horse_armor", "_boat", "_raft", "_minecart", "_bucket", "_shulker_box",
                    "_spear", "_harness", "_bundle", "_banner_pattern", "_bed", "_nautilus_armor")
_SINGLE = {"bow", "crossbow", "trident", "shield", "elytra", "totem_of_undying", "enchanted_book",
           "writable_book", "potion", "splash_potion", "lingering_potion", "minecart",
           "saddle", "fishing_rod", "carrot_on_a_stick", "warped_fungus_on_a_stick", "flint_and_steel",
           "shears", "brush", "mace", "spyglass", "goat_horn", "cake", "bundle",
           "shulker_box", "turtle_helmet", "wolf_armor", "knowledge_book", "debug_stick", "suspicious_stew",
           "mushroom_stew", "rabbit_stew", "beetroot_soup", "milk_bucket"}
_SIXTEEN = {"ender_pearl", "snowball", "egg", "blue_egg", "brown_egg", "bucket", "honey_bottle",
            "armor_stand", "written_book"}
_SIXTEEN_SUFFIXES = ("_sign", "_hanging_sign", "_banner")


def max_stack(item_id: str, raw=None) -> int:
    """How many of the item one slot holds (the game refuses more)."""
    try:
        return int(raw["components"]["minecraft:max_stack_size"])
    except (TypeError, KeyError, ValueError):
        pass
    name = item_id.partition(":")[2] or item_id
    if name in _SIXTEEN or name.endswith(_SIXTEEN_SUFFIXES):
        return 16
    if name in _SINGLE or name.startswith("music_disc_") or name.endswith(_SINGLE_SUFFIXES):
        return 1
    return 64


# ---------------------------------------------------------------- text components

def _component_text(value) -> str:
    """Plain text of a text component (a JSON-like value)."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(_component_text(v) for v in value)
    if isinstance(value, dict):
        if set(value) == {""}:
            # A list of mixed types is saved as compounds, each other value
            # wrapped as {"": value} (1.21.5+).
            return _component_text(value[""])
        text = value.get("text", "")
        if not isinstance(text, str):
            text = str(text)
        if not text and "translate" in value:
            text = str(value.get("fallback", value["translate"]))
        return text + "".join(_component_text(v) for v in value.get("extra", ()) or ())
    return "" if value is None else str(value)


def text_of(tag, json_text: bool) -> str:
    """The plain text of a stored text component: JSON in a string (before
    1.21.5) or NBT (1.21.5+, where a string is the text itself)."""
    if tag is None:
        return ""
    if isinstance(tag, nbtlib.String) and json_text:
        try:
            return _component_text(json.loads(str(tag)))
        except ValueError:
            return str(tag)
    if isinstance(tag, nbtlib.String):
        return str(tag)
    unpacked = tag.unpack() if hasattr(tag, "unpack") else tag
    return _component_text(unpacked)


def text_tag(text: str, json_text: bool):
    """A plain text component, stored the way the chunk's version expects."""
    return nbtlib.String(json.dumps(text, ensure_ascii=False) if json_text else text)


# ---------------------------------------------------------------- signs

class SignSide:
    __slots__ = ("lines", "color", "glowing", "raw")

    def __init__(self, lines, color, glowing, raw):
        self.lines, self.color, self.glowing, self.raw = lines, color, glowing, raw


def is_sign(block_entity) -> bool:
    return str(block_entity.get("id", "")).endswith(("sign", "hanging_sign"))


def read_sign(tag, data_version):
    """(front SignSide, back SignSide or None, waxed)."""
    json_text = data_version < NBT_TEXT_VERSION
    if "front_text" in tag or data_version >= SIGN_SIDES_VERSION:
        sides = []
        for key in ("front_text", "back_text"):
            side = tag.get(key) or nbtlib.Compound()
            messages = list(side.get("messages") or ())
            raw = (messages + [None] * 4)[:4]
            lines = [text_of(m, json_text) for m in raw]
            sides.append(SignSide(lines, str(side.get("color", "black")), bool(int(side.get("has_glowing_text", 0))),
                                  raw))
        return sides[0], sides[1], bool(int(tag.get("is_waxed", 0)))
    raw = [tag.get(f"Text{i}") for i in range(1, 5)]
    front = SignSide([text_of(m, True) for m in raw], str(tag.get("Color", "black")),
                     bool(int(tag.get("GlowingText", 0))), raw)
    return front, None, False


def write_sign(tag, data_version, front, back, waxed):
    """A copy of the sign's tag with the edited text. Lines whose text did not
    change keep their stored component (colours, links stay)."""
    json_text = data_version < NBT_TEXT_VERSION
    new = copy.deepcopy(tag)
    old_front, old_back, _waxed = read_sign(tag, data_version)

    def messages(side, old):
        out = []
        for i in range(4):
            if old.raw[i] is not None and side.lines[i] == old.lines[i]:
                out.append(old.raw[i])
            else:
                out.append(text_tag(side.lines[i], json_text))
        return out
    if old_back is not None:
        for key, side, old in (("front_text", front, old_front), ("back_text", back, old_back)):
            compound = copy.deepcopy(new.get(key)) if key in new else nbtlib.Compound()
            lines = messages(side, old)
            if all(isinstance(m, nbtlib.String) for m in lines):
                compound["messages"] = nbtlib.List[nbtlib.String](lines)
            else:
                # One NBT list holds one type: plain lines become {text:...}
                # next to styled ones (the same text component).
                compound["messages"] = nbtlib.List[nbtlib.Compound](
                    [m if isinstance(m, nbtlib.Compound) else nbtlib.Compound({"text": nbtlib.String(text_of(m, json_text))})
                     for m in lines])
            compound["color"] = nbtlib.String(side.color)
            compound["has_glowing_text"] = nbtlib.Byte(1 if side.glowing else 0)
            new[key] = compound
        new["is_waxed"] = nbtlib.Byte(1 if waxed else 0)
    else:
        for i, message in enumerate(messages(front, old_front)):
            new[f"Text{i + 1}"] = message
        new["Color"] = nbtlib.String(front.color)
        new["GlowingText"] = nbtlib.Byte(1 if front.glowing else 0)
    return new


# ---------------------------------------------------------------- containers

CONTAINER_SLOTS = {  # block entity id -> (slots, columns, slot labels)
    "chest": (27, 9, None), "trapped_chest": (27, 9, None), "barrel": (27, 9, None),
    "shulker_box": (27, 9, None), "dispenser": (9, 3, None), "dropper": (9, 3, None), "crafter": (9, 3, None),
    "hopper": (5, 5, None), "furnace": (3, 3, ("Input", "Fuel", "Result")),
    "blast_furnace": (3, 3, ("Input", "Fuel", "Result")), "smoker": (3, 3, ("Input", "Fuel", "Result")),
    "brewing_stand": (5, 5, ("Bottle", "Bottle", "Bottle", "Ingredient", "Fuel")),
    "chiseled_bookshelf": (6, 3, None), "campfire": (4, 4, None), "soul_campfire": (4, 4, None),
    "chest_minecart": (27, 9, None), "hopper_minecart": (5, 5, None),
}


def is_container(tag) -> bool:
    name = str(tag.get("id", "")).partition(":")[2]
    return name in CONTAINER_SLOTS or isinstance(tag.get("Items"), nbtlib.List)


def container_layout(tag):
    """(slot count, columns, labels) for this container."""
    name = str(tag.get("id", "")).partition(":")[2]
    if name in CONTAINER_SLOTS:
        return CONTAINER_SLOTS[name]
    used = [int(item.get("Slot", 0)) for item in tag.get("Items") or ()]
    count = max([27] + [s + 1 for s in used])
    return count, 9, None


class ItemStack:
    """One slot's item, as the editor shows it."""
    __slots__ = ("id", "count", "name", "enchantments", "raw")

    def __init__(self, item_id, count=1, name="", enchantments=None, raw=None):
        self.id, self.count, self.name = item_id, count, name
        self.enchantments = list(enchantments or [])  # [(id, level)]
        self.raw = raw

    def copy(self):
        return ItemStack(self.id, self.count, self.name, list(self.enchantments), self.raw)

    def enchant_key(self):
        name = self.id.partition(":")[2]
        return "stored_enchantments" if name == "enchanted_book" else "enchantments"


def _ench_id(name):
    name = str(name)
    return name if ":" in name else "minecraft:" + name


def read_item(item, data_version) -> ItemStack:
    item_id = str(item.get("id", "minecraft:air"))
    stack = ItemStack(item_id, raw=item)
    if data_version >= COMPONENTS_VERSION or "components" in item or "count" in item:
        stack.count = int(item.get("count", 1))
        components = item.get("components") or {}
        json_text = data_version < NBT_TEXT_VERSION
        stack.name = text_of(components.get("minecraft:custom_name"), json_text) \
            if "minecraft:custom_name" in components else ""
        enchants = components.get("minecraft:" + stack.enchant_key())
        if enchants is not None:
            levels = enchants.get("levels", enchants) if isinstance(enchants, nbtlib.Compound) else {}
            stack.enchantments = [(_ench_id(k), int(v)) for k, v in levels.items()
                                  if k not in ("show_in_tooltip",)]
    else:
        stack.count = int(item.get("Count", 1))
        tag = item.get("tag") or {}
        display = tag.get("display") or {}
        stack.name = text_of(display.get("Name"), True) if "Name" in display else ""
        key = "StoredEnchantments" if stack.enchant_key() == "stored_enchantments" else "Enchantments"
        stack.enchantments = [(_ench_id(e.get("id", "")), int(e.get("lvl", 1))) for e in tag.get(key) or ()]
    return stack


def write_item(stack: ItemStack, slot: int, data_version):
    """The item's NBT: the original with id, count, name and enchantments
    set, in the format of this DataVersion."""
    old = read_item(stack.raw, data_version) if stack.raw is not None else None
    item = copy.deepcopy(stack.raw) if stack.raw is not None else nbtlib.Compound()
    item["Slot"] = nbtlib.Byte(slot)
    item["id"] = nbtlib.String(stack.id)
    modern = data_version >= COMPONENTS_VERSION
    if modern:
        item.pop("Count", None)
        item["count"] = nbtlib.Int(stack.count)
        components = item.get("components")
        components = copy.deepcopy(components) if components is not None else nbtlib.Compound()
        if old is None or stack.name != old.name:
            if stack.name:
                components["minecraft:custom_name"] = text_tag(stack.name, data_version < NBT_TEXT_VERSION)
            else:
                components.pop("minecraft:custom_name", None)
        if old is None or stack.enchantments != old.enchantments or stack.enchant_key() != old.enchant_key():
            for key in ("minecraft:enchantments", "minecraft:stored_enchantments"):
                if old is not None and key == "minecraft:" + old.enchant_key():
                    components.pop(key, None)
            if stack.enchantments:
                levels = nbtlib.Compound({e: nbtlib.Int(level) for e, level in stack.enchantments})
                if data_version >= NBT_TEXT_VERSION:
                    components["minecraft:" + stack.enchant_key()] = levels
                else:
                    components["minecraft:" + stack.enchant_key()] = nbtlib.Compound({"levels": levels})
        if components:
            item["components"] = components
        else:
            item.pop("components", None)
    else:
        item.pop("count", None)
        item["Count"] = nbtlib.Byte(stack.count)
        tag = copy.deepcopy(item.get("tag")) if "tag" in item else nbtlib.Compound()
        if old is None or stack.name != old.name:
            display = tag.get("display") or nbtlib.Compound()
            if stack.name:
                display["Name"] = text_tag(stack.name, True)
            else:
                display.pop("Name", None)
            if display:
                tag["display"] = display
            else:
                tag.pop("display", None)
        if old is None or stack.enchantments != old.enchantments:
            key = "StoredEnchantments" if stack.enchant_key() == "stored_enchantments" else "Enchantments"
            if stack.enchantments:
                tag[key] = nbtlib.List[nbtlib.Compound]([
                    nbtlib.Compound({"id": nbtlib.String(e), "lvl": nbtlib.Short(level)})
                    for e, level in stack.enchantments])
            else:
                tag.pop(key, None)
        if tag:
            item["tag"] = tag
        else:
            item.pop("tag", None)
    return item


def read_container(tag, data_version):
    """{slot: ItemStack} of a container's Items."""
    out = {}
    for item in tag.get("Items") or ():
        stack = read_item(item, data_version)
        if stack.id not in ("minecraft:air", "air"):
            out[int(item.get("Slot", 0))] = stack
    return out


def write_container(tag, slots, data_version):
    """A copy of the container's tag with Items rebuilt from ``slots``."""
    new = copy.deepcopy(tag)
    items = [write_item(stack, slot, data_version) for slot, stack in sorted(slots.items())
             if stack is not None and stack.count > 0]
    if items or "Items" in tag:
        new["Items"] = nbtlib.List[nbtlib.Compound](items)
    return new


# ---------------------------------------------------------------- the game's data

class ItemCatalog:
    """Item ids, English names, enchantments and icon images, read once from
    the client jar (lazily: the first friendly editor opened pays for it)."""

    def __init__(self, jar_path, block_ids=()):
        self.jar_path = jar_path
        self.block_ids = set(block_ids)
        self.items = []
        self.names = {}
        self.enchantments = {}  # id -> max level
        self._icon_paths = {}  # item id -> texture path, or "block:<id>"
        self._loaded = False

    def load(self):
        if self._loaded:
            return self
        self._loaded = True
        try:
            if self.jar_path is None:
                raise OSError("no client jar")
            with zipfile.ZipFile(self.jar_path) as archive:
                names = archive.namelist()
                lang = json.loads(archive.read("assets/minecraft/lang/en_us.json"))
                for path in names:
                    if path.startswith("assets/minecraft/items/") and path.endswith(".json"):
                        self.items.append("minecraft:" + path.rsplit("/", 1)[1][:-5])
                    elif path.startswith("data/minecraft/enchantment/") and path.endswith(".json"):
                        try:
                            data = json.loads(archive.read(path))
                            self.enchantments["minecraft:" + path.rsplit("/", 1)[1][:-5]] = int(data.get("max_level", 1))
                        except (ValueError, KeyError):
                            pass
                for item in self.items:
                    name = item.partition(":")[2]
                    self.names[item] = lang.get(f"item.minecraft.{name}") or lang.get(f"block.minecraft.{name}") \
                        or _title(name)
                for enchant in self.enchantments:
                    self.names[enchant] = lang.get(f"enchantment.minecraft.{enchant.partition(':')[2]}") \
                        or _title(enchant.partition(":")[2])
                self._archive_names = set(names)
            self._read_japanese()
        except (OSError, KeyError, ValueError, zipfile.BadZipFile):
            self.items = sorted(set("minecraft:" + n for n in FALLBACK_ITEMS) | self.block_ids)
            self.enchantments = {"minecraft:" + k: v for k, v in FALLBACK_ENCHANTMENTS.items()}
            self._archive_names = set()
        if not self.enchantments:
            self.enchantments = {"minecraft:" + k: v for k, v in FALLBACK_ENCHANTMENTS.items()}
        self.items = sorted(set(self.items) - {"minecraft:air"})
        return self

    def _read_japanese(self):
        """Japanese names from the game's downloaded assets (not in the jar),
        so items can be searched in Japanese too."""
        self.ja_names = {}
        try:
            minecraft = self.jar_path.parents[2]
            version = json.loads(self.jar_path.with_suffix(".json").read_text(encoding="utf-8"))
            index = json.loads((minecraft / "assets" / "indexes" / f"{version['assetIndex']['id']}.json")
                               .read_text(encoding="utf-8"))
            digest = index["objects"]["minecraft/lang/ja_jp.json"]["hash"]
            lang = json.loads((minecraft / "assets" / "objects" / digest[:2] / digest).read_text(encoding="utf-8"))
        except (OSError, KeyError, ValueError, IndexError, TypeError):
            return
        for item in self.items:
            name = item.partition(":")[2]
            text = lang.get(f"item.minecraft.{name}") or lang.get(f"block.minecraft.{name}")
            if text:
                self.ja_names[item] = text
        for enchant in self.enchantments:
            text = lang.get(f"enchantment.minecraft.{enchant.partition(':')[2]}")
            if text:
                self.ja_names[enchant] = text

    def name(self, item_id) -> str:
        return self.names.get(item_id) or _title(item_id.partition(":")[2] or item_id)

    def japanese(self, item_id) -> str:
        return getattr(self, "ja_names", {}).get(item_id, "")

    def search(self, query, pool=None):
        query = query.strip().lower()
        pool = self.items if pool is None else pool
        if not query:
            return list(pool)
        kana = _katakana(query)
        return [i for i in pool if query in i or query in self.name(i).lower()
                or kana in _katakana(self.japanese(i))]

    def icon_source(self, item_id):
        """("texture", png bytes) for a flat item, ("block", id) for a block
        item, or None."""
        self.load()
        if item_id in self._icon_paths:
            path = self._icon_paths[item_id]
        else:
            path = self._resolve_icon(item_id)
            self._icon_paths[item_id] = path
        if path is None:
            return None
        if path.startswith("block:"):
            return ("block", path[6:])
        try:
            with zipfile.ZipFile(self.jar_path) as archive:
                return ("texture", archive.read(path))
        except (OSError, KeyError, zipfile.BadZipFile):
            return None

    def _resolve_icon(self, item_id):
        name = item_id.partition(":")[2]
        guess = f"assets/minecraft/textures/item/{name}.png"
        if guess in self._archive_names:
            return guess
        try:
            with zipfile.ZipFile(self.jar_path) as archive:
                definition = json.loads(archive.read(f"assets/minecraft/items/{name}.json"))
                model = _first_model(definition.get("model"))
                for _ in range(6):
                    if model is None:
                        break
                    model = model.replace("minecraft:", "")
                    if model.startswith("block/"):
                        return f"block:{item_id}" if item_id in self.block_ids else None
                    data = json.loads(archive.read(f"assets/minecraft/models/{model}.json"))
                    layer = (data.get("textures") or {}).get("layer0")
                    if layer:
                        path = f"assets/minecraft/textures/{layer.replace('minecraft:', '')}.png"
                        return path if path in self._archive_names else None
                    model = data.get("parent")
        except (OSError, KeyError, ValueError, zipfile.BadZipFile):
            pass
        return f"block:{item_id}" if item_id in self.block_ids else None


def _first_model(node):
    if isinstance(node, dict):
        if isinstance(node.get("model"), str):
            return node["model"]
        for key in ("base", "model", "fallback", "on_true", "on_false"):
            found = _first_model(node.get(key))
            if found:
                return found
        for key in ("cases", "entries", "models"):
            for entry in node.get(key) or ():
                found = _first_model(entry)
                if found:
                    return found
    elif isinstance(node, list):
        for entry in node:
            found = _first_model(entry)
            if found:
                return found
    return None


_HIRAGANA = {code: code + 0x60 for code in range(0x3041, 0x3097)}


def _katakana(text):
    """Hiragana as katakana, so だいや finds ダイヤ."""
    return text.translate(_HIRAGANA)


def _title(name):
    return name.replace("_", " ").title()


def png_surface(data):
    """The first 16x16 frame of an item texture as a pygame surface."""
    import pygame
    image = pygame.image.load(io.BytesIO(data), "item.png")
    try:
        image = image.convert_alpha()
    except pygame.error:
        pass
    w = image.get_width()
    if image.get_height() > w:
        image = image.subsurface((0, 0, w, w)).copy()
    return image
