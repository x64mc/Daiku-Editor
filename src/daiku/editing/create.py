"""Things made from a formula, text or a picture: WorldEdit's //generate,
3D text, pixel / map art and heightmaps. Pure functions (numpy, pygame for
fonts and images); the Filter panel's Create group calls them."""
from __future__ import annotations

import ast
import math
import operator

import numpy as np

from daiku.editing.schematic import Schematic
from daiku.world.chunk import BlockState

AIR = BlockState("minecraft:air")
MAX_ART = 512  # widest picture or text, in blocks

# ---- Shape from an expression ----

_FUNCTIONS = {
    "abs": np.abs, "sqrt": lambda v: np.sqrt(np.maximum(v, 0)), "sin": np.sin, "cos": np.cos, "tan": np.tan,
    "asin": lambda v: np.arcsin(np.clip(v, -1, 1)), "acos": lambda v: np.arccos(np.clip(v, -1, 1)),
    "atan": np.arctan, "atan2": np.arctan2, "floor": np.floor, "ceil": np.ceil, "round": np.round,
    "exp": lambda v: np.exp(np.minimum(v, 80)), "ln": lambda v: np.log(np.maximum(v, 1e-12)),
    "log": lambda v: np.log(np.maximum(v, 1e-12)), "min": np.minimum, "max": np.maximum,
    "mod": np.mod, "pow": np.power, "sign": np.sign,
}
_CONSTANTS = {"pi": math.pi, "e": math.e}
_BINARY = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
           ast.Mod: np.mod, ast.Pow: np.power}
_COMPARE = {ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge,
            ast.Eq: operator.eq, ast.NotEq: operator.ne}
EXPRESSION_EXAMPLES = ("x^2 + y^2 + z^2 < 1", "abs(x) + abs(y) + abs(z) < 1",
                       "(sqrt(x^2 + z^2) - 0.6)^2 + y^2 < 0.1", "y < sin(x * pi) * cos(z * pi) * 0.5")


class ExpressionError(ValueError):
    pass


def parse_expression(text: str):
    """A function (x, y, z numpy arrays) -> bool array for a WorldEdit-like
    expression: x y z run -1..1 over the selection; ^ is power; && || ! and
    "and or not" combine tests. Only arithmetic, the functions above and
    pi / e are allowed: nothing else can run."""
    source = (text or "").strip()
    if not source:
        raise ExpressionError("Type an expression, e.g. x^2 + y^2 + z^2 < 1")
    source = (source.replace("^", "**").replace("&&", " and ").replace("||", " or ")
              .replace("!=", " __ne__ ").replace("!", " not ").replace(" __ne__ ", "!="))
    try:
        tree = ast.parse(source, mode="eval")
    except SyntaxError as error:
        raise ExpressionError(f"Not a valid expression ({error.msg})") from None
    names = {"x", "y", "z"}

    def check(node):
        if isinstance(node, ast.Expression):
            return check(node.body)
        if isinstance(node, ast.Constant):
            if not isinstance(node.value, (int, float)) or isinstance(node.value, bool):
                raise ExpressionError("Only numbers can be used")
            return
        if isinstance(node, ast.Name):
            if node.id not in names and node.id not in _CONSTANTS:
                raise ExpressionError(f"Unknown name: {node.id}")
            return
        if isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
            check(node.left)
            return check(node.right)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd, ast.Not)):
            return check(node.operand)
        if isinstance(node, ast.BoolOp):
            for value in node.values:
                check(value)
            return
        if isinstance(node, ast.Compare) and all(type(op) in _COMPARE for op in node.ops):
            check(node.left)
            for value in node.comparators:
                check(value)
            return
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCTIONS
                and not node.keywords):
            for value in node.args:
                check(value)
            return
        raise ExpressionError("Only arithmetic, comparisons and math functions are allowed")
    check(tree)

    def run(node, env):
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            return env[node.id] if node.id in env else _CONSTANTS[node.id]
        if isinstance(node, ast.BinOp):
            return _BINARY[type(node.op)](run(node.left, env), run(node.right, env))
        if isinstance(node, ast.UnaryOp):
            value = run(node.operand, env)
            if isinstance(node.op, ast.Not):
                return np.logical_not(value)
            return -value if isinstance(node.op, ast.USub) else value
        if isinstance(node, ast.BoolOp):
            values = [run(value, env) for value in node.values]
            combine = np.logical_and if isinstance(node.op, ast.And) else np.logical_or
            result = values[0]
            for value in values[1:]:
                result = combine(result, value)
            return result
        if isinstance(node, ast.Compare):
            left, result = run(node.left, env), True
            for op, right_node in zip(node.ops, node.comparators):
                right = run(right_node, env)
                result = np.logical_and(result, _COMPARE[type(op)](left, right))
                left = right
            return result
        return _FUNCTIONS[node.func.id](*[run(value, env) for value in node.args])

    body = tree.body

    def test(x, y, z):
        with np.errstate(all="ignore"):
            value = run(body, {"x": x, "y": y, "z": z})
            value = np.asarray(value)
            if value.dtype != bool:
                value = np.nan_to_num(value, nan=0.0) > 0  # a number: positive means inside
        return value
    test(np.zeros(1), np.zeros(1), np.zeros(1))  # a typo in a function's arguments shows now
    return test


