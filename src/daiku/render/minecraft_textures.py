"""Read vanilla block textures from the user's installed Minecraft client."""

from __future__ import annotations

import io
import json
from pathlib import Path
import struct
import zipfile
import zlib

import numpy as np
import pygame

from daiku.render.block_models import compile_blockstate, is_full_cube_elements as is_full_cube_model_elements
from daiku.render.chunk_mesh import MISSING_TEXTURE
from daiku.render.entity_blocks import entity_block_assets, parse_crop
from OpenGL.GL import (
    GL_CLAMP_TO_EDGE, GL_NEAREST, GL_RGBA, GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER,
    GL_TEXTURE_MIN_FILTER, GL_TEXTURE_WRAP_S, GL_TEXTURE_WRAP_T,
    GL_UNSIGNED_BYTE, glBindTexture, glGenTextures, glTexImage2D,
    glTexParameteri,
)


def _load_gray_png(data: bytes) -> pygame.Surface | None:
    """Decode 8-bit grayscale PNGs (anvil, iron blocks...) ourselves.

    SDL's loader turns grayscale images that carry a tRNS chunk into a broken
    palette, so the anvil top came out yellow. Returns None for other PNGs.
    """
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    width, height, depth, color_type, _, _, interlace = struct.unpack(">IIBBBBB", data[16:29])
    if depth != 8 or color_type not in (0, 4) or interlace:
        return None
    pos, idat, key = 8, [], None
    while pos + 8 <= len(data):
        length, kind = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + length]
        if kind == b"IDAT":
            idat.append(body)
        elif kind == b"tRNS" and color_type == 0 and length >= 2:
            key = struct.unpack(">H", body[:2])[0] & 0xFF
        pos += 12 + length
    bpp = 1 if color_type == 0 else 2
    stride = width * bpp
    raw = np.frombuffer(zlib.decompress(b"".join(idat)), np.uint8)
    if raw.size < (stride + 1) * height:
        raise ValueError("truncated PNG")
    rows = raw[:(stride + 1) * height].reshape(height, stride + 1)
    out = np.zeros((height, stride), np.int32)
    previous = np.zeros(stride, np.int32)
    for y in range(height):
        kind, line = rows[y, 0], rows[y, 1:].astype(np.int32)
        if kind == 0:
            row = line
        elif kind == 2:
            row = (line + previous) & 0xFF
        else:
            row = np.zeros(stride, np.int32)
            for x in range(stride):
                left = row[x - bpp] if x >= bpp else 0
                up = previous[x]
                if kind == 1:
                    value = left
                elif kind == 3:
                    value = (left + up) >> 1
                else:
                    corner = previous[x - bpp] if x >= bpp else 0
                    p = left + up - corner
                    pa, pb, pc = abs(p - left), abs(p - up), abs(p - corner)
                    value = left if pa <= pb and pa <= pc else (up if pb <= pc else corner)
                row[x] = (line[x] + value) & 0xFF
        out[y] = row
        previous = row
    gray = out[:, 0::bpp].astype(np.uint8)
    if color_type == 4:
        alpha = out[:, 1::2].astype(np.uint8)
    else:
        alpha = np.where(gray == key, 0, 255).astype(np.uint8) if key is not None else np.full_like(gray, 255)
    surface = pygame.Surface((width, height), pygame.SRCALPHA, 32)
    rgb = pygame.surfarray.pixels3d(surface)
    rgb[...] = gray.T[:, :, None]
    del rgb
    pygame.surfarray.pixels_alpha(surface)[...] = alpha.T
    return surface


def _parse_rgb(value) -> int | None:
    """Biome colours: 1.21.11 writes "#rrggbb"; older data packs use a packed int."""
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip().removeprefix("#")
        try:
            return int(text, 16) & 0xFFFFFF
        except ValueError:
            return None
    try:
        return int(value) & 0xFFFFFF
    except (TypeError, ValueError):
        return None


