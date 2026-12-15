"""Blocks the game draws as entities instead of block models.

Chests, beds, signs, banners, shulker boxes, heads, the bell's body,
decorated pots, conduits, end portals and copper golem statues have
blockstate files that point at an empty model; their shape lives in the
game's code with an entity texture (textures/entity/...). Here the same
boxes are written as ordinary blockstate + model data, so block_models can
draw them like stairs or fences. Each face uses a piece cut out of the
entity texture; those pieces become extra atlas tiles named
"<texture>@<x>,<y>,<w>,<h>,<transform>,<texture width>".

Blockstate "y" may be any multiple of 22.5 here: signs, banners and heads
stand in 16 directions.
"""
from __future__ import annotations

_COLORS = ("white", "orange", "magenta", "light_blue", "yellow", "lime", "pink", "gray",
           "light_gray", "cyan", "purple", "blue", "brown", "green", "red", "black")
_WOODS = ("oak", "spruce", "birch", "jungle", "acacia", "dark_oak", "mangrove", "cherry",
          "bamboo", "crimson", "warped", "pale_oak")
# Banner cloth colours (the game's dye colours), multiplied onto the white cloth.
BANNER_COLORS = {
    "white": (0xF9, 0xFF, 0xFE), "orange": (0xF9, 0x80, 0x1D), "magenta": (0xC7, 0x4E, 0xBD),
    "light_blue": (0x3A, 0xB3, 0xDA), "yellow": (0xFE, 0xD8, 0x3D), "lime": (0x80, 0xC7, 0x1F),
    "pink": (0xF3, 0x8B, 0xAA), "gray": (0x47, 0x4F, 0x52), "light_gray": (0x9D, 0x9D, 0x97),
    "cyan": (0x16, 0x9C, 0x9C), "purple": (0x89, 0x32, 0xB8), "blue": (0x3C, 0x44, 0xAA),
    "brown": (0x83, 0x54, 0x32), "green": (0x5E, 0x7C, 0x16), "red": (0xB0, 0x2E, 0x26),
    "black": (0x1D, 0x1D, 0x21),
}
# Vanilla width of textures that are not 64 pixels wide (crop rectangles are in
# these pixels; resource packs with larger textures are scaled to match).
_TEXTURE_WIDTH = {"entity/enderdragon/dragon": 256, "entity/conduit/base": 32, "entity/bell/bell_body": 32,
                  "entity/decorated_pot/decorated_pot_base": 32,
                  "entity/decorated_pot/decorated_pot_side": 16, "entity/end_portal": 256}
_SKULLS = {"skeleton": "entity/skeleton/skeleton", "wither_skeleton": "entity/skeleton/wither_skeleton",
           "zombie": "entity/zombie/zombie", "creeper": "entity/creeper/creeper",
           "piglin": "entity/piglin/piglin", "dragon": "entity/enderdragon/dragon",
           "player": "entity/player/wide/steve"}

# Front faces south in model space; blockstate y turns south -> west -> north -> east.
_FACING_Y = {"south": 0, "west": 90, "north": 180, "east": 270}
_BED_Y = {"north": 0, "east": 90, "south": 180, "west": 270}
_SHULKER_XY = {"up": (0, 0), "down": (180, 0), "north": (90, 0), "south": (90, 180),
               "east": (90, 90), "west": (90, 270)}


def _crop(texture, x, y, w, h, transform="none"):
    return f"{texture}@{x},{y},{w},{h},{transform},{_TEXTURE_WIDTH.get(texture, 64)}"


def parse_crop(path: str):
    """'entity/chest/normal@14,33,14,10,none,64' -> (source path, rect, transform,
    vanilla texture width) or None."""
    source, sep, spec = path.partition("@")
    if not sep:
        return None
    x, y, w, h, transform, *rest = spec.split(",")
    return source, (int(x), int(y), int(w), int(h)), transform, int(rest[0]) if rest else 64


def _face(texture, cull=None, tint=False):
    face = {"texture": texture, "uv": [0, 0, 16, 16]}
    if cull:
        face["cullface"] = cull
    if tint:
        face["tintindex"] = 0
    return face


