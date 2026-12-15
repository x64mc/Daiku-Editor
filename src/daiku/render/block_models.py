"""Minecraft block models (stairs, slabs, fences, doors, walls, panes...).

Blocks that are not a plain cube are drawn from the game's own model files,
read from the client jar: the blockstate picks models for each state
(``variants`` or ``multipart``), and each model is a list of boxes
("elements") with a texture and UV rectangle per face. This module turns
one block state into quads, in block-local coordinates (0..1), ready to be
placed at every block of that state in a chunk.

Everything here is plain data so it can be sent to the mesh worker processes.
"""
from __future__ import annotations

import math
import threading
from collections import OrderedDict
from functools import lru_cache

import numpy as np

DIRECTIONS = ("east", "west", "south", "north", "top", "bottom")
_MODEL_FACE = {"east": "east", "west": "west", "south": "south", "north": "north",
               "up": "top", "down": "bottom"}
_NORMALS = {"east": (1, 0, 0), "west": (-1, 0, 0), "south": (0, 0, 1), "north": (0, 0, -1),
            "top": (0, 1, 0), "bottom": (0, -1, 0)}
_DIRECTION_INDEX = {name: i for i, name in enumerate(DIRECTIONS)}
# Corner order per face (unit cube), the same as the cube mesher uses.
_CORNERS = {
    "east": ((1, 0, 0), (1, 0, 1), (1, 1, 1), (1, 1, 0)),
    "west": ((0, 0, 1), (0, 0, 0), (0, 1, 0), (0, 1, 1)),
    "south": ((1, 0, 1), (0, 0, 1), (0, 1, 1), (1, 1, 1)),
    "north": ((0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)),
    "top": ((0, 1, 0), (1, 1, 0), (1, 1, 1), (0, 1, 1)),
    "bottom": ((0, 0, 1), (1, 0, 1), (1, 0, 0), (0, 0, 0)),
}
SHADE = {"top": 1.0, "south": 0.82, "west": 0.76, "north": 0.66, "east": 0.72, "bottom": 0.5}


# ---- Compiling the jar's JSON into plain, picklable data ----

def is_full_cube_elements(elements) -> bool:
    """A compiled model made only of whole-block boxes (grass block, glass...)."""
    return bool(elements) and all(
        tuple(start) == (0, 0, 0) and tuple(end) == (16, 16, 16) and rotation is None
        for start, end, rotation, _shade, _faces in elements)


def compile_blockstate(blockstate: dict, resolve_model, texture_path):
    """-> (definition, texture paths, model elements by id) or None when the
    block has no model geometry. resolve_model(id) gives {"textures",
    "elements"}; texture_path(ref, textures) gives "block/..." or None."""
    models, textures_used = {}, set()

    def compile_model(model_id):
        if model_id in models:
            return models[model_id] is not None
        model = resolve_model(model_id)
        elements = []
        for element in model.get("elements", []):
            faces = {}
            for direction, face in element.get("faces", {}).items():
                if direction not in _MODEL_FACE:
                    continue
                path = texture_path(face.get("texture", ""), model.get("textures", {}))
                if path:
                    textures_used.add(path)
                faces[_MODEL_FACE[direction]] = (
                    path, tuple(face["uv"]) if "uv" in face else None, int(face.get("rotation", 0)) % 360,
                    _MODEL_FACE.get(face.get("cullface", ""), None), "tintindex" in face)
            rotation = element.get("rotation")
            if rotation:
                rotation = (tuple(rotation.get("origin", (8, 8, 8))), rotation.get("axis", "y"),
                            float(rotation.get("angle", 0)), bool(rotation.get("rescale", False)))
            elements.append((tuple(element.get("from", (0, 0, 0))), tuple(element.get("to", (16, 16, 16))),
                             rotation or None, bool(element.get("shade", True)), faces))
        models[model_id] = elements or None
        return bool(elements)

    def applies(apply):
        options = apply if isinstance(apply, list) else [apply]
        out = []
        for option in options[:1]:  # weighted random choices: the first one
            model_id = str(option.get("model", "")).removeprefix("minecraft:")
            if model_id and compile_model(model_id):
                # y may be a multiple of 22.5 for blocks from entity_blocks
                # (signs, banners, heads stand in 16 directions).
                y_rot = float(option.get("y", 0)) % 360
                out.append((model_id, int(option.get("x", 0)) % 360,
                            int(y_rot) if y_rot.is_integer() else y_rot,
                            bool(option.get("uvlock", False))))
        return out

    variants = []
    for key, apply in blockstate.get("variants", {}).items():
        condition = tuple(sorted(tuple(item.split("=", 1)) for item in key.split(",") if "=" in item))
        variants.append((condition, applies(apply)))
    multipart = [(_compile_when(part.get("when")), applies(part.get("apply", {})))
                 for part in blockstate.get("multipart", [])]
    if not any(models.values()):
        return None
    definition = {"variants": variants, "multipart": multipart,
                  "models": {k: v for k, v in models.items() if v}}
    return definition, textures_used, models


