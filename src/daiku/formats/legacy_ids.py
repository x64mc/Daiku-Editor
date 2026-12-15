"""Pre-1.13 numeric block IDs (MCEdit's .schematic) <-> current block states.

Minecraft converts old worlds with a table built into the game (the 1.13
"flattening"). Rather than ship a copy of it, the table is read at run time
from the Minecraft client jar the player already has (the same jar the
textures come from), by following the class's bytecode: each entry is
``register(id << 4 | data, newState, oldStates...)``.

Later renames (grass -> short_grass, sign -> oak_sign...) are applied on top
so the result is a 1.21 block state.
"""
from __future__ import annotations

import json
import os
import struct
import zipfile
from functools import lru_cache
from pathlib import Path

from daiku.world.chunk import BlockState

# Renames since the 1.13 flattening, for blocks that existed before it.
RENAMES = {
    "minecraft:grass": "minecraft:short_grass",          # 1.20.3
    "minecraft:grass_path": "minecraft:dirt_path",       # 1.17
    "minecraft:sign": "minecraft:oak_sign",              # 1.14
    "minecraft:wall_sign": "minecraft:oak_wall_sign",    # 1.14
    "minecraft:stone_slab": "minecraft:smooth_stone_slab",  # 1.14 (1.13's stone slab)
    "minecraft:chain": "minecraft:iron_chain",           # 1.21.9
    "minecraft:melon_block": "minecraft:melon",          # 1.13 pre-release names
    "minecraft:mob_spawner": "minecraft:spawner",
    "minecraft:portal": "minecraft:nether_portal",
}
for _wood in ("oak", "spruce", "birch", "jungle", "acacia", "dark_oak"):  # 1.13 pre-release names
    RENAMES[f"minecraft:{_wood}_bark"] = f"minecraft:{_wood}_wood"
    RENAMES[f"minecraft:stripped_{_wood}_bark"] = f"minecraft:stripped_{_wood}_wood"
_WALLS = ("_wall",)


def modernize(state: BlockState) -> BlockState:
    """Bring a block state from an older version (1.13+) up to date."""
    name = RENAMES.get(state.name, state.name)
    props = dict(state.properties)
    if name == "minecraft:cauldron" and props.get("level", "0") != "0":
        name = "minecraft:water_cauldron"  # 1.17
    elif name == "minecraft:cauldron":
        props.pop("level", None)
    if name.endswith("_leaves") and "decayable" in props:
        # The flattening's leaves (decayable, check_decay) as 1.13 released
        # them: placed by hand = persistent; distance is worked out from the
        # logs around them (editing.shapes), as LeavesFix does.
        props["persistent"] = "false" if props.pop("decayable") == "true" else "true"
        props.pop("check_decay", None)
        props.setdefault("distance", "7")
    if name.endswith(_WALLS) and props.get("east") in ("true", "false"):  # 1.16 walls
        for side in ("east", "west", "north", "south"):
            if side in props:
                props[side] = "low" if props[side] == "true" else "none"
    if name == state.name and props == dict(state.properties):
        return state
    return BlockState(name, tuple(sorted(props.items())))


# ---- Reading the table out of the client jar ----

_MARKERS = (b"minecraft:polished_granite", b"smooth_granite", b"%%FILTER_ME%%")


def _find_jar() -> Path | None:
    """The jar the textures come from (MinecraftTextures._find_client_jar),
    asked for without that module: it brings pygame and OpenGL with it, a
    quarter of a second in a mesh worker that needs neither."""
    from daiku import versions
    jar = versions.newest_supported_jar()
    return jar.path if jar is not None else None


