"""Minecraft Java versions: a world's DataVersion (level.dat) gives its
version; the launcher's .minecraft/versions folder gives the client jars
that are installed, each read once for its own DataVersion.

The editor works on chunks in the 1.18+ format (sections with
"block_states" palettes). Older worlds (1.2 - 1.17, Anvil .mca regions)
are read into that shape and written back in their own format by
world.legacy_chunks."""

from __future__ import annotations

import json
import os
import stat
import zipfile
from functools import lru_cache
from pathlib import Path

# Release DataVersions (minecraft.wiki "Data version"); jars from 1.14 on
# also say it themselves in version.json, which wins for newer releases.
RELEASES = {
    169: "1.9", 184: "1.9.4", 510: "1.10", 512: "1.10.2", 819: "1.11", 922: "1.11.2",
    1139: "1.12", 1241: "1.12.1", 1343: "1.12.2",
    1519: "1.13", 1628: "1.13.1", 1631: "1.13.2",
    1952: "1.14", 1957: "1.14.1", 1963: "1.14.2", 1968: "1.14.3", 1976: "1.14.4",
    2225: "1.15", 2227: "1.15.1", 2230: "1.15.2",
    2566: "1.16", 2567: "1.16.1", 2578: "1.16.2", 2580: "1.16.3", 2584: "1.16.4", 2586: "1.16.5",
    2724: "1.17", 2730: "1.17.1",
    2860: "1.18", 2865: "1.18.1", 2975: "1.18.2",
    3105: "1.19", 3117: "1.19.1", 3120: "1.19.2", 3218: "1.19.3", 3337: "1.19.4",
    3463: "1.20", 3465: "1.20.1", 3578: "1.20.2", 3698: "1.20.3", 3700: "1.20.4",
    3837: "1.20.5", 3839: "1.20.6",
    3953: "1.21", 3955: "1.21.1", 4080: "1.21.2", 4082: "1.21.3", 4189: "1.21.4",
    4325: "1.21.5", 4435: "1.21.6", 4438: "1.21.7", 4440: "1.21.8", 4554: "1.21.9",
    4556: "1.21.10", 4671: "1.21.11",
    # Not opened yet (FIRST_UNSUPPORTED): listed so that their name can be shown.
    4786: "26.1", 4790: "26.1.2", 4903: "26.2", 5023: "26.3", 5136: "26.4",
}

FIRST_SUPPORTED = 2860   # 1.18: sections with block_states palettes, -64..319
TESTED_UP_TO = 4671      # 1.21.11
# 26.1 (from its first snapshot): regions under dimensions/minecraft/<name>/,
# players under players/data, game rules and weather out of level.dat; later
# releases change the chunks as well. Such a world is refused, not opened.
FIRST_UNSUPPORTED = 4764
FLATTENING = 1451        # 1.13 snapshot 17w47a: namespaced block ids


def minecraft_directory() -> Path | None:
    appdata = os.environ.get("APPDATA")
    return Path(appdata) / ".minecraft" if appdata else None


def name_for(data_version: int) -> str:
    """"1.20.1", "1.21.4 or newer", "1.7.10 or older"..."""
    if not data_version:
        return "1.8.9 or older"
    if data_version in RELEASES:
        return RELEASES[data_version]
    for jar in installed():
        if jar.data_version == data_version:
            return jar.name
    older = [v for v in RELEASES if v < data_version]
    if not older:
        return f"DataVersion {data_version}"
    base = RELEASES[max(older)]
    return f"{base}+ (DataVersion {data_version})"


class InstalledJar:
    def __init__(self, path: Path, name: str, data_version: int):
        self.path, self.name, self.data_version = path, name, data_version

    def __repr__(self):
        return f"InstalledJar({self.name}, {self.data_version})"


def _read_jar(folder: Path) -> InstalledJar | None:
    jar = folder / f"{folder.name}.jar"
    if not jar.is_file():
        return None
    name, data_version = folder.name, 0
    try:
        with zipfile.ZipFile(jar) as archive:
            if "version.json" in archive.namelist():
                info = json.loads(archive.read("version.json"))
                name = str(info.get("name") or info.get("id") or name)
                world = info.get("world_version")
                data_version = int(world) if world else 0
    except (OSError, ValueError, zipfile.BadZipFile):
        return None
    if not data_version:
        # 1.13 and older jars have no version.json: the folder's own id.
        try:
            info = json.loads((folder / f"{folder.name}.json").read_text(encoding="utf-8"))
            base = str(info.get("inheritsFrom") or info.get("id") or folder.name)
        except (OSError, ValueError):
            base = folder.name
        by_name = {v: k for k, v in RELEASES.items()}
        data_version = by_name.get(base, 0)
        name = base
    return InstalledJar(jar, name, data_version)


