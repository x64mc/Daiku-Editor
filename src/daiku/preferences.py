"""Options and waypoints, kept beside the recent worlds list in
%APPDATA%\\DaikuEditor (DAIKU_SETTINGS_DIR in tests). Waypoints are stored
here per world, never inside the world folder."""
from __future__ import annotations

import json
import os
from pathlib import Path

from daiku.recent import settings_directory

DEFAULT_OPTIONS = {
    "mouse_sensitivity": 1.0,   # x 0.18 degrees per pixel
    "invert_mouse": False,
    "move_speed": 1.0,          # x 36 blocks per second
    "fov": 65,
    "show_hints": True,
    # Folders ("" = the default): Import / Export / the schematics library
    # (default Documents\MCEdit\Schematics), and F2 screenshots (default
    # beside DaikuEditor.exe, or in the settings folder).
    "schematic_folder": "",
    "screenshot_folder": "",
    # A resource pack (.zip or folder) over the game's block textures; "" = none.
    "resource_pack": "",
    # UI language: "auto" (the Windows display language) or a code such as "ja" (see i18n).
    "language": "auto",
    # The View panel's sliders, in chunks: how far terrain is drawn, and how
    # far it is drawn in full detail (past it: surface tiles, then far terrain).
    "view_distance": 8,
    "detail_distance": 8,
    # Show > Hide Back Faces: cube faces seen from behind are not drawn, as in
    # MCEdit, so hollows show from inside the ground.
    "hide_back_faces": True,
    # Show > Mod Block Outlines: a thin glowing rim round blocks the game's
    # textures do not know (a mod's), so they stand out.
    "mod_block_outline": True,
    # Frame rate: the cap (0 = none), vertical sync, and a slower pace while
    # nothing moves (less heat and fan noise).
    "fps_limit": 60,
    "vsync": True,
    "idle_slowdown": True,
    # Select / Chunk panel: how strongly the selection box is shaded (alpha, %).
    "selection_opacity": 25,
    "chunk_selection_opacity": 25,
}
LIMITS = {"mouse_sensitivity": (0.2, 3.0), "move_speed": (0.25, 5.0), "fov": (40, 110),
          "view_distance": (2, 128), "detail_distance": (2, 48), "fps_limit": (0, 240),
          "selection_opacity": (0, 80), "chunk_selection_opacity": (0, 80)}
FPS_CHOICES = (30, 60, 120, 144, 0)  # 0 = no cap


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    staged = path.with_suffix(".tmp")
    staged.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(staged, path)


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def clamp_option(key, value):
    default = DEFAULT_OPTIONS[key]
    if isinstance(default, bool):
        return bool(value)
    if isinstance(default, str):
        return value if isinstance(value, str) else default
    try:
        value = type(default)(value)
    except (TypeError, ValueError):
        return default
    low, high = LIMITS.get(key, (value, value))
    return max(low, min(high, value))


def load_options() -> dict:
    stored = _read_json(settings_directory() / "options.json", {})
    options = dict(DEFAULT_OPTIONS)
    if isinstance(stored, dict):
        for key in DEFAULT_OPTIONS:
            if key in stored:
                options[key] = clamp_option(key, stored[key])
    return options


def save_options(options: dict) -> None:
    try:
        _write_json(settings_directory() / "options.json", {k: options[k] for k in DEFAULT_OPTIONS})
    except OSError:
        pass


# The notice shown at the first start (alpha, no warranty, back up first).
# Raise the number when its text changes in substance: it is then shown again.
NOTICE_VERSION = 1


def notice_accepted() -> bool:
    stored = _read_json(settings_directory() / "notice.json", {})
    return isinstance(stored, dict) and stored.get("accepted") == NOTICE_VERSION


def accept_notice() -> None:
    try:
        _write_json(settings_directory() / "notice.json", {"accepted": NOTICE_VERSION})
    except OSError:
        pass  # asked again at the next start


def _world_key(world_path) -> str:
    return os.path.normcase(str(Path(world_path).resolve()))


def load_waypoints(world_path) -> list:
    """[{"name", "dimension", "pos": [x, y, z], "yaw", "pitch"}] of one world."""
    stored = _read_json(settings_directory() / "waypoints.json", {})
    entries = stored.get(_world_key(world_path), []) if isinstance(stored, dict) else []
    out = []
    for entry in entries if isinstance(entries, list) else ():
        try:
            out.append({"name": str(entry["name"]), "dimension": str(entry.get("dimension", "Overworld")),
                        "pos": [float(v) for v in entry["pos"]][:3], "yaw": float(entry.get("yaw", 0.0)),
                        "pitch": float(entry.get("pitch", 0.0))})
        except (KeyError, TypeError, ValueError):
            continue
    return out


def save_waypoints(world_path, waypoints: list) -> None:
    path = settings_directory() / "waypoints.json"
    stored = _read_json(path, {})
    if not isinstance(stored, dict):
        stored = {}
    key = _world_key(world_path)
    if waypoints:
        stored[key] = waypoints
    else:
        stored.pop(key, None)
    try:
        _write_json(path, stored)
    except OSError:
        pass