def _read_class(data: bytes):
    """Constant pool and static methods' code of a class file."""
    pos = 10
    count = struct.unpack_from(">H", data, 8)[0]
    pool = [None] * count
    i = 1
    while i < count:
        tag = data[pos]
        pos += 1
        if tag == 1:
            length = struct.unpack_from(">H", data, pos)[0]
            pool[i] = ("utf8", data[pos + 2:pos + 2 + length].decode("utf-8", "replace"))
            pos += 2 + length
        elif tag in (3, 4):
            pool[i] = ("int", struct.unpack_from(">i", data, pos)[0]) if tag == 3 else ("float", None)
            pos += 4
        elif tag in (5, 6):
            pool[i] = ("wide", None)
            pos += 8
            i += 1
        elif tag in (7, 8, 16, 19, 20):
            pool[i] = ({7: "class", 8: "string"}.get(tag, "other"), struct.unpack_from(">H", data, pos)[0])
            pos += 2
        elif tag in (9, 10, 11, 12, 17, 18):
            pool[i] = ({9: "field", 10: "method", 11: "method", 12: "nat"}.get(tag, "other"),
                       struct.unpack_from(">HH", data, pos))
            pos += 4
        elif tag == 15:
            pool[i] = ("other", None)
            pos += 3
        else:
            raise ValueError(f"unknown constant tag {tag}")
        i += 1
    this_class = pool[pool[struct.unpack_from(">H", data, pos + 2)[0]][1]][1]
    pos += 6
    interfaces = struct.unpack_from(">H", data, pos)[0]
    pos += 2 + 2 * interfaces

    def skip_members(pos, keep):
        n = struct.unpack_from(">H", data, pos)[0]
        pos += 2
        found = []
        for _ in range(n):
            access, name, desc, attributes = struct.unpack_from(">HHHH", data, pos)
            pos += 8
            for _ in range(attributes):
                attr_name, length = struct.unpack_from(">HI", data, pos)
                if keep and pool[attr_name][1] == "Code":
                    code_length = struct.unpack_from(">I", data, pos + 10)[0]
                    found.append((pool[name][1], pool[desc][1], data[pos + 14:pos + 14 + code_length]))
                pos += 6 + length
        return pos, found

    pos, _ = skip_members(pos, False)
    _, methods = skip_members(pos, True)
    return this_class, pool, methods


def _arg_count(desc: str) -> tuple[int, str]:
    args, i = 0, 1
    while desc[i] != ")":
        while desc[i] == "[":
            i += 1
        i = desc.index(";", i) + 1 if desc[i] == "L" else i + 1
        args += 1
    return args, desc[i + 1:]


def _interpret(this_class, pool, desc_of_register, code, out, statics, puts=None):
    """Run a static initialiser-like method far enough to see its calls."""
    def member(index):
        class_index, nat = pool[index][1]
        owner = pool[pool[class_index][1]][1]
        name_index, desc_index = pool[nat][1]
        return owner, pool[name_index][1], pool[desc_index][1]

    def constant(index):
        kind, value = pool[index]
        if kind == "string":
            return pool[value][1]
        return value if kind == "int" else None

    stack, local, pc = [], {}, 0
    while pc < len(code):
        op = code[pc]
        if op == 0x01:
            stack.append(None); pc += 1
        elif 0x02 <= op <= 0x08:
            stack.append(op - 0x03); pc += 1
        elif op == 0x10:
            stack.append(struct.unpack_from(">b", code, pc + 1)[0]); pc += 2
        elif op == 0x11:
            stack.append(struct.unpack_from(">h", code, pc + 1)[0]); pc += 3
        elif op == 0x12:
            stack.append(constant(code[pc + 1])); pc += 2
        elif op == 0x13:
            stack.append(constant(struct.unpack_from(">H", code, pc + 1)[0])); pc += 3
        elif op in (0x15, 0x19):
            stack.append(local.get(code[pc + 1])); pc += 2
        elif 0x1a <= op <= 0x1d or 0x2a <= op <= 0x2d:
            stack.append(local.get((op - 0x1a) % 16 if op <= 0x1d else op - 0x2a)); pc += 1
        elif op in (0x36, 0x3a):
            local[code[pc + 1]] = stack.pop(); pc += 2
        elif 0x3b <= op <= 0x3e or 0x4b <= op <= 0x4e:
            local[op - 0x3b if op <= 0x3e else op - 0x4b] = stack.pop(); pc += 1
        elif op == 0x53:  # aastore
            value, index, array = stack.pop(), stack.pop(), stack.pop()
            if isinstance(array, list) and isinstance(index, int) and 0 <= index < len(array):
                array[index] = value
            pc += 1
        elif op == 0x57:
            stack.pop(); pc += 1
        elif op == 0x59:
            stack.append(stack[-1]); pc += 1
        elif op == 0xbd:  # anewarray
            n = stack.pop()
            stack.append([None] * n if isinstance(n, int) and 0 <= n < 1 << 16 else None); pc += 3
        elif op == 0xbb:  # new
            stack.append(None); pc += 3
        elif op == 0xb2:  # getstatic: shared property maps live in fields
            stack.append(statics.get(member(struct.unpack_from(">H", code, pc + 1)[0])[1:])); pc += 3
        elif op == 0xb3:
            statics[member(struct.unpack_from(">H", code, pc + 1)[0])[1:]] = stack.pop(); pc += 3
        elif op in (0xb6, 0xb7, 0xb8, 0xb9):
            owner, name, desc = member(struct.unpack_from(">H", code, pc + 1)[0])
            pc += 5 if op == 0xb9 else 3
            count, returns = _arg_count(desc)
            args = [stack.pop() for _ in range(count)][::-1]
            if op != 0xb8:
                stack.pop()
            result = None
            if owner == "java/util/Map" and name == "of":
                result = {str(args[k]): str(args[k + 1]) for k in range(0, len(args), 2)}
            elif owner == "java/util/Map" and name == "entry":
                result = (str(args[0]), str(args[1]))
            elif owner == "java/util/Map" and name == "ofEntries":
                result = dict(entry for entry in (args[0] or ()) if entry)
            elif owner == this_class and returns.startswith("Lcom/mojang/serialization/Dynamic"):
                if args and isinstance(args[0], str):
                    result = (args[0], args[1] if len(args) > 1 and isinstance(args[1], dict) else {})
            elif owner == this_class and desc == desc_of_register:
                if isinstance(args[0], int) and isinstance(args[1], tuple):
                    out.append((args[0], args[1], [a for a in (args[2] or ()) if a]))
            elif puts is not None and name == "put" and len(args) == 2 \
                    and isinstance(args[0], (int, str)) and isinstance(args[1], str):
                puts.append((args[0], args[1]))
            if returns != "V":
                stack.append(result)
        elif op == 0xba:  # invokedynamic (lambdas): pops its arguments
            _bootstrap, nat = pool[struct.unpack_from(">H", code, pc + 1)[0]][1]
            count, returns = _arg_count(pool[pool[nat][1][1]][1])
            del stack[len(stack) - count:]
            if returns != "V":
                stack.append(None)
            pc += 5
        elif op == 0xc0:  # checkcast
            pc += 3
        elif op in (0xb0, 0xb1):
            return
        else:
            return  # not a simple table method