def _box_faces(texture, u, v, w, h, d, skip=()):
    """Faces of a box of a block-entity model drawn the right way up (chests):
    w x h x d pixels at texture offset u, v, laid out like the game's
    ModelPart cube: west, north, east, south side by side below the down and
    up faces. Sides are stored upside down and mirrored relative to a block
    model's view, the up face flipped."""
    c = lambda *a: _crop(texture, *a)
    faces = {
        "west": _face(c(u, v + d, d, h, "rot180")),
        "north": _face(c(u + d, v + d, w, h, "rot180")),
        "east": _face(c(u + d + w, v + d, d, h, "rot180")),
        "south": _face(c(u + 2 * d + w, v + d, w, h, "rot180")),
        "up": _face(c(u + d + w, v, w, d, "flipv")),
        "down": _face(c(u + d, v, w, d)),
    }
    for name in skip:
        faces.pop(name, None)
    return faces


def _mob_faces(texture, u, v, w, h, d, skip=(), tint=False):
    """The same cube layout for models the game turns upside down to draw
    (signs, banners, heads, shulkers...): there the texture reads upright
    from outside, the front (south here) next to the west side."""
    c = lambda *a: _crop(texture, *a)
    faces = {
        "west": _face(c(u, v + d, d, h), tint=tint),
        "south": _face(c(u + d, v + d, w, h), tint=tint),
        "east": _face(c(u + d + w, v + d, d, h), tint=tint),
        "north": _face(c(u + 2 * d + w, v + d, w, h), tint=tint),
        "up": _face(c(u + d, v, w, d), tint=tint),
        "down": _face(c(u + d + w, v, w, d, "flipv"), tint=tint),
    }
    for name in skip:
        faces.pop(name, None)
    return faces


def _box(start, end, faces, rotation=None):
    element = {"from": list(start), "to": list(end), "faces": faces}
    if rotation:
        element["rotation"] = rotation
    return element


# ---- Chests and beds ----

def _chest_texture(name: str) -> str | None:
    if name in ("chest", "trapped_chest"):
        return "entity/chest/" + ("normal" if name == "chest" else "trapped")
    if name == "ender_chest":
        return "entity/chest/ender"
    if name.endswith("copper_chest"):
        stage = name.removeprefix("waxed_").removesuffix("copper_chest").rstrip("_")
        return "entity/chest/copper" + (f"_{stage}" if stage else "")
    return None


def _chest_models(texture: str):
    """Model ids -> model json, for single / left / right halves.

    Model space faces south (the latch side); the blockstate turns it.
    Base 14x10x14 + lid 14x5x14 (pixel 1..15), latch 2x4x1 on the front.
    """
    models = {}
    for kind, (x0, x1) in (("single", (1, 15)), ("left", (0, 15)), ("right", (1, 16))):
        # Double chests have their own 15-wide textures, "<name>_left/_right";
        # each lacks the side where the halves meet (left: west, model space).
        source = texture if kind == "single" else f"{texture}_{kind}"
        w = 14 if kind == "single" else 15
        lock_w = 2 if kind == "single" else 1
        joined = {"left": "west", "right": "east"}.get(kind)
        base_sides = _box_faces(source, 0, 19, w, 10, 14, skip=("up", joined))
        lid_sides = _box_faces(source, 0, 0, w, 5, 14, skip=("down", joined))
        lock = _box_faces(source, 0, 0, lock_w, 4, 1, skip=("north", joined))
        # The latch sits on the seam of a double chest, half on each block.
        lock_x = {"single": (7, 9), "left": (0, 1), "right": (15, 16)}[kind]
        models[kind] = {"elements": [
            _box((x0, 0, 1), (x1, 10, 15), base_sides),
            _box((x0, 10, 1), (x1, 14, 15), lid_sides),
            _box((lock_x[0], 7, 15), (lock_x[1], 11, 16), lock),
        ]}
    return models


def _bed_models(texture: str):
    """Head and foot halves, head toward north in model space.

    The mattress is pixel 3..9 high on four 3x3 legs; each face is cut from
    the bed texture and turned so it reads upright from outside.
    """
    c = lambda *a: _crop(texture, *a)
    leg = _face(c(50, 3, 3, 3))
    legs_faces = {d: leg for d in ("north", "south", "east", "west")}
    legs_faces["down"] = _face(c(53, 0, 3, 3), "down")

    def legs(z0, z1):
        return [_box((x0, 0, z0), (x0 + 3, 3, z1), legs_faces) for x0 in (0, 13)]

    head = {"elements": [
        _box((0, 3, 0), (16, 9, 16), {
            "up": _face(c(6, 6, 16, 16)), "down": _face(c(28, 6, 16, 16)),
            "north": _face(c(6, 0, 16, 6, "rot180")),
            "west": _face(c(0, 6, 6, 16, "ccw")), "east": _face(c(22, 6, 6, 16, "cw"))}),
        *legs(0, 3)]}
    foot = {"elements": [
        _box((0, 3, 0), (16, 9, 16), {
            "up": _face(c(6, 28, 16, 16)), "down": _face(c(28, 28, 16, 16)),
            "south": _face(c(22, 22, 16, 6, "flipv")),
            "west": _face(c(0, 28, 6, 16, "ccw")), "east": _face(c(22, 28, 6, 16, "cw"))}),
        *legs(13, 16)]}
    return {"head": head, "foot": foot}


