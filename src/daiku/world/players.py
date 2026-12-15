"""Players and the world spawn (MCEdit's Player and Spawn tools).

The single player lives in level.dat (Data.Player); every player who has
joined also has playerdata/<uuid>.dat. Moving the single player updates
both, so the game finds the new place whichever it reads. The world spawn
is Data.spawn {pos, dimension, yaw, pitch} since 1.21.9 (SpawnX/Y/Z before).
Edits stay in memory until JavaWorld.save().
"""

from __future__ import annotations

import gzip
import uuid as uuid_module
from dataclasses import dataclass

import nbtlib
from nbtlib.tag import Compound, Double, Float, Int, IntArray, List, String

SINGLE_PLAYER = "Player (Single Player)"
DIMENSION_IDS = {"Overworld": "minecraft:overworld", "Nether": "minecraft:the_nether",
                 "End": "minecraft:the_end"}
DIMENSION_NAMES = {value: key for key, value in DIMENSION_IDS.items()}


@dataclass(frozen=True)
class PlayerPlace:
    pos: tuple  # feet (x, y, z)
    yaw: float
    pitch: float
    dimension: str  # "Overworld" / "Nether" / "End"


def _uuid_text(tag) -> str | None:
    try:
        raw = b"".join(int(v).to_bytes(4, "big", signed=True) for v in tag)
        return str(uuid_module.UUID(bytes=raw))
    except (TypeError, ValueError):
        return None


def _dimension_name(tag) -> str:
    if tag is None:
        return "Overworld"
    if isinstance(tag, (int, Int)) or str(tag).lstrip("-").isdigit():
        return {0: "Overworld", -1: "Nether", 1: "End"}.get(int(tag), "Overworld")
    return DIMENSION_NAMES.get(str(tag), "Overworld")


def _place_of(player) -> PlayerPlace | None:
    pos = player.get("Pos")
    if pos is None or len(pos) < 3:
        return None
    rotation = player.get("Rotation") or (0.0, 0.0)
    return PlayerPlace(tuple(float(v) for v in pos[:3]),
                       float(rotation[0]) if len(rotation) else 0.0,
                       float(rotation[1]) if len(rotation) > 1 else 0.0,
                       _dimension_name(player.get("Dimension")))


def _apply_place(player, place: PlayerPlace) -> None:
    player["Pos"] = List[Double]([Double(v) for v in place.pos])
    player["Rotation"] = List[Float]([Float(place.yaw), Float(place.pitch)])
    old = player.get("Dimension")
    if isinstance(old, nbtlib.tag.Numeric):  # before 1.16: 0, -1, 1
        player["Dimension"] = Int({"Overworld": 0, "Nether": -1, "End": 1}[place.dimension])
    else:
        player["Dimension"] = String(DIMENSION_IDS[place.dimension])
    # Arrive standing still, as MCEdit does not carry a fall over.
    player["Motion"] = List[Double]([Double(0.0), Double(0.0), Double(0.0)])
    if "fall_distance" in player:
        player["fall_distance"] = Double(0.0)