def expression_inside(text: str, low, high):
    """inside(xs, ys, zs) for box_edit_iter: the expression in the box, x y z
    scaled to -1..1 across it (block centres)."""
    test = parse_expression(text)

    def norm(values, axis):
        span = high[axis] - low[axis] + 1
        return (np.asarray(values, dtype=np.float64) - low[axis] + 0.5) / span * 2.0 - 1.0

    def inside(xs, ys, zs):
        return np.asarray(test(norm(xs, 0), norm(ys, 1), norm(zs, 2)), dtype=bool)
    return inside


# ---- Building blocks into a schematic ----

def schematic_from_grid(grid: np.ndarray, palette) -> Schematic:
    """grid [y][z][x] of palette indices (0 = air)."""
    return Schematic(np.ascontiguousarray(grid, dtype=np.uint32), [AIR] + list(palette))


def _layout(mask: np.ndarray, depth: int, standing: bool) -> np.ndarray:
    """mask [row][col] (row 0 = top) -> blocks [y][z][x]: standing up in X/Y
    and ``depth`` deep along Z, or lying flat in X/Z and ``depth`` high."""
    rows, cols = mask.shape
    if standing:
        picture = mask[::-1]  # y grows upward
        return np.repeat(picture[:, None, :], depth, axis=1)
    return np.repeat(mask[None, :, :], depth, axis=0)