def _compile_when(when):
    if not when:
        return None
    if "OR" in when:
        return ("OR", [_compile_when(item) for item in when["OR"]])
    if "AND" in when:
        return ("AND", [_compile_when(item) for item in when["AND"]])
    return ("ALL", [(k, frozenset(str(v).lower().split("|"))) for k, v in when.items()])


def _matches(when, props) -> bool:
    if when is None:
        return True
    kind, items = when
    if kind == "OR":
        return any(_matches(item, props) for item in items)
    if kind == "AND":
        return all(_matches(item, props) for item in items)
    return all(props.get(key, "").lower() in values for key, values in items)


def models_for_state(definition, props: dict):
    if definition["variants"]:
        best = None
        for condition, apply in definition["variants"]:
            if all(props.get(k) == v for k, v in condition):
                best = apply
                break
        if best is None:
            best = definition["variants"][0][1]
        return list(best) + definition.get("extra", [])
    out = []
    for when, apply in definition["multipart"]:
        if _matches(when, props):
            out.extend(apply)
    return out + definition.get("extra", [])


# ---- Geometry ----

def _rotate_axis(points, axis, degrees, origin):
    """Rotate (n, 3) points by degrees about axis through origin, as Minecraft does."""
    angle = math.radians(degrees)
    c, s = math.cos(angle), math.sin(angle)
    p = points - origin
    x, y, z = p[:, 0], p[:, 1], p[:, 2]
    if axis == "x":
        out = np.stack((x, y * c - z * s, y * s + z * c), axis=1)
    elif axis == "y":
        out = np.stack((x * c + z * s, y, -x * s + z * c), axis=1)
    else:
        out = np.stack((x * c - y * s, x * s + y * c, z), axis=1)
    return out + origin


_X_QUARTER = np.array([[1, 0, 0], [0, 0, 1], [0, -1, 0]], dtype=np.float64)  # (x, y, z) -> (x, z, -y)
_Y_QUARTER = np.array([[0, 0, -1], [0, 1, 0], [1, 0, 0]], dtype=np.float64)  # (x, y, z) -> (-z, y, x)