class Players:
    """The world's players; keeps the playerdata files it reads or changes."""

    def __init__(self, world):
        self.world = world
        self.directory = world.path / "playerdata"
        self._files = {}  # uuid -> nbtlib.File
        self.dirty = set()  # uuids of changed playerdata files
        self.level_dirty = False

    def _level_player(self):
        return self.world.level_data.get("Data", {}).get("Player")

    def _file(self, player_uuid):
        if player_uuid not in self._files:
            path = self.directory / f"{player_uuid}.dat"
            with gzip.open(path, "rb") as stream:
                self._files[player_uuid] = nbtlib.File.parse(stream, byteorder="big")
        return self._files[player_uuid]

    def names(self) -> list:
        """MCEdit's player list: the single player first, then the others by uuid."""
        names = []
        level_player = self._level_player()
        level_uuid = _uuid_text(level_player.get("UUID")) if level_player is not None else None
        if level_player is not None and _place_of(level_player):
            names.append(SINGLE_PLAYER)
        if self.directory.is_dir():
            for path in sorted(self.directory.glob("*.dat")):
                if path.stem != level_uuid:
                    try:
                        uuid_module.UUID(path.stem)
                    except ValueError:
                        continue
                    names.append(path.stem)
        return names

    def uuid_ints(self, name):
        """The player's UUID as the game's four ints (for the default skin), or None."""
        try:
            if name == SINGLE_PLAYER:
                tag = self._level_player()
                value = tag.get("UUID") if tag is not None else None
                return [int(v) for v in value] if value is not None and len(value) == 4 else None
            raw = uuid_module.UUID(name).bytes
        except (OSError, EOFError, ValueError, TypeError):
            return None
        return [int.from_bytes(raw[i:i + 4], "big", signed=True) for i in range(0, 16, 4)]

    def place(self, name) -> PlayerPlace | None:
        try:
            tag = self._level_player() if name == SINGLE_PLAYER else self._file(name)
        except (OSError, EOFError, ValueError):
            return None
        return _place_of(tag) if tag is not None else None

    def move(self, name, place: PlayerPlace) -> None:
        if name == SINGLE_PLAYER:
            level_player = self._level_player()
            _apply_place(level_player, place)
            self.level_dirty = True
            twin = _uuid_text(level_player.get("UUID"))
            if twin and (self.directory / f"{twin}.dat").is_file():
                _apply_place(self._file(twin), place)
                self.dirty.add(twin)
        else:
            _apply_place(self._file(name), place)
            self.dirty.add(name)

    # ---- World spawn ----

    def spawn(self) -> PlayerPlace:
        data = self.world.level_data.get("Data", {})
        spawn = data.get("spawn")
        if spawn is not None and spawn.get("pos") is not None and len(spawn["pos"]) >= 3:
            x, y, z = (int(v) for v in spawn["pos"][:3])
            return PlayerPlace((x, y, z), float(spawn.get("yaw", 0.0)), float(spawn.get("pitch", 0.0)),
                               _dimension_name(spawn.get("dimension")))
        return PlayerPlace((int(data.get("SpawnX", 0)), int(data.get("SpawnY", 64)), int(data.get("SpawnZ", 0))),
                           float(data.get("SpawnAngle", 0.0)), 0.0, "Overworld")

    def set_spawn(self, place: PlayerPlace) -> None:
        data = self.world.level_data["Data"]
        x, y, z = (int(v) for v in place.pos)
        if "spawn" in data or "SpawnX" not in data:
            data["spawn"] = Compound({"pos": IntArray([Int(x), Int(y), Int(z)]),
                                      "dimension": String(DIMENSION_IDS[place.dimension]),
                                      "yaw": Float(place.yaw), "pitch": Float(place.pitch)})
        else:  # worlds from before 1.21.9
            data["SpawnX"], data["SpawnY"], data["SpawnZ"] = Int(x), Int(y), Int(z)
        self.level_dirty = True

    # ---- Saving ----

    def has_unsaved_changes(self) -> bool:
        return self.level_dirty or bool(self.dirty)

    def save(self) -> int:
        from daiku.storage.backups import save_file_with_backups
        saved = 0
        if self.level_dirty:
            save_file_with_backups(self.world.level_dat_path, lambda staged: self.world.level_data.save(
                staged, gzipped=True, byteorder="big"))
            self.level_dirty = False
            saved += 1
        for player_uuid in sorted(self.dirty):
            save_file_with_backups(self.directory / f"{player_uuid}.dat",
                                   lambda staged, f=self._files[player_uuid]: f.save(
                                       staged, gzipped=True, byteorder="big"))
            saved += 1
        self.dirty.clear()
        return saved


@dataclass
class PlayerChange:
    """One undoable move of a player or the spawn."""
    name: str  # a player name, or "spawn"
    before: PlayerPlace
    after: PlayerPlace

    def apply(self, players: Players, undo: bool) -> PlayerPlace:
        place = self.before if undo else self.after
        if self.name == "spawn":
            players.set_spawn(place)
        else:
            players.move(self.name, place)
        return place