def flattening_table(jar_path: str | None = None):
    """{id << 4 | data: BlockState (current)} from the client jar, or {} when
    the jar cannot be found or read."""
    return _flattening_data(jar_path)[0]


def legacy_block_names(jar_path: str | None = None):
    """{pre-1.13 block name ("minecraft:wool"): numeric id}."""
    return _flattening_data(jar_path)[1]


def _scan_jar(jar_path, markers, min_size=0):
    """The first class file in the jar holding every marker, or None."""
    jar_path = jar_path or _find_jar()
    if not jar_path:
        return None
    try:
        with zipfile.ZipFile(jar_path) as archive:
            for name in archive.namelist():
                if not name.endswith(".class") or archive.getinfo(name).file_size < min_size:
                    continue
                data = archive.read(name)
                if all(marker in data for marker in markers):
                    return data
    except (OSError, zipfile.BadZipFile):
        return None
    return None


@lru_cache(maxsize=2)
def _flattening_data(jar_path: str | None = None):
    jar = jar_path or _find_jar()
    if not jar:
        return {}, {}
    stamp = _jar_stamp(jar)
    entries = _noted_entries(jar, stamp)
    if entries is None:
        try:
            data = _scan_jar(jar, _MARKERS, 100_000)
            entries = _entries_of_class(data) if data else []
        except (ValueError, struct.error, IndexError):
            return {}, {}
        if entries and stamp is not None:
            _note_entries(jar, stamp, entries)
    return _table_from_entries(entries)


def prepare() -> None:
    """Read the table now if an earlier run left it in the notes: a mesh
    worker waiting in the editor's menu does, so that the first chunks of an
    older world do not wait for it. (Not from the jar: that takes a third of
    a second, for a table a newer world never asks for.)"""
    jar = _find_jar()
    if jar and _noted_entries(jar, _jar_stamp(jar)) is not None:
        _flattening_data(None)


def _entries_of_class(data: bytes) -> list:
    """The table as the class registers it: [[id << 4 | data, new name,
    {property: value}, [old names]]]."""
    this_class, pool, methods = _read_class(data)
    register = "(ILcom/mojang/serialization/Dynamic;[Lcom/mojang/serialization/Dynamic;)V"
    found, statics = [], {}
    methods.sort(key=lambda m: m[0] != "<clinit>")  # it sets the shared fields
    for _name, _desc, code in methods:
        _interpret(this_class, pool, register, code, found, statics)
    return [[key, name, dict(props), [old[0] for old in olds if isinstance(old, tuple) and isinstance(old[0], str)]]
            for key, (name, props), olds in found]


def _table_from_entries(entries: list):
    table, names = {}, {}
    for key, name, props, olds in entries:
        for old in olds:
            names.setdefault(old, key >> 4)
        if "%%FILTER_ME%%" in name or not name.startswith("minecraft:"):
            continue
        state = modernize(BlockState(name, tuple(sorted((k, v) for k, v in props.items()))))
        table.setdefault(key, state)
    return table, names


