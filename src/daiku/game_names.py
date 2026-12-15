"""Names of blocks, items, mobs and biomes in the UI language, from the
game's own language files: en_us inside the client jar, the others in the
launcher's downloaded assets (.minecraft/assets, found through the
version's asset index). Nothing is bundled; without the files the editor
falls back to names made from the ids ("grass_block" -> "Grass Block")."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

# UI language code -> the game's language file
GAME_LANGUAGE = {"en": "en_us", "ja": "ja_jp", "zh": "zh_cn", "ko": "ko_kr", "de": "de_de", "fr": "fr_fr",
                 "es": "es_es", "it": "it_it", "pt": "pt_br", "ru": "ru_ru"}

_jar: Path | None = None
_code = "en"
_table: dict | None = None


def configure(jar_path, code: str) -> None:
    """Use this client jar and UI language (read on first use)."""
    global _jar, _code, _table
    jar_path = Path(jar_path) if jar_path else None
    if jar_path != _jar or code != _code:
        _jar, _code, _table = jar_path, code, None


def _load() -> dict:
    global _table
    if _table is not None:
        return _table
    _table = {}
    if _jar is None:
        return _table
    game_code = GAME_LANGUAGE.get(_code, "en_us")
    try:
        if game_code == "en_us":
            with zipfile.ZipFile(_jar) as archive:
                _table = json.loads(archive.read("assets/minecraft/lang/en_us.json"))
        else:
            minecraft = _jar.parents[2]
            version = json.loads(_jar.with_suffix(".json").read_text(encoding="utf-8"))
            index = json.loads((minecraft / "assets" / "indexes" / f"{version['assetIndex']['id']}.json")
                               .read_text(encoding="utf-8"))
            digest = index["objects"][f"minecraft/lang/{game_code}.json"]["hash"]
            _table = json.loads((minecraft / "assets" / "objects" / digest[:2] / digest).read_text(encoding="utf-8"))
    except (OSError, KeyError, ValueError, IndexError, TypeError, zipfile.BadZipFile):
        _table = {}
    return _table


def _lookup(kinds, resource_id: str):
    name = resource_id.partition(":")[2] or resource_id
    table = _load()
    for kind in kinds:
        text = table.get(f"{kind}.minecraft.{name}")
        if text:
            return text
    return None


def block(block_id: str):
    return _lookup(("block", "item"), block_id)


def item(item_id: str):
    return _lookup(("item", "block"), item_id)


def entity(entity_id: str):
    return _lookup(("entity",), entity_id)


def effect(effect_id: str):
    return _lookup(("effect",), effect_id)


def biome(biome_id: str):
    return _lookup(("biome",), biome_id)