def text_mask(text: str, height: int, bold=False, font_name=None) -> np.ndarray:
    """The text as a bool [row][col] grid ``height`` blocks tall (lines
    separated by newlines; Japanese works when a font for it is installed)."""
    import pygame
    if not pygame.font.get_init():
        pygame.font.init()
    lines = [line for line in (text or "").split("\n")] or [""]
    if not any(line.strip() for line in lines):
        raise ValueError("Type some text first")
    scale = max(4, min(16, 256 // max(1, height)))
    names = font_name or "meiryo,yugothic,msgothic,notosanscjkjp,arialunicodems,arial"
    # Height means the capital letters' height, as in a sign maker.
    probe = pygame.font.SysFont(names, 100, bold=bold).metrics("H")[0]
    cap = (probe[3] - probe[2]) if probe and probe[3] > probe[2] else 72
    font = pygame.font.SysFont(names, max(8, round(100 * height * scale / cap)), bold=bold)
    surfaces = [font.render(line or " ", True, (255, 255, 255), (0, 0, 0)) for line in lines]
    width = max(s.get_width() for s in surfaces)
    line_height = font.get_linesize()
    canvas = pygame.Surface((width, line_height * len(surfaces)))
    canvas.fill((0, 0, 0))
    for i, surface in enumerate(surfaces):
        canvas.blit(surface, (0, i * line_height))
    rows = max(1, round(canvas.get_height() / scale))
    cols = max(1, round(canvas.get_width() / scale))
    if cols > MAX_ART:
        raise ValueError(f"The text would be {cols} blocks wide (most is {MAX_ART}); make it smaller")
    small = pygame.transform.smoothscale(canvas, (cols, rows))
    values = pygame.surfarray.array3d(small)[:, :, 0].T  # [row][col]
    mask = values >= 110
    # Trim empty rows/columns around the letters.
    rows_used = np.flatnonzero(mask.any(axis=1))
    cols_used = np.flatnonzero(mask.any(axis=0))
    if rows_used.size == 0:
        raise ValueError("No font could draw this text")
    return mask[rows_used[0]:rows_used[-1] + 1, cols_used[0]:cols_used[-1] + 1]


def text_schematic(text: str, height: int, depth: int, standing: bool, state: BlockState,
                   bold=False) -> Schematic:
    mask = text_mask(text, height, bold)
    return schematic_from_grid(_layout(mask, depth, standing).astype(np.uint32), [state])


# ---- Pixel art ----

# Average colours of the wool and concrete textures: used when no textures are loaded.
DYES = ("white", "orange", "magenta", "light_blue", "yellow", "lime", "pink", "gray", "light_gray",
        "cyan", "purple", "blue", "brown", "green", "red", "black")
_WOOL = ((233, 236, 236), (240, 118, 19), (189, 68, 179), (58, 175, 217), (248, 197, 39), (112, 185, 25),
         (237, 141, 172), (62, 68, 71), (142, 142, 134), (21, 137, 145), (121, 42, 172), (53, 57, 157),
         (114, 71, 40), (84, 109, 27), (160, 39, 34), (20, 21, 25))
_CONCRETE = ((207, 213, 214), (224, 97, 0), (169, 48, 159), (35, 137, 198), (240, 175, 21), (94, 168, 24),
             (213, 101, 142), (54, 57, 61), (125, 125, 115), (21, 119, 136), (100, 31, 156), (44, 46, 143),
             (96, 59, 31), (73, 91, 36), (142, 32, 32), (8, 10, 15))
KNOWN_COLOURS = {**{f"minecraft:{d}_wool": c for d, c in zip(DYES, _WOOL)},
                 **{f"minecraft:{d}_concrete": c for d, c in zip(DYES, _CONCRETE)}}
_EXTRA = ("stone", "cobblestone", "smooth_stone", "andesite", "diorite", "granite", "deepslate", "tuff",
          "oak_planks", "spruce_planks", "birch_planks", "jungle_planks", "acacia_planks", "dark_oak_planks",
          "cherry_planks", "mangrove_planks", "crimson_planks", "warped_planks", "sandstone", "red_sandstone",
          "bricks", "mud_bricks", "quartz_block", "obsidian", "gold_block", "diamond_block", "emerald_block",
          "lapis_block", "redstone_block", "coal_block", "iron_block", "copper_block", "snow_block", "clay",
          "terracotta", "prismarine", "dark_prismarine", "netherrack", "nether_bricks", "end_stone",
          "purpur_block", "packed_ice", "dried_kelp_block", "hay_block", "bone_block", "honeycomb_block",
          "glowstone", "sea_lantern", "dirt", "mud", "moss_block", "sponge", "melon", "pumpkin")
PALETTES = ("Wool", "Wool & Concrete", "Many Blocks")


def palette_blocks(palette: str, block_faces=None, texture_colors=None, top=False):
    """[(BlockState, (r, g, b))] for a palette: colours from the loaded
    textures (side face, or top for flat art) when there are, else built in."""
    names = [f"minecraft:{d}_wool" for d in DYES]
    if palette != "Wool":
        names += [f"minecraft:{d}_concrete" for d in DYES]
    if palette == "Many Blocks":
        names += [f"minecraft:{d}_terracotta" for d in DYES] + [f"minecraft:{n}" for n in _EXTRA]
    out = []
    for name in names:
        rgb = None
        faces = (block_faces or {}).get(name)
        if faces and texture_colors:
            order = ("top", "up", "north", "side") if top else ("north", "side", "south", "top", "up")
            path = next((faces[f] for f in order if f in faces), None) or next(iter(faces.values()), None)
            rgb = texture_colors.get(path)
        if rgb is None:
            rgb = KNOWN_COLOURS.get(name)
        if rgb is not None:
            out.append((BlockState(name), tuple(int(c) for c in rgb[:3])))
    return out


def _to_lab(rgb: np.ndarray) -> np.ndarray:
    """sRGB 0..255 -> CIE Lab (colour distance close to what the eye sees)."""
    c = np.asarray(rgb, dtype=np.float64) / 255.0
    c = np.where(c > 0.04045, ((c + 0.055) / 1.055) ** 2.4, c / 12.92)
    xyz = c @ np.array([[0.4124, 0.2126, 0.0193], [0.3576, 0.7152, 0.1192], [0.1805, 0.0722, 0.9505]])
    xyz /= np.array([0.95047, 1.0, 1.08883])
    f = np.where(xyz > 0.008856, np.cbrt(xyz), 7.787 * xyz + 16 / 116)
    return np.stack([116 * f[..., 1] - 16, 500 * (f[..., 0] - f[..., 1]), 200 * (f[..., 1] - f[..., 2])], -1)


def load_picture(path, width: int):
    """An image file scaled to ``width`` blocks: (rgb [row][col][3] float, alpha [row][col])."""
    import pygame
    image = pygame.image.load(str(path))
    image = image.convert_alpha() if pygame.display.get_init() and pygame.display.get_surface() else image
    w, h = image.get_size()
    width = max(1, min(MAX_ART, int(width)))
    height = max(1, round(h * width / w))
    if height > MAX_ART:
        height, width = MAX_ART, max(1, round(w * MAX_ART / h))
    if (width, height) != (w, h):
        image = pygame.transform.smoothscale(image.convert_alpha() if image.get_bitsize() < 24 else image,
                                             (width, height))
    rgb = pygame.surfarray.array3d(image).transpose(1, 0, 2).astype(np.float64)
    try:
        alpha = pygame.surfarray.array_alpha(image).T
    except Exception:
        alpha = np.full(rgb.shape[:2], 255, dtype=np.uint8)
    return rgb, alpha


def _distance(lab, table):
    """CIE94 colour difference² between Lab pixels [..., 3] and table [n, 3]
    (hue counts more than saturation, as for the eye)."""
    lab = lab[..., None, :]
    d = lab - table
    c1 = np.hypot(lab[..., 1], lab[..., 2])
    c2 = np.hypot(table[:, 1], table[:, 2])
    dc = c1 - c2
    dh2 = np.maximum(d[..., 1] ** 2 + d[..., 2] ** 2 - dc ** 2, 0.0)
    return d[..., 0] ** 2 + (dc / (1 + 0.045 * c1)) ** 2 + dh2 / (1 + 0.015 * c1) ** 2


def match_colours(rgb: np.ndarray, colours, dither=False) -> np.ndarray:
    """Index of the nearest colour for each pixel; Floyd-Steinberg when dithering."""
    table = np.asarray(colours, dtype=np.float64)
    lab_table = _to_lab(table)
    if not dither:
        lab = _to_lab(rgb)
        best = np.empty(rgb.shape[:2], dtype=np.int64)
        for row in range(rgb.shape[0]):  # a row at a time: small memory for big pictures
            best[row] = np.argmin(_distance(lab[row], lab_table), axis=1)
        return best
    work = rgb.copy()
    rows, cols = work.shape[:2]
    best = np.empty((rows, cols), dtype=np.int64)
    for row in range(rows):
        for col in range(cols):
            pixel = np.clip(work[row, col], 0, 255)
            index = int(np.argmin(_distance(_to_lab(pixel), lab_table)))
            best[row, col] = index
            error = pixel - table[index]
            if col + 1 < cols:
                work[row, col + 1] += error * 7 / 16
            if row + 1 < rows:
                if col > 0:
                    work[row + 1, col - 1] += error * 3 / 16
                work[row + 1, col] += error * 5 / 16
                if col + 1 < cols:
                    work[row + 1, col + 1] += error * 1 / 16
    return best


def pixel_art_schematic(path, width: int, standing: bool, palette: str, dither=False,
                        block_faces=None, texture_colors=None) -> Schematic:
    rgb, alpha = load_picture(path, width)
    blocks = palette_blocks(palette, block_faces, texture_colors, top=not standing)
    if not blocks:
        raise ValueError("No blocks in this palette")
    best = match_colours(rgb, [colour for _state, colour in blocks], dither)
    grid = np.where(alpha >= 128, best + 1, 0)  # see-through pixels stay air
    return schematic_from_grid(_layout(grid, 1, standing), [state for state, _colour in blocks])


# ---- Heightmaps ----

def heightmap_grid(path, size_x: int, size_z: int) -> np.ndarray:
    """The image's brightness (0..1) stretched over size_x by size_z blocks: [z][x]."""
    import pygame
    image = pygame.image.load(str(path))
    if image.get_size() != (size_x, size_z):
        if image.get_bitsize() < 24:
            image = image.convert(24) if pygame.display.get_init() and pygame.display.get_surface() else image
        image = pygame.transform.smoothscale(image, (size_x, size_z)) if image.get_bitsize() >= 24 \
            else pygame.transform.scale(image, (size_x, size_z))
    rgb = pygame.surfarray.array3d(image).transpose(1, 0, 2).astype(np.float64)
    return (rgb @ np.array([0.299, 0.587, 0.114])) / 255.0


def heightmap_tops(grid: np.ndarray, low_y: int, high_y: int) -> np.ndarray:
    """Top block y for each column: black is the bottom, white the top."""
    return np.round(low_y + grid * (high_y - low_y)).astype(np.int64)


def heightmap_insides(tops: np.ndarray, low, mode: str):
    """(below, surface, above) inside functions for a heightmap over the box
    at ``low``: the column under its top, the top block, the air above.
    ``mode`` Set / Raise only / Lower only picks which are used (None)."""
    def column(xs, zs):
        return tops[np.clip(zs - low[2], 0, tops.shape[0] - 1), np.clip(xs - low[0], 0, tops.shape[1] - 1)]

    def below(xs, ys, zs):
        return ys < column(xs, zs)

    def surface(xs, ys, zs):
        return ys == column(xs, zs)

    def above(xs, ys, zs):
        return ys > column(xs, zs)
    if mode == "Raise only":
        return below, surface, None
    if mode == "Lower only":
        return None, None, above
    return below, surface, above