def _state_property_names(blockstate: dict) -> set[str]:
    """Property names in a blockstate file's variant keys ("facing=east,half=top")
    and multipart conditions."""
    names = set()
    for key in blockstate.get("variants", {}):
        for item in key.split(","):
            prop, sep, _value = item.partition("=")
            if sep:
                names.add(prop.strip())

    def visit(condition):
        if isinstance(condition, dict):
            for prop, value in condition.items():
                if prop in ("OR", "AND"):
                    for inner in value:
                        visit(inner)
                else:
                    names.add(prop)

    for part in blockstate.get("multipart", []):
        visit(part.get("when", {}))
    return names


def _state_property_values(blockstate: dict) -> dict[str, list[str]]:
    """{property: values in the order the file names them} of a blockstate
    file. Multipart files name only the value that adds a part (fence
    north=true): a property seen only as "true" also takes "false", and a
    wall side seen as low/tall also "none"."""
    values: dict[str, list[str]] = {}

    def add(prop, value):
        seen = values.setdefault(prop, [])
        if value not in seen:
            seen.append(value)
    for key in blockstate.get("variants", {}):
        for item in key.split(","):
            prop, sep, value = item.partition("=")
            if sep:
                add(prop.strip(), value.strip())

    def visit(condition):
        if isinstance(condition, dict):
            for prop, value in condition.items():
                if prop in ("OR", "AND"):
                    for inner in value:
                        visit(inner)
                else:
                    for one in str(value).lower().split("|"):
                        add(prop, one)
    for part in blockstate.get("multipart", []):
        visit(part.get("when", {}))
    for prop, seen in values.items():
        if set(seen) <= {"true"}:
            seen.append("false")
        elif set(seen) <= {"low", "tall"}:
            seen.insert(0, "none")
        elif all(v.isdigit() for v in seen):
            seen.sort(key=int)
    return values


class ResourcePack:
    """A resource pack: a .zip or a folder holding pack.mcmeta and assets/.
    A zip made from the pack's folder (everything one level down) works too."""

    def __init__(self, path):
        self.path = Path(path)
        self.zip = None
        self.prefix = ""
        if self.path.is_dir():
            root = self.path
            if not (root / "pack.mcmeta").is_file():
                inner = [p for p in root.iterdir() if p.is_dir() and (p / "pack.mcmeta").is_file()]
                if len(inner) != 1:
                    raise ValueError("no pack.mcmeta in this folder")
                root = inner[0]
            self.root = root
            self._names = None
        else:
            self.zip = zipfile.ZipFile(self.path)
            metas = sorted((n for n in self.zip.namelist() if n.endswith("pack.mcmeta")), key=len)
            if not metas or metas[0].count("/") > 1:
                self.zip.close()
                raise ValueError("no pack.mcmeta in this zip")
            self.prefix = metas[0][:-len("pack.mcmeta")]
            self._names = {n[len(self.prefix):] for n in self.zip.namelist() if n.startswith(self.prefix)}

    @property
    def name(self) -> str:
        return self.path.name

    def __contains__(self, name: str) -> bool:
        if self.zip is not None:
            return name in self._names
        return (self.root / name).is_file()

    def read(self, name: str) -> bytes:
        if self.zip is not None:
            return self.zip.read(self.prefix + name)
        return (self.root / name).read_bytes()

    def namelist(self):
        if self.zip is not None:
            return list(self._names)
        return [p.relative_to(self.root).as_posix() for p in self.root.rglob("*") if p.is_file()]

    def close(self):
        if self.zip is not None:
            self.zip.close()


class LayeredAssets:
    """The client jar with resource packs over it, first pack first, as the
    game stacks them: read() and membership look in each pack, then the jar."""

    def __init__(self, jar: zipfile.ZipFile, packs):
        self.jar = jar
        self.packs = list(packs)

    @property
    def NameToInfo(self):  # noqa: N802 - stands in for ZipFile.NameToInfo ("name in ...")
        return self

    def __contains__(self, name: str) -> bool:
        return any(name in pack for pack in self.packs) or name in self.jar.NameToInfo

    def read(self, name: str) -> bytes:
        for pack in self.packs:
            if name in pack:
                return pack.read(name)
        return self.jar.read(name)

    def namelist(self):
        names = set(self.jar.namelist())
        for pack in self.packs:
            names.update(pack.namelist())
        return sorted(names)