# ---- Signs, banners, heads ----

_T = 2 / 3  # signs and banners are drawn at 2/3 scale


def _sign_models(texture: str, hanging_texture: str):
    board = _mob_faces(texture, 0, 0, 24, 12, 2)
    stick = _mob_faces(texture, 0, 14, 2, 14, 2)
    standing = {"elements": [
        _box((0, 9 + 1 / 3, 8 - _T), (16, 17 + 1 / 3, 8 + _T), board),
        _box((8 - _T, 0, 8 - _T), (8 + _T, 9 + 1 / 3, 8 + _T), stick)]}
    wall = {"elements": [_box((0, 4 + 1 / 3, 1 / 3), (16, 12 + 1 / 3, 1 + 2 / 3), board)]}
    out = {"standing": standing, "wall": wall}
    if hanging_texture:
        h_board = _mob_faces(hanging_texture, 0, 12, 14, 10, 2)
        link = _face(_crop(hanging_texture, 0, 6, 3, 6))

        def chains(top):
            # Each chain is two crossed planes, like the game's.
            return [_box((x - 1.5, 10, 8), (x + 1.5, top, 8), {"north": link, "south": link},
                         {"origin": [x, 13, 8], "axis": "y", "angle": angle})
                    for x in (3, 13) for angle in (45, -45)]

        out["hanging"] = {"elements": [_box((1, 0, 7), (15, 10, 9), h_board), *chains(16)]}
        out["wall_hanging"] = {"elements": [
            _box((1, 0, 7), (15, 10, 9), h_board), *chains(14),
            _box((0, 14, 6), (16, 16, 10), _mob_faces(hanging_texture, 0, 0, 16, 2, 4))]}
    return out


def _banner_models():
    base = "entity/banner_base"
    flag = _mob_faces(base, 0, 0, 20, 40, 1, tint=True)
    bar = _mob_faces(base, 0, 42, 20, 2, 2)
    pole = _mob_faces(base, 44, 0, 2, 42, 2)
    x0, x1 = 8 - 10 * _T, 8 + 10 * _T
    standing = {"elements": [
        _box((8 - _T, 0, 8 - _T), (8 + _T, 28, 8 + _T), pole),
        _box((x0, 28, 8 - _T), (x1, 28 + 2 * _T, 8 + _T), bar),
        _box((x0, 28 + 2 * _T - 40 * _T, 8 + _T), (x1, 28 + 2 * _T, 8 + 2 * _T), flag)]}
    top = 24 + 1 / 3
    wall = {"elements": [
        _box((x0, top - 2 * _T, 1 / 3), (x1, top, 1 + 2 / 3), bar),
        _box((x0, top - 40 * _T, 1 + 2 / 3), (x1, top, 2 + 1 / 3), flag)]}
    return {"standing": standing, "wall": wall}


def _skull_models(kind: str, texture: str):
    if kind == "dragon":
        head, snout = (2, 0, 2, 14, 12, 14), (3.5, 0, 14, 12.5, 3.75, 26)
        parts = [(head, _mob_faces(texture, 112, 30, 16, 16, 16)),
                 (snout, _mob_faces(texture, 176, 44, 12, 5, 16))]
    elif kind == "piglin":
        parts = [((3, 0, 4, 13, 8, 12), _mob_faces(texture, 0, 0, 10, 8, 8)),
                 ((6, 0, 12, 10, 4, 13), _mob_faces(texture, 31, 1, 4, 4, 1))]
    else:
        parts = [((4, 0, 4, 12, 8, 12), _mob_faces(texture, 0, 0, 8, 8, 8))]
        if kind == "player":  # the skin's hat layer, just outside the head
            parts.append(((3.5, 0, 3.5, 12.5, 8.5, 12.5), _mob_faces(texture, 32, 0, 8, 8, 8)))
    # On a wall the head is raised and pushed against the wall (north here).
    floor_parts, wall_parts = [], []
    z_back = min(box[2] for box, _ in parts)
    lift = 2 if kind == "dragon" else 4
    for box, faces in parts:
        floor_parts.append(_box(box[:3], box[3:], faces))
        wall_parts.append(_box((box[0], box[1] + lift, box[2] - z_back),
                               (box[3], box[4] + lift, box[5] - z_back), faces))
    return {"floor": {"elements": floor_parts}, "wall": {"elements": wall_parts}}