def _table_from_class(data: bytes):
    return _table_from_entries(_entries_of_class(data))


# ---- What the jar's table holds, kept between runs ----
#
# Finding the table's class in the jar (its index has ten thousand entries)
# and following its bytecode takes a third of a second, in the editor and
# again in each mesh worker: an older world's first chunks waited for that.
# The entries are kept as the class has them (the renames since are applied
# as they are read), so only another jar or another reader makes them stale.

_NOTES_READER = 1  # count up when _interpret or _entries_of_class read the class differently


def _jar_stamp(jar_path) -> list | None:
    try:
        info = Path(jar_path).stat()
    except OSError:
        return None
    return [info.st_size, info.st_mtime_ns]


def _notes_file() -> Path:
    from daiku.recent import settings_directory
    return settings_directory() / "legacy_blocks.json"


def _notes_key(jar_path, stamp) -> list:
    from daiku import __version__
    return [__version__, _NOTES_READER, str(jar_path), stamp]


def _noted_entries(jar_path, stamp) -> list | None:
    """The entries the last run read from this very jar, else None."""
    if stamp is None:
        return None
    try:
        data = json.loads(_notes_file().read_text(encoding="utf-8"))
        if data.get("key") != _notes_key(jar_path, stamp):
            return None
        entries = data["entries"]
        for key, name, props, olds in entries:
            if not (isinstance(key, int) and isinstance(name, str) and isinstance(props, dict)
                    and all(isinstance(value, str) for value in props.values())
                    and isinstance(olds, list) and all(isinstance(old, str) for old in olds)):
                return None
        return entries if entries else None
    except (OSError, ValueError, AttributeError, KeyError, TypeError):
        return None


def _note_entries(jar_path, stamp, entries: list) -> None:
    target = _notes_file()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        draft = target.with_name(f"{target.name}.{os.getpid()}.tmp")  # (the workers may write theirs too)
        draft.write_text(json.dumps({"key": _notes_key(jar_path, stamp), "entries": entries},
                                    separators=(",", ":")), encoding="utf-8")
        try:
            os.replace(draft, target)
        except OSError:
            draft.unlink(missing_ok=True)
    except OSError:
        pass  # the next run reads the jar again


def _class_puts(data: bytes):
    """Every map.put(key, "value") with constant arguments in a class."""
    this_class, pool, methods = _read_class(data)
    puts, statics = [], {}
    methods.sort(key=lambda m: m[0] != "<clinit>")
    for _name, _desc, code in methods:
        try:
            _interpret(this_class, pool, "", code, [], statics, puts)
        except (IndexError, KeyError, TypeError, struct.error):
            continue
    return puts


@lru_cache(maxsize=2)
def item_tables(jar_path: str | None = None):
    """Pre-1.13 items, from the game's own data fixers in the client jar:
    ({numeric id: "minecraft:name"} (ItemIdFix),
     {"minecraft:name.damage": "minecraft:new_name"} (the 1.13 item flattening))."""
    try:
        ids = _scan_jar(jar_path, (b"minecraft:iron_shovel", b"minecraft:record_wait"))
        numeric = {k: v for k, v in _class_puts(ids) if isinstance(k, int)} if ids else {}
        flat = _scan_jar(jar_path, (b"minecraft:wool.14", b"minecraft:red_wool"))
        flattened = {k: v for k, v in _class_puts(flat) if isinstance(k, str)} if flat else {}
    except (ValueError, struct.error, IndexError):
        return {}, {}
    return numeric, flattened


# Block-entity-decided blocks the table leaves open; MCEdit's defaults.
_FALLBACK = {
    26: "minecraft:red_bed", 144: "minecraft:skeleton_skull", 140: "minecraft:flower_pot",
    176: "minecraft:white_banner", 177: "minecraft:white_wall_banner",
}


# 1.6 flower pots: the plant is the block's data value (1.7+: the block entity).
POT_DATA_16 = {1: "poppy", 2: "dandelion", 3: "oak_sapling", 4: "spruce_sapling", 5: "birch_sapling",
               6: "jungle_sapling", 7: "red_mushroom", 8: "brown_mushroom", 9: "cactus", 10: "dead_bush",
               11: "fern"}
_SKULL_SIDES = {2: "north", 3: "south", 4: "west", 5: "east"}