def open_resource_packs(paths):
    """(packs, problems) for the paths that can be opened as resource packs."""
    packs, problems = [], []
    for path in paths:
        if not path:
            continue
        try:
            packs.append(ResourcePack(path))
        except (OSError, ValueError, zipfile.BadZipFile) as error:
            problems.append(f"{Path(path).name}: {error}")
    return packs, problems


class MinecraftTextures:
    """Maps block IDs to face textures in one compact OpenGL atlas."""

    def __init__(self, block_ids: tuple[str, ...], resource_packs=()):
        self.atlas_id: int | None = None
        self.regions: dict[str, tuple[float, float, float, float]] = {}
        self.white_uv = (0.5 / 1024, 0.5 / 1024, 15.5 / 1024, 15.5 / 1024)
        self.block_faces: dict[str, dict[str, str]] = {}
        self.texture_colors: dict[str, tuple[int, int, int]] = {}
        self.block_tints: dict[str, dict[str, str]] = {}
        self.block_shapes: dict[str, str] = {}
        # Compiled blockstate + model data of non-cube blocks (see block_models).
        self.block_models: dict[str, dict] = {}
        self._model_textures: set[str] = set()
        # Property names each block's states use (facing, half, axis...), from
        # its blockstate file; "Keep Data Intact" carries these over on replace.
        self.block_properties: dict[str, frozenset[str]] = {}
        # {block: {property: values}}: what the block picker offers to set.
        self.block_property_values: dict[str, dict[str, list[str]]] = {}
        self.biome_colors: dict[str, dict] = {}
        self.grass_colormap = None
        self.foliage_colormap = None
        self.available = False
        self.jar_path = self._find_client_jar()
        # Resource packs over the jar's textures, models and colour maps.
        self.pack_names: list[str] = []
        self.pack_problems: list[str] = []
        if self.jar_path is None:
            return

        packs, self.pack_problems = open_resource_packs(resource_packs)
        self.pack_names = [pack.name for pack in packs]
        try:
            with zipfile.ZipFile(self.jar_path) as jar:
                archive = LayeredAssets(jar, packs)
                self._read_block_faces(archive, block_ids)
                self._read_biome_colors(archive)
                paths = sorted({path for faces in self.block_faces.values() for path in faces.values()}
                               | self._model_textures)
                # Transparent, so cut-out textures (ladders, flowers, glass, fences'
                # gaps) keep their holes; tile 0 stays opaque white for untextured faces.
                atlas = pygame.Surface((1024, 1024), flags=pygame.SRCALPHA, depth=32)
                atlas.fill((0, 0, 0, 0))
                atlas.fill((255, 255, 255, 255), (0, 0, 16, 16))
                # Tile 1: the game's missing texture (magenta and black squares),
                # for blocks with no texture here (mods, unknown ids).
                atlas.fill((0, 0, 0, 255), (16, 0, 16, 16))
                atlas.fill((248, 0, 248, 255), (16, 0, 8, 8))
                atlas.fill((248, 0, 248, 255), (24, 8, 8, 8))
                self.regions[MISSING_TEXTURE] = ((16 + 0.5) / 1024, (1024 - 16 + 0.5) / 1024,
                                                 (16 + 15.5) / 1024, (1024 - 0.5) / 1024)
                tile_index = 2
                sources: dict[str, pygame.Surface | None] = {}

                def load(path):
                    if path not in sources:
                        archive_path = f"assets/minecraft/textures/{path}.png"
                        try:
                            data = archive.read(archive_path)
                            image = _load_gray_png(data)
                            if image is None:
                                image = pygame.image.load(io.BytesIO(data), archive_path).convert_alpha()
                        except (KeyError, OSError, pygame.error, ValueError, zlib.error):
                            image = None
                        sources[path] = image
                    return sources[path]

                for path in paths:
                    if tile_index >= 64 * 64:
                        break
                    crop = parse_crop(path)
                    if crop is not None:
                        # A piece of a chest/bed entity texture (see entity_blocks).
                        source = load(crop[0])
                        if source is None:
                            continue
                        x, y, w, h = crop[1]
                        scale = source.get_width() // crop[3] or 1  # resource packs may be larger
                        try:
                            image = source.subsurface((x * scale, y * scale, w * scale, h * scale)).copy()
                        except ValueError:
                            continue
                        image = {"cw": lambda i: pygame.transform.rotate(i, -90),
                                 "ccw": lambda i: pygame.transform.rotate(i, 90),
                                 "rot180": lambda i: pygame.transform.rotate(i, 180),
                                 "flipv": lambda i: pygame.transform.flip(i, False, True)}.get(
                                     crop[2], lambda i: i)(image)
                    else:
                        image = load(path)
                        if image is None:
                            continue
                    side = image.get_width()
                    if 0 < side < image.get_height():
                        # An animation strip (water, fire...): its first frame, at
                        # any resolution (resource packs are often 32x or more).
                        image = image.subsurface((0, 0, side, side)).copy()
                    if image.get_size() != (16, 16):
                        image = pygame.transform.scale(image, (16, 16))
                    if path.endswith("_leaves"):
                        # Leaves stay solid, like the game's "fast" leaves: their
                        # inner faces are not built, so holes would show the sky.
                        image = image.copy()
                        pygame.surfarray.pixels_alpha(image)[:] = 255
                    # Average colour of the opaque pixels: the far terrain's cells.
                    alpha = pygame.surfarray.array_alpha(image).reshape(-1)
                    if (alpha > 0).any():
                        pixels_rgb = pygame.surfarray.array3d(image).reshape(-1, 3)[alpha > 0]
                        self.texture_colors[path] = tuple(
                            int(channel) for channel in pixels_rgb.mean(axis=0))
                    tile_x, tile_y = (tile_index % 64) * 16, (tile_index // 64) * 16
                    # MAX onto transparent black copies colour and alpha exactly
                    # (a normal blit would blend the colour with the background).
                    atlas.blit(image, (tile_x, tile_y), special_flags=pygame.BLEND_RGBA_MAX)
                    self.regions[path] = (
                        (tile_x + 0.5) / 1024,
                        (1024 - tile_y - 16 + 0.5) / 1024,
                        (tile_x + 15.5) / 1024,
                        (1024 - tile_y - 0.5) / 1024,
                    )
                    tile_index += 1
                if self.regions:
                    self.atlas_id = glGenTextures(1)
                    glBindTexture(GL_TEXTURE_2D, self.atlas_id)
                    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_NEAREST)
                    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_NEAREST)
                    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE)
                    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE)
                    pixels = pygame.image.tostring(atlas, "RGBA", True)
                    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, 1024, 1024, 0,
                                 GL_RGBA, GL_UNSIGNED_BYTE, pixels)
            self.available = self.atlas_id is not None
            for faces in self.block_faces.values():
                for face, path in tuple(faces.items()):
                    if path not in self.regions:
                        del faces[face]
        except (OSError, zipfile.BadZipFile):
            self.regions.clear()
            self.block_faces.clear()
            self.block_tints.clear()
            self.block_shapes.clear()
            self.block_models.clear()
            self.biome_colors.clear()
            self.grass_colormap = None
            self.foliage_colormap = None
        finally:
            for pack in packs:
                pack.close()

    @staticmethod
    def _find_client_jar() -> Path | None:
        """1.21.11's jar if installed, else the newest 1.18+ release jar
        (DAIKU_MINECRAFT_JAR overrides): see versions.newest_supported_jar."""
        from daiku import versions
        jar = versions.newest_supported_jar()
        return jar.path if jar is not None else None

    def _read_block_faces(self, archive: zipfile.ZipFile, block_ids: tuple[str, ...]) -> None:
        models: dict[str, dict | None] = {}

        def read_json(path: str):
            try:
                return json.loads(archive.read(path))
            except (KeyError, OSError, ValueError):  # a pack's file may be broken
                return None

        def resolve_model(model_id: str, depth: int = 0) -> dict:
            if depth > 12:
                return {}
            model_id = model_id.removeprefix("minecraft:")
            if model_id in models:
                return models[model_id] or {}
            data = read_json(f"assets/minecraft/models/{model_id}.json")
            if data is None:
                models[model_id] = None
                return {}
            parent = resolve_model(data["parent"], depth + 1) if data.get("parent") else {}
            merged = {
                "textures": {**parent.get("textures", {}), **data.get("textures", {})},
                "elements": data.get("elements", parent.get("elements", [])),
                # Plants built on the game's cross models; lanterns and chains
                # also have 45-degree planes but are drawn from their own models.
                "cross": (model_id.rsplit("/", 1)[-1] in ("cross", "tinted_cross", "cross_emissive")
                          or ("elements" not in data and parent.get("cross", False))),
            }
            models[model_id] = merged
            return merged

        def first_model(blockstate: dict) -> str | None:
            variants = blockstate.get("variants", {})
            if variants:
                variant = variants.get("", next(iter(variants.values())))
                if isinstance(variant, list):
                    variant = variant[0] if variant else None
                if isinstance(variant, dict):
                    return variant.get("model")
            for part in blockstate.get("multipart", []):
                apply = part.get("apply")
                if isinstance(apply, list):
                    apply = apply[0] if apply else None
                if isinstance(apply, dict) and apply.get("model"):
                    return apply["model"]
            return None

        def texture_path(value: str, textures: dict, depth: int = 0) -> str | None:
            if depth > 8:
                return None
            if value.startswith("#"):
                target = textures.get(value[1:])
                return texture_path(target, textures, depth + 1) if target else None
            if ":" in value:
                namespace, value = value.split(":", 1)
                if namespace != "minecraft":
                    return None
            value = value.removeprefix("textures/").removesuffix(".png")
            return value if value.startswith("block/") else None

        def existing_texture(value, textures):
            path = texture_path(value, textures) if value else None
            return path if path and f"assets/minecraft/textures/{path}.png" in archive.NameToInfo else None

        face_to_model_face = {"east": "east", "west": "west", "north": "north",
                              "south": "south", "top": "up", "bottom": "down"}
        for block_id in block_ids:
            namespace, _, name = block_id.partition(":")
            if namespace != "minecraft":
                continue
            state = read_json(f"assets/minecraft/blockstates/{name}.json")
            if state:
                self.block_properties[block_id] = frozenset(_state_property_names(state))
                self.block_property_values[block_id] = _state_property_values(state)
            model_name = first_model(state) if state else None
            model = resolve_model(model_name) if model_name else {}
            entity_assets = entity_block_assets(
                name, lambda path: f"assets/minecraft/textures/{path}.png" in archive.NameToInfo)
            entity_mode = entity_assets[2] if entity_assets is not None else None
            if entity_mode == "replace":
                # Chests, beds, signs, banners...: their shape comes from the
                # game's entity renderer (see entity_blocks).
                entity_state, entity_models, _ = entity_assets
                compiled = compile_blockstate(
                    entity_state, lambda model_id: entity_models.get(model_id, {}),
                    lambda value, _textures: value or None)
                if compiled is not None:
                    self.block_models[block_id] = compiled[0]
                    self.block_shapes[block_id] = "model"
                    self._model_textures.update(compiled[1])
            elif model.get("cross"):
                self.block_shapes[block_id] = "cross"
            elif state and name not in ("water", "lava", "bubble_column"):
                # Stairs, slabs, fences, doors...: drawn from the game's models.
                compiled = compile_blockstate(state, resolve_model, existing_texture)
                if compiled is not None:
                    definition, used, models_by_id = compiled
                    if not all(is_full_cube_model_elements(elements)
                               for elements in models_by_id.values() if elements):
                        self.block_models[block_id] = definition
                        self.block_shapes[block_id] = "model"
                        self._model_textures.update(used)
                        if entity_mode == "add":
                            # Parts the entity renderer draws on top (the bell's body).
                            extra_state, extra_models, _ = entity_assets
                            extra = compile_blockstate(
                                extra_state, lambda model_id: extra_models.get(model_id, {}),
                                lambda value, _textures: value or None)
                            if extra is not None:
                                definition["models"].update(extra[0]["models"])
                                definition["extra"] = [apply for _when, applies in extra[0]["multipart"]
                                                       for apply in applies]
                                self._model_textures.update(extra[1])
            textures = model.get("textures", {})
            model_faces = {}
            for element in model.get("elements", []):
                for direction, face_data in element.get("faces", {}).items():
                    if direction not in model_faces and face_data.get("texture"):
                        model_faces[direction] = face_data

            def choose(*values):
                for value in values:
                    path = texture_path(value, textures) if value else None
                    if path and f"assets/minecraft/textures/{path}.png" in archive.NameToInfo:
                        return path
                return None

            fluid = {"water": "block/water_still", "bubble_column": "block/water_still",
                     "lava": "block/lava_still"}.get(name)
            if fluid and f"assets/minecraft/textures/{fluid}.png" in archive.NameToInfo:
                # Fluid models have no elements, only a particle texture; the
                # game draws them with the still texture (first frame here).
                self.block_faces[block_id] = {face: fluid for face in face_to_model_face}
                if name != "lava":
                    self.block_tints[block_id] = {face: "water" for face in face_to_model_face}
                continue
            fallback = choose(textures.get("all"), textures.get("side"),
                              f"block/{name}")
            faces = {}
            tints = {}
            for face, direction in face_to_model_face.items():
                face_data = model_faces.get(direction, {})
                value = face_data.get("texture")
                path = choose(value)
                if path is None:
                    key = "top" if face == "top" else "bottom" if face == "bottom" else "side"
                    path = choose(textures.get(key), textures.get("all"), fallback,
                                  f"block/{name}")
                if path:
                    faces[face] = path
                    if "tintindex" in face_data:
                        if name.endswith("_leaves"):
                            tints[face] = "foliage"
                        elif name in ("short_grass", "tall_grass", "fern", "large_fern",
                                      "sugar_cane", "seagrass", "tall_seagrass", "vine",
                                      "glow_lichen", "mangrove_propagule"):
                            tints[face] = "grass"
            if faces:
                self.block_faces[block_id] = faces
            if tints:
                self.block_tints[block_id] = tints
        # Worlds of 1.18 - 1.21.8 still use the blocks' old names: draw them
        # like today's (the jar no longer has the old ones).
        for old, new in (("minecraft:grass", "minecraft:short_grass"), ("minecraft:chain", "minecraft:iron_chain")):
            for table in (self.block_properties, self.block_property_values, self.block_models,
                          self.block_shapes, self.block_faces, self.block_tints):
                if new in table and old not in table:
                    table[old] = table[new]

    def _read_biome_colors(self, archive: zipfile.ZipFile) -> None:
        biome_prefix = "data/minecraft/worldgen/biome/"
        # Biomes are game data, which resource packs do not change: the jar's.
        jar = getattr(archive, "jar", archive)
        for path in jar.namelist():
            if not path.startswith(biome_prefix) or not path.endswith(".json"):
                continue
            try:
                definition = json.loads(jar.read(path))
            except json.JSONDecodeError:
                continue
            effects = definition.get("effects", {})
            name = "minecraft:" + path[len(biome_prefix):-5]
            self.biome_colors[name] = {
                "temperature": float(definition.get("temperature", 0.5)),
                "downfall": float(definition.get("downfall", 0.5)),
                "grass_color": _parse_rgb(effects.get("grass_color")),
                "foliage_color": _parse_rgb(effects.get("foliage_color")),
                "water_color": _parse_rgb(effects.get("water_color")),
                "grass_color_modifier": effects.get("grass_color_modifier", "none"),
            }

        colormap_path = "assets/minecraft/textures/colormap/grass.png"
        try:
            image = pygame.image.load(io.BytesIO(archive.read(colormap_path)), colormap_path).convert()
            if image.get_size() == (256, 256):
                self.grass_colormap = pygame.surfarray.array3d(image).astype(np.uint8)
                self.grass_colormap.setflags(write=False)
        except (KeyError, OSError, pygame.error):
            self.grass_colormap = None

        colormap_path = "assets/minecraft/textures/colormap/foliage.png"
        try:
            image = pygame.image.load(io.BytesIO(archive.read(colormap_path)), colormap_path).convert()
            if image.get_size() == (256, 256):
                self.foliage_colormap = pygame.surfarray.array3d(image).astype(np.uint8)
                self.foliage_colormap.setflags(write=False)
        except (KeyError, OSError, pygame.error):
            self.foliage_colormap = None

    def close(self) -> None:
        from OpenGL.GL import glDeleteTextures

        if self.atlas_id is not None:
            glDeleteTextures([self.atlas_id])
        self.atlas_id = None
        self.regions.clear()