# ---- Other block entities ----

def _shulker_model(texture: str):
    c = lambda *a: _crop(texture, *a)
    lid = _mob_faces(texture, 0, 0, 16, 12, 16, skip=("down",))
    # Only the bottom 4 pixels of the base show below the lid.
    base = {"west": _face(c(0, 48, 16, 4)), "south": _face(c(16, 48, 16, 4)),
            "east": _face(c(32, 48, 16, 4)), "north": _face(c(48, 48, 16, 4)),
            "down": _face(c(32, 28, 16, 16, "flipv"))}
    return {"elements": [_box((0, 4, 0), (16, 16, 16), lid), _box((0, 0, 0), (16, 4, 16), base)]}


def _pot_model():
    side = _face(_crop("entity/decorated_pot/decorated_pot_side", 1, 0, 14, 16))
    base = "entity/decorated_pot/decorated_pot_base"
    body = {"north": side, "south": side, "east": side, "west": side,
            "up": _face(_crop(base, 0, 13, 14, 14)), "down": _face(_crop(base, 14, 13, 14, 14))}
    return {"elements": [_box((1, 0, 1), (15, 16, 15), body),
                         _box((4, 16, 4), (12, 19, 12), _mob_faces(base, 0, 0, 8, 3, 8))]}


def _golem_model(texture: str):
    return {"elements": [
        _box((4, 0, 5), (8, 5, 9), _mob_faces(texture, 0, 27, 4, 5, 4)),
        _box((8, 0, 5), (12, 5, 9), _mob_faces(texture, 16, 27, 4, 5, 4)),
        _box((4, 5, 5), (12, 11, 11), _mob_faces(texture, 0, 15, 8, 6, 6)),
        _box((4, 11, 3), (12, 16, 13), _mob_faces(texture, 0, 0, 8, 5, 10)),
        _box((1, 1, 6), (4, 11, 10), _mob_faces(texture, 36, 16, 3, 10, 4)),
        _box((12, 1, 6), (15, 11, 10), _mob_faces(texture, 50, 16, 3, 10, 4))]}


def _portal_model(full: bool):
    face = _face(_crop("entity/end_portal", 0, 0, 256, 256))
    if full:
        return {"elements": [_box((0, 0, 0), (16, 16, 16),
                                  {d: face for d in ("north", "south", "east", "west", "up", "down")})]}
    return {"elements": [_box((0, 12, 0), (16, 12, 16), {"up": face, "down": face})]}


def _rotations(model_id):
    """Variants for the 16-direction "rotation" property (0 = facing south)."""
    return {f"rotation={r}": {"model": model_id, "y": 22.5 * r} for r in range(16)}


def _facings(model_id, table=_FACING_Y):
    return {f"facing={facing}": {"model": model_id, "y": y} for facing, y in table.items()}