def _stamp(path: Path) -> list | None:
    """[size, time changed] of a file; None when there is no such file."""
    try:
        info = path.stat()
    except OSError:
        return None
    return [info.st_size, info.st_mtime_ns] if stat.S_ISREG(info.st_mode) else None


def _jar_notes_file() -> Path:
    from daiku.recent import settings_directory
    return settings_directory() / "installed_jars.json"


def _jar_notes_key() -> str:
    """What the notes were made with: another build of the editor reads the
    jars again (it may know more releases)."""
    from daiku import __version__
    return f"{__version__}/{len(RELEASES)}/{TESTED_UP_TO}"


def _load_jar_notes() -> dict:
    """What the last run found in each jar: {jar path: {"stamp", "name",
    "data_version"}}. Opening every jar costs about 0.06 s each (a jar's
    index has ten thousand entries), so a jar is read again only when its
    size or time has changed."""
    try:
        data = json.loads(_jar_notes_file().read_text(encoding="utf-8"))
        if data.get("key") != _jar_notes_key() or not isinstance(data.get("jars"), dict):
            return {}
        return data["jars"]
    except (OSError, ValueError, AttributeError):
        return {}


def _save_jar_notes(notes: dict) -> None:
    target = _jar_notes_file()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        draft = target.with_name(target.name + ".tmp")
        draft.write_text(json.dumps({"key": _jar_notes_key(), "jars": notes}, indent=1), encoding="utf-8")
        os.replace(draft, target)
    except OSError:
        pass  # the next run reads the jars again


def _noted_jar(jar_path: Path, stamp: list, note) -> InstalledJar | None:
    """The jar as the notes have it, when they are about this very file."""
    if not isinstance(note, dict) or note.get("stamp") != stamp:
        return None
    name, data_version = note.get("name"), note.get("data_version")
    if not isinstance(name, str) or not isinstance(data_version, int) or isinstance(data_version, bool):
        return None
    return InstalledJar(jar_path, name, data_version)


@lru_cache(maxsize=1)
def _installed_cached(root: str) -> tuple[InstalledJar, ...]:
    folder = Path(root) / "versions"
    found = []
    old_notes = _load_jar_notes()
    notes = {}
    try:
        for child in sorted(folder.iterdir()):
            jar_path = child / f"{child.name}.jar"
            # The version's .json too: it names the release of a 1.13 or older jar.
            stamp = [_stamp(jar_path), _stamp(child / f"{child.name}.json")]
            if stamp[0] is None:
                continue
            jar = _noted_jar(jar_path, stamp, old_notes.get(str(jar_path)))
            if jar is None:
                jar = _read_jar(child)
            if jar is not None:
                found.append(jar)
                notes[str(jar_path)] = {"stamp": stamp, "name": jar.name, "data_version": jar.data_version}
    except OSError:
        pass
    if notes != old_notes:
        _save_jar_notes(notes)
    # The launcher's own folder (versions/1.20/1.20.jar) before modded copies.
    found.sort(key=lambda j: j.path.parent.name != j.name)
    return tuple(found)


def installed() -> tuple[InstalledJar, ...]:
    """Vanilla client jars in .minecraft/versions (modded profiles such as
    1.12.2-forge have no jar of their own and are skipped)."""
    root = minecraft_directory()
    return _installed_cached(str(root)) if root else ()


def refresh() -> None:
    _installed_cached.cache_clear()


def jar_for(data_version: int) -> InstalledJar | None:
    """The installed jar of exactly this version, else None."""
    for jar in installed():
        if jar.data_version == data_version:
            return jar
    return None


def same_release_jar(data_version: int) -> InstalledJar | None:
    """An installed jar whose blocks are the world's: the exact version, or
    another patch release with the same blocks (1.20 / 1.20.1)."""
    exact = jar_for(data_version)
    if exact is not None:
        return exact
    name = RELEASES.get(data_version, "")
    family = ".".join(name.split(".")[:2])
    # Patch releases that added no blocks.
    same_blocks = {"1.18", "1.19", "1.20", "1.21.1", "1.21.3", "1.21.7", "1.21.8", "1.21.10"}
    if not name:
        return None
    for jar in installed():
        other = jar.name
        if other.startswith(family) and (name in same_blocks or other in same_blocks):
            if abs(jar.data_version - data_version) < 40:
                return jar
    return None


