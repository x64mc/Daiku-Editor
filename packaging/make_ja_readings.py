"""Build src/daiku/data/lang/ja_readings.json: readings (hiragana) of the
kanji words in the game's Japanese block and item names, so the block
picker finds 花崗岩 by typing かこうがん.

Only kanji words and their readings are written, never the game's names
themselves (those stay in the player's own Minecraft files).

Developer tool, not part of the editor. Needs pykakasi (pip install pykakasi)
and Minecraft's ja_jp language file (start the game once in Japanese):

    python packaging/make_ja_readings.py [path to pykakasi's folder]
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
KANJI = re.compile(r"[㐀-鿿々]")

# Where the dictionary reads a word wrongly, or splits a compound that is
# read as one word (閃緑 + 岩 would give せんりょくいわ).
OVERRIDES = {
    "閃緑岩": "せんりょくがん", "玄武岩": "げんぶがん", "黒曜石": "こくようせき", "凝灰岩": "ぎょうかいがん",
    "鍾乳石": "しょうにゅうせき", "深層岩": "しんそうがん", "花崗岩": "かこうがん", "安山岩": "あんざんがん",
    "白色": "しろいろ", "赤色": "あかいろ", "緑色": "みどりいろ", "黒色": "くろいろ", "黄緑色": "きみどりいろ",
    "上半": "じょうはん", "下半": "かはん", "富の": "とみの", "生の": "なまの", "生鮭": "なまざけ",
    "剣": "けん", "剥い": "はい", "尖": "とが", "塊": "かたまり", "幹": "みき", "瓶": "びん", "射手": "しゃしゅ",
}


def main():
    if len(sys.argv) > 1:
        sys.path.insert(0, sys.argv[1])
    import pykakasi
    from daiku import game_names
    from daiku.render.minecraft_textures import MinecraftTextures

    game_names.configure(MinecraftTextures._find_client_jar(), "ja")
    table = game_names._load()
    names = [text for key, text in table.items()
             if key.startswith(("block.minecraft.", "item.minecraft.")) and KANJI.search(text)]
    if not names:
        sys.exit("No Japanese names found: start Minecraft once with Japanese chosen")
    kks = pykakasi.kakasi()
    seen = defaultdict(Counter)
    for name in names:
        for part in kks.convert(name):
            word, reading = part["orig"], part["hira"]
            if KANJI.search(word) and reading and reading != word:
                seen[word][reading] += 1
    readings = {word: counts.most_common(1)[0][0] for word, counts in seen.items()}
    readings.update({word: reading for word, reading in OVERRIDES.items()
                     if any(word in name for name in names)})
    readings = dict(sorted(readings.items()))
    out = ROOT / "src" / "daiku" / "data" / "lang" / "ja_readings.json"
    out.write_text(json.dumps(readings, ensure_ascii=False, indent=0, sort_keys=True) + "\n", encoding="utf-8")
    print(f"{len(names)} names, {len(readings)} words -> {out}")


if __name__ == "__main__":
    main()