def entity_block_assets(name: str, texture_exists):
    """(blockstate json, {model id: model json}, mode) for a block the game
    draws as an entity, or None. mode "replace" gives the whole block; "add"
    gives parts drawn on top of the block's own model (the bell's body).

    texture_exists(path) tells whether textures/<path>.png is in the jar."""
    def single(model):
        return {"variants": {"": {"model": f"mcedit:{name}"}}}, {f"mcedit:{name}": model}, "replace"

    texture = _chest_texture(name)
    if texture is not None:
        if not texture_exists(texture):
            return None
        models = {f"mcedit:{name}/{kind}": model for kind, model in _chest_models(texture).items()}
        types = ("single", "left", "right") if name != "ender_chest" else ("single",)
        variants = {}
        for facing, y in _FACING_Y.items():
            for kind in types:
                key = f"facing={facing},type={kind}" if name != "ender_chest" else f"facing={facing}"
                variants[key] = {"model": f"mcedit:{name}/{kind}", "y": y}
        return {"variants": variants}, models, "replace"
    if name.endswith("_bed") and name[:-4] in _COLORS:
        texture = f"entity/bed/{name[:-4]}"
        if not texture_exists(texture):
            return None
        models = {f"mcedit:{name}/{part}": model for part, model in _bed_models(texture).items()}
        variants = {f"facing={facing},part={part}": {"model": f"mcedit:{name}/{part}", "y": y}
                    for facing, y in _BED_Y.items() for part in ("head", "foot")}
        return {"variants": variants}, models, "replace"

    for kind in ("wall_hanging_sign", "hanging_sign", "wall_sign", "sign"):
        if name.endswith("_" + kind) and name[:-len(kind) - 1] in _WOODS:
            wood = name[:-len(kind) - 1]
            texture, hanging = f"entity/signs/{wood}", f"entity/signs/hanging/{wood}"
            if not texture_exists(texture if "hanging" not in kind else hanging):
                return None
            models = _sign_models(texture, hanging if texture_exists(hanging) else None)
            part = {"sign": "standing", "wall_sign": "wall", "hanging_sign": "hanging",
                    "wall_hanging_sign": "wall_hanging"}[kind]
            model_id = f"mcedit:{name}"
            variants = _facings(model_id) if kind.startswith("wall") else _rotations(model_id)
            return {"variants": variants}, {model_id: models[part]}, "replace"
    for kind in ("wall_banner", "banner"):
        if name.endswith("_" + kind) and name[:-len(kind) - 1] in _COLORS:
            if not texture_exists("entity/banner_base"):
                return None
            model_id = f"mcedit:{name}"
            model = _banner_models()["wall" if kind == "wall_banner" else "standing"]
            variants = _facings(model_id) if kind == "wall_banner" else _rotations(model_id)
            return {"variants": variants}, {model_id: model}, "replace"
    if name == "shulker_box" or (name.endswith("_shulker_box") and name[:-12] in _COLORS):
        texture = "entity/shulker/shulker" + ("" if name == "shulker_box" else "_" + name[:-12])
        if not texture_exists(texture):
            return None
        model_id = f"mcedit:{name}"
        variants = {f"facing={facing}": {"model": model_id, "x": x, "y": y}
                    for facing, (x, y) in _SHULKER_XY.items()}
        return {"variants": variants}, {model_id: _shulker_model(texture)}, "replace"
    for kind, texture in _SKULLS.items():
        floor_names = (f"{kind}_skull", f"{kind}_head")
        wall_names = (f"{kind}_wall_skull", f"{kind}_wall_head")
        if name in floor_names or name in wall_names:
            if not texture_exists(texture):
                return None
            models = _skull_models(kind, texture)
            model_id = f"mcedit:{name}"
            if name in wall_names:
                return {"variants": _facings(model_id)}, {model_id: models["wall"]}, "replace"
            # A head's rotation counts the other way round from a sign's: the
            # game sets it from the placer's own heading (SkullBlock, no +180),
            # so rotation 0 faces north and 8 (placed looking north) south.
            variants = {f"rotation={r}": {"model": model_id, "y": (22.5 * r + 180) % 360} for r in range(16)}
            return {"variants": variants}, {model_id: models["floor"]}, "replace"
    if name.endswith("copper_golem_statue"):
        stage = name.removeprefix("waxed_").removesuffix("copper_golem_statue")
        texture = f"entity/copper_golem/{stage}copper_golem"
        if not texture_exists(texture):
            return None
        model_id = f"mcedit:{name}"
        return {"variants": _facings(model_id)}, {model_id: _golem_model(texture)}, "replace"
    if name == "decorated_pot" and texture_exists("entity/decorated_pot/decorated_pot_base"):
        model_id = f"mcedit:{name}"
        return {"variants": _facings(model_id)}, {model_id: _pot_model()}, "replace"
    if name == "conduit" and texture_exists("entity/conduit/base"):
        return single({"elements": [_box((5, 5, 5), (11, 11, 11),
                                         _mob_faces("entity/conduit/base", 0, 0, 6, 6, 6))]})
    if name in ("end_portal", "end_gateway") and texture_exists("entity/end_portal"):
        return single(_portal_model(name == "end_gateway"))
    if name == "bell" and texture_exists("entity/bell/bell_body"):
        texture = "entity/bell/bell_body"
        body = {"elements": [_box((5, 6, 5), (11, 13, 11), _mob_faces(texture, 0, 0, 6, 7, 6)),
                             _box((4, 4, 4), (12, 6, 12), _mob_faces(texture, 0, 13, 8, 2, 8))]}
        return {"multipart": [{"apply": {"model": "mcedit:bell/body"}}]}, {"mcedit:bell/body": body}, "add"
    return None