def newest_supported_jar() -> InstalledJar | None:
    """The jar used to draw blocks: 1.21.11 if installed, else the newest
    release jar the editor knows (textures of newer blocks still show)."""
    # DAIKU_MINECRAFT_JAR; MCEDIT_MINECRAFT_JAR is its name from before Daiku Editor.
    configured = os.environ.get("DAIKU_MINECRAFT_JAR") or os.environ.get("MCEDIT_MINECRAFT_JAR")
    if configured and Path(configured).is_file():
        return InstalledJar(Path(configured), Path(configured).stem, TESTED_UP_TO)
    jars = [j for j in installed() if j.data_version >= FIRST_SUPPORTED]
    if not jars:
        return None
    tested = [j for j in jars if j.data_version <= TESTED_UP_TO]
    return max(tested or jars, key=lambda j: j.data_version)


def block_ids(jar: InstalledJar) -> frozenset[str] | None:
    """Every block of that version, from its blockstate files (1.13+)."""
    return _block_ids(str(jar.path))


@lru_cache(maxsize=4)
def _block_ids(path: str) -> frozenset[str] | None:
    stamp = _stamp(Path(path))
    noted = _noted_block_ids(path, stamp)
    if noted is not None:
        return noted
    try:
        with zipfile.ZipFile(path) as archive:
            names = [n for n in archive.namelist()
                     if n.startswith("assets/minecraft/blockstates/") and n.endswith(".json")]
    except (OSError, zipfile.BadZipFile):
        return None
    ids = frozenset("minecraft:" + n.rsplit("/", 1)[1][:-5] for n in names) or None
    if ids and stamp is not None:
        _note_block_ids(path, stamp, ids)
    return ids


# The blocks of the jars of the worlds opened lately, kept between runs:
# opening a jar reads its whole index (0.07 s), and a world being opened
# waited for that before its first chunk was asked for.
_BLOCK_NOTES = 6  # jars kept (the last ones noted)


def _block_notes_file() -> Path:
    from daiku.recent import settings_directory
    return settings_directory() / "block_ids.json"


def _load_block_notes() -> dict:
    """{jar path: {"stamp": [size, time changed], "ids": [names without minecraft:]}}"""
    try:
        data = json.loads(_block_notes_file().read_text(encoding="utf-8"))
        jars = data["jars"] if data.get("format") == 1 else {}
        return jars if isinstance(jars, dict) else {}
    except (OSError, ValueError, AttributeError, KeyError, TypeError):
        return {}


def _noted_block_ids(path: str, stamp) -> frozenset[str] | None:
    """The blocks the last run found in this very jar, else None."""
    if stamp is None:
        return None
    note = _load_block_notes().get(path)
    if not isinstance(note, dict) or note.get("stamp") != stamp:
        return None
    ids = note.get("ids")
    if not isinstance(ids, list) or not ids or not all(isinstance(name, str) for name in ids):
        return None
    return frozenset("minecraft:" + name for name in ids)


def _note_block_ids(path: str, stamp, ids) -> None:
    notes = _load_block_notes()
    notes.pop(path, None)
    notes[path] = {"stamp": stamp, "ids": sorted(name.partition(":")[2] for name in ids)}
    for old in list(notes)[:-_BLOCK_NOTES]:
        del notes[old]
    target = _block_notes_file()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        draft = target.with_name(target.name + ".tmp")
        draft.write_text(json.dumps({"format": 1, "jars": notes}, separators=(",", ":")), encoding="utf-8")
        os.replace(draft, target)
    except OSError:
        pass  # the next run reads the jar again


def support(data_version: int) -> str:
    """"ok", "newer" (opens, with a warning), "too_new" (26.1 and newer: not
    opened) or "legacy" (1.17 and older: read and written in their own
    format by world.legacy_chunks)."""
    if data_version >= FIRST_UNSUPPORTED:
        return "too_new"
    if data_version >= FIRST_SUPPORTED:
        return "ok" if data_version <= TESTED_UP_TO else "newer"
    return "legacy"


def jar_for_release(release) -> InstalledJar | None:
    """The installed jar of a release such as (1, 7), newest patch first."""
    prefix = f"{release[0]}.{release[1]}"
    found = [j for j in installed() if j.name == prefix or j.name.startswith(prefix + ".")]
    return max(found, key=lambda j: [int(p) if p.isdigit() else 0 for p in j.name.split(".")],
               default=None)