def legacy_to_state(table, block_id: int, data: int):
    if block_id == 140:  # the plant comes from the block entity, if there is one
        plant = POT_DATA_16.get(data)
        return BlockState("minecraft:potted_" + plant if plant else "minecraft:flower_pot")
    if block_id == 144:  # the head's kind and turn come from the block entity
        side = _SKULL_SIDES.get(data & 7)
        if side:
            return BlockState("minecraft:skeleton_wall_skull", (("facing", side), ("powered", "false")))
        return BlockState("minecraft:skeleton_skull", (("powered", "false"), ("rotation", "0")))
    state = table.get(block_id << 4 | data) or table.get(block_id << 4)
    if state is None and block_id in _FALLBACK:
        state = BlockState(_FALLBACK[block_id])
    return state


_KEY_WEIGHT = {"half": 8, "part": 8, "face": 8, "type": 8, "attachment": 8}
_OPPOSITE = {"north": "south", "south": "north", "east": "west", "west": "east", "up": "down", "down": "up"}
_DOUBLE_PLANTS_175 = ("minecraft:sunflower", "minecraft:lilac", "minecraft:tall_grass", "minecraft:large_fern",
                      "minecraft:rose_bush", "minecraft:peony")


class ReverseTable:
    """Current block state -> (id, data) for writing .schematic files: the
    exact state if it has one, else the same block with the most matching
    properties."""

    def __init__(self, table):
        self.exact = {}
        self.by_name = {}
        for key in sorted(table):
            state = table[key]
            self.exact.setdefault(state, (key >> 4, key & 15))
            self.by_name.setdefault(state.name, []).append((dict(state.properties), (key >> 4, key & 15)))
        for block_id, name in _FALLBACK.items():
            self.by_name.setdefault(name, [({}, (block_id, 0))])
        # The undyed shulker box came in 1.13; before, the default one was purple.
        if "minecraft:purple_shulker_box" in self.by_name:
            self.by_name.setdefault("minecraft:shulker_box", self.by_name["minecraft:purple_shulker_box"])
        # The plain pumpkin came in 1.13 (carving); before, every pumpkin had a face.
        if "minecraft:carved_pumpkin" in self.by_name:
            self.by_name.setdefault("minecraft:pumpkin", self.by_name["minecraft:carved_pumpkin"])
        # Tall plants (175): the upper half's data is 8 whatever the plant (the
        # game reads the kind from the lower half); the table names it after one.
        uppers = [(props, key) for name in _DOUBLE_PLANTS_175 for props, key in self.by_name.get(name, ())
                  if props.get("half") == "upper"]
        for name in _DOUBLE_PLANTS_175:
            if name in self.by_name and not any(p.get("half") == "upper" for p, _k in self.by_name[name]):
                self.by_name[name] = self.by_name[name] + uppers[:1]

    def lookup(self, state: BlockState):
        from daiku.world.chunk import as_placed
        state = as_placed(state)  # bare leaves: the no-decay data (placed by hand)
        is_door = state.name.endswith("_door")
        found = None if is_door else self.exact.get(state)
        if found is not None:
            return found
        candidates = self.by_name.get(state.name)
        if not candidates:
            return None
        if is_door:
            # Data 12-15 are upper halves with bits the game never sets (the
            # table names them open and turned): 8-11 are the real ones.
            candidates = [c for c in candidates if c[1][1] < 12] or candidates
        # Properties the state leaves out take the game's defaults (a bare
        # stair faces north, as it is drawn), not whichever data value
        # comes first (0: east).
        props = {**self._defaults(state.name, candidates), **dict(state.properties)}

        # Old doors keep facing/open in the lower half only, hinge/powered in
        # the upper only: the other half's values there mean nothing.
        ignore = ()
        if state.name.endswith("_door"):
            ignore = ("facing", "open") if props.get("half") == "upper" else ("hinge", "powered")

        def score(candidate):
            total = 0.0
            for key, value in candidate[0].items():
                if key in ignore:
                    continue
                want = props.get(key)
                if want == value:
                    # Which half or part, and what it hangs on, outweigh the
                    # rest: an upper door half must stay an upper half even
                    # if the old format cannot keep its facing.
                    total += _KEY_WEIGHT.get(key, 1)
                elif key == "facing" and _OPPOSITE.get(want) == value:
                    total += 0.5  # a floor lever lies along an axis: south = north
            return total
        return max(candidates, key=score)[1]

    def _defaults(self, name, candidates):
        cache = self.__dict__.setdefault("_default_cache", {})
        found = cache.get(name)
        if found is None:
            from daiku.render.block_models import choose_defaults
            values = {}
            for props, _key in candidates:
                for key, value in props.items():
                    if value not in values.setdefault(key, []):
                        values[key].append(value)
            found = cache[name] = choose_defaults(name, values)
        return found