@lru_cache(maxsize=512)
def _variant_matrix(x_rot, y_rot):
    """The blockstate rotation as a matrix for row vectors (p @ m)."""
    m = np.eye(3)
    for _ in range(int(x_rot) // 90):
        m = _X_QUARTER @ m
    quarters, rest = divmod(y_rot, 90)
    for _ in range(int(quarters)):
        m = _Y_QUARTER @ m
    if rest:
        angle = math.radians(rest)
        c, s = math.cos(angle), math.sin(angle)
        m = np.array([[c, 0, -s], [0, 1, 0], [s, 0, c]]) @ m
    return m.T


def _rotate_variant(points, x_rot, y_rot):
    """Blockstate rotation: x first, then y; about the block centre.
    y 90 turns north to east; x 90 turns up to north (Minecraft's sense)."""
    if not x_rot and not y_rot:
        return points
    return (points - 8.0) @ _variant_matrix(x_rot, y_rot) + 8.0


def _rotate_direction(direction, x_rot, y_rot):
    if direction is None:
        return None
    vector = np.array([_NORMALS[direction]], dtype=np.float64) * 8.0 + 8.0
    rotated = _rotate_variant(vector, x_rot, y_rot)[0] - 8.0
    return _nearest_direction(rotated)


def _nearest_direction(vector):
    best, score = "top", -1e9
    for name, normal in _NORMALS.items():
        value = vector[0] * normal[0] + vector[1] * normal[1] + vector[2] * normal[2]
        if value > score:
            best, score = name, value
    return best


def _natural_uv(points, direction):
    """Minecraft's default UV for a face, from vertex positions (pixels)."""
    x, y, z = points[:, 0], points[:, 1], points[:, 2]
    if direction == "north":
        return np.stack((16 - x, 16 - y), axis=1)
    if direction == "south":
        return np.stack((x, 16 - y), axis=1)
    if direction == "east":
        return np.stack((16 - z, 16 - y), axis=1)
    if direction == "west":
        return np.stack((z, 16 - y), axis=1)
    if direction == "top":
        return np.stack((x, z), axis=1)
    return np.stack((x, 16 - z), axis=1)


def _rotate_fraction(fu, fv, rotation):
    if rotation == 90:
        return fv, 1 - fu
    if rotation == 180:
        return 1 - fu, 1 - fv
    if rotation == 270:
        return 1 - fv, fu
    return fu, fv


class StateQuads:
    """Quads of one block state: positions (n, 4, 3) in blocks, atlas uvs
    (n, 4, 2), shade (n,), tinted (n,), textured (n,), cull (n,) direction
    index or -1."""
    __slots__ = ("positions", "uvs", "shade", "tinted", "textured", "cull")

    def __init__(self, positions, uvs, shade, tinted, textured, cull):
        self.positions, self.uvs, self.shade = positions, uvs, shade
        self.tinted, self.textured, self.cull = tinted, textured, cull

    def __len__(self):
        return len(self.shade)


def _empty_quads() -> StateQuads:
    return StateQuads(np.zeros((0, 4, 3), np.float32), np.zeros((0, 4, 2), np.float32), np.zeros(0, np.float32),
                      np.zeros(0, bool), np.zeros(0, bool), np.zeros(0, np.int8))


def _join(parts) -> StateQuads:
    parts = [p for p in parts if len(p)]
    if not parts:
        return _empty_quads()
    if len(parts) == 1:
        return parts[0]
    return StateQuads(*(np.concatenate([getattr(p, field) for p in parts]) for field in StateQuads.__slots__))


def build_state_quads(definition, props: dict, regions, white_uv) -> StateQuads:
    return _join([_part_quads(definition, part, regions, white_uv)
                  for part in models_for_state(definition, props)])


def _build_part_quads(definition, model_id, x_rot, y_rot, uvlock, regions, white_uv) -> StateQuads:
    """Quads of one model of a state, turned by the blockstate's x/y."""
    positions, uvs, shades, tinted, textured, culls = [], [], [], [], [], []
    for start, end, rotation, shade_on, faces in definition["models"].get(model_id, ()):
        start = np.array(start, dtype=np.float64)
        end = np.array(end, dtype=np.float64)
        for direction, (path, uv, face_rotation, cullface, tint) in faces.items():
            corners = start + np.array(_CORNERS[direction], dtype=np.float64) * (end - start)
            natural = _natural_uv(corners, direction)
            points = corners
            if rotation is not None:
                origin, axis, angle, rescale = rotation
                points = _rotate_axis(points, axis, angle, np.array(origin, dtype=np.float64))
                if rescale and angle:
                    factor = 1.0 / math.cos(math.radians(abs(angle)))
                    scale = np.array([1.0 if a == axis else factor for a in "xyz"])
                    points = (points - np.array(origin)) * scale + np.array(origin)
            normal = _rotate_axis(np.array([_NORMALS[direction]], dtype=np.float64), rotation[1],
                                  rotation[2], np.zeros(3))[0] if rotation is not None else \
                np.array(_NORMALS[direction], dtype=np.float64)
            points = _rotate_variant(points, x_rot, y_rot)
            normal = _rotate_variant(normal[None, :] * 8.0 + 8.0, x_rot, y_rot)[0] - 8.0
            final_direction = _nearest_direction(normal)
            if uvlock and (x_rot or y_rot):
                pixel_uv = np.clip(_natural_uv(points, final_direction), 0, 16)
            else:
                lo, hi = natural.min(axis=0), natural.max(axis=0)
                span = np.where(hi - lo > 1e-6, hi - lo, 1.0)
                fu, fv = (natural[:, 0] - lo[0]) / span[0], (natural[:, 1] - lo[1]) / span[1]
                fu, fv = _rotate_fraction(fu, fv, face_rotation)
                a, b, c, d = uv if uv is not None else (lo[0], lo[1], hi[0], hi[1])
                pixel_uv = np.stack((a + (c - a) * fu, b + (d - b) * fv), axis=1)
            region = regions.get(path) if path else None
            u0, v0, u1, v1 = region or white_uv
            atlas = np.empty((4, 2), dtype=np.float64)
            atlas[:, 0] = u0 + (u1 - u0) * pixel_uv[:, 0] / 16.0
            atlas[:, 1] = v1 - (v1 - v0) * pixel_uv[:, 1] / 16.0
            positions.append(points / 16.0)
            uvs.append(atlas)
            shades.append(SHADE[final_direction] if shade_on else 1.0)
            tinted.append(tint)
            textured.append(region is not None)
            cull = _rotate_direction(cullface, x_rot, y_rot)
            culls.append(_DIRECTION_INDEX[cull] if cull else -1)
    if not positions:
        return _empty_quads()
    return StateQuads(np.array(positions, dtype=np.float32), np.array(uvs, dtype=np.float32),
                      np.array(shades, dtype=np.float32), np.array(tinted, dtype=bool),
                      np.array(textured, dtype=bool), np.array(culls, dtype=np.int8))


# Caches, least recently used dropped first so memory stays bounded however
# many states a file holds (a "every block state" file has ~30,000). Many
# states share their models (a note block's 1,150 states are one cube, a
# redstone wire's 16 power levels the same pieces), so quads are built once
# per model piece and states are put together from those.
_PART_LIMIT = 4096
_STATE_LIMIT = 6144
_parts: OrderedDict = OrderedDict()
_states: OrderedDict = OrderedDict()
_lock = threading.Lock()


def _cached(cache, key, limit, build):
    with _lock:
        found = cache.get(key)
        if found is not None:
            cache.move_to_end(key)
            return found
    found = build()
    with _lock:
        cache[key] = found
        while len(cache) > limit:
            cache.popitem(last=False)
    return found


def _part_quads(definition, part, regions, white_uv) -> StateQuads:
    return _cached(_parts, (id(definition), id(regions)) + tuple(part), _PART_LIMIT,
                   lambda: _build_part_quads(definition, *part, regions, white_uv))


def state_quads(block_models, name: str, props: tuple, regions, white_uv):
    """Cached quads for a block state; None if the block has no model.
    Properties the state leaves out take the game's defaults, as Minecraft
    does when it loads the block (a bare "oak_stairs" is a straight stair
    facing north, not the first variant in the file, an inner corner)."""
    definition = block_models.get(name) if block_models else None
    if definition is None:
        return None
    white_uv = white_uv or (0.0, 0.0, 1.0, 1.0)
    return _cached(_states, (id(block_models), id(regions), name, props), _STATE_LIMIT,
                   lambda: build_state_quads(definition, {**default_props(name, definition), **dict(props)},
                                             regions, white_uv))


# ---- Default block states ----
# The game sets each block's default state in code; these rules give the
# same for the properties a block's model depends on.

_PREFERRED = {
    "facing": ("north", "down"), "half": ("bottom", "lower"), "shape": ("straight", "north_south"),
    "type": ("bottom", "single", "normal"), "axis": ("y",), "hinge": ("left",), "face": ("wall",),
    "attachment": ("floor",), "part": ("foot",), "mode": ("compare", "load"), "orientation": ("north_up",),
    "thickness": ("tip",), "vertical_direction": ("up",), "instrument": ("harp",), "tilt": ("none",),
    "leaves": ("none",), "sculk_sensor_phase": ("inactive",), "trial_spawner_state": ("inactive",),
    "vault_state": ("inactive",), "creaking_heart_state": ("uprooted",), "side_chain": ("unconnected",),
}
_BLOCK_DEFAULTS = {
    "hopper": {"facing": "down", "enabled": "true"},"observer": {"facing": "south"},
    "end_rod": {"facing": "up"}, "lightning_rod": {"facing": "up"}, "amethyst_cluster": {"facing": "up"},
    "small_amethyst_bud": {"facing": "up"}, "medium_amethyst_bud": {"facing": "up"},
    "large_amethyst_bud": {"facing": "up"}, "redstone_torch": {"lit": "true"},
    "redstone_wall_torch": {"lit": "true"}, "light": {"level": "15"}, "bubble_column": {"drag": "true"},
    "campfire": {"lit": "true"}, "soul_campfire": {"lit": "true"}, "composter": {"level": "0"},
    "pink_petals": {"flower_amount": "1"}, "wildflowers": {"flower_amount": "1"},
    "sea_pickle": {"waterlogged": "true"}, "bamboo": {"leaves": "none"},
    "pale_moss_carpet": {"bottom": "true"}, "pale_hanging_moss": {"tip": "true"}, "test_block": {"mode": "start"},
}
# Huge mushroom blocks show every face until a neighbour of the same kind hides one.
_ALL_FACES_TRUE = ("brown_mushroom_block", "red_mushroom_block", "mushroom_stem")
_defaults_cache: dict = {}


def _property_values(definition) -> dict:
    """{property: [values]} as named by the block's state file."""
    values: dict = {}

    def add(key, value):
        seen = values.setdefault(key, [])
        if value not in seen:
            seen.append(value)

    for condition, _apply in definition.get("variants", []):
        for key, value in condition:
            add(key, value)

    def walk(when):
        if when is None:
            return
        kind, items = when
        if kind in ("OR", "AND"):
            for item in items:
                walk(item)
        else:
            for key, options in items:
                for value in sorted(options):
                    add(key, value)
    for when, _apply in definition.get("multipart", []):
        walk(when)
    return values


def default_props(name: str, definition) -> dict:
    """The block's default value of every property its model depends on."""
    found = _defaults_cache.get(name)
    if found is not None:
        return found
    out = choose_defaults(name, _property_values(definition))
    _defaults_cache[name] = out
    return out


def choose_defaults(name: str, property_values: dict) -> dict:
    """The default of each property, given {property: [values it takes]}.
    Also used when writing old (numeric ID) worlds, so a state missing a
    property is saved as the same block it is drawn as."""
    path = name.partition(":")[2]
    special = dict(_BLOCK_DEFAULTS.get(path, {}))
    if path.endswith("_wall") and "up" not in special:
        special["up"] = "true"
    if path.endswith("_leaves"):
        special["distance"] = "7"
    if path.endswith("lightning_rod"):  # the copper ages and waxed ones too
        special["facing"] = "up"
    if path in _ALL_FACES_TRUE:
        special.update({side: "true" for side in ("north", "east", "south", "west", "up", "down")})
    out = {}
    for key, values in property_values.items():
        if key in special:
            # Also when the state file never names it (a composter's
            # level 0 adds no part, so only 1-8 appear there).
            out[key] = special[key]
        elif "false" in values or set(values) <= {"true"}:
            # Multipart files name only the value that adds a part
            # (fence north=true): the default is the other one.
            out[key] = "false"
        elif "none" in values or (key in ("north", "east", "south", "west", "up", "down")
                                  and not any(v.isdigit() for v in values)):
            out[key] = "none"  # walls name only low / tall: unconnected is "none"
        elif all(v.isdigit() for v in values):
            out[key] = min(values, key=int)
        else:
            out[key] = next((v for v in _PREFERRED.get(key, ()) if v in values), sorted(values)[0])
    return out


def clear_caches():
    with _lock:
        _parts.clear()
        _states.clear()
        _defaults_cache.clear()


def tint_color(name: str, props: dict):
    """Fixed tints for tinted model faces that are not biome coloured;
    None means biome grass/foliage."""
    path = name.partition(":")[2]
    if path == "redstone_wire":
        power = int(props.get("power", "0") or 0) / 15.0
        return (int(255 * (0.3 + 0.7 * power)) if power else 75, int(255 * max(0.0, power * power * 0.7 - 0.5)) if power else 0, 0)
    if path in ("pumpkin_stem", "melon_stem"):
        age = int(props.get("age", "0") or 0)
        return (age * 32, 255 - age * 8, age * 4)
    if path in ("attached_pumpkin_stem", "attached_melon_stem"):
        return (224, 199, 28)
    if path == "lily_pad":
        return (32, 128, 48)
    if path.endswith("_banner"):
        from daiku.render.entity_blocks import BANNER_COLORS
        color = path.removesuffix("_banner").removesuffix("_wall")
        return BANNER_COLORS.get(color, (255, 255, 255))
    return None
