# Daiku Editor for developers

**English** | [日本語](DEVELOPMENT.ja.md)

For users, see [README.md](README.md); for the full feature list, [FEATURES.md](FEATURES.md).

AI is used in the development of Daiku Editor. The author decides the specifications and checks the results in the actual game.

## Running from source

Install Python 3.13, put the libraries into `.venv` the first time, then run `run.bat`.

```powershell
py -3.13 -m venv .venv
.venv\Scripts\python.exe -m pip install pygame PyOpenGL PyOpenGL-accelerate nbtlib numpy
run.bat
```

The code is in `src/daiku` (the Python package `daiku`; it was called `mcedit` until 0.1.0). The entry point is `daiku.pygame_app:main`.

## Building the package

Install PyInstaller into `.venv` as well, then run the build script.

```powershell
.venv\Scripts\python.exe -m pip install pyinstaller
```

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build.ps1
```

This makes `dist\DaikuEditor\` (the exe, its DLLs, the license texts and the user documents) and `dist\DaikuEditor-<version>-alpha-win64.zip`. It is a folder, not a single exe, so that pygame and SDL stay replaceable DLLs (LGPL).

- `packaging\daiku_editor.spec`: the PyInstaller settings
- `packaging\launcher.py`: the exe's entry point (writes `daiku-editor-error.log` on an error and `daiku-editor-crash.log` on a hard crash)
- `packaging\version_info.txt`: the exe's version information
- `packaging\*.txt` / `packaging\*.html`: the user documents bundled with the package (English and Japanese)

To check a build, point it at a **copy** of a world (it opens it, draws, saves an image and quits):

```powershell
$env:DAIKU_SMOKE_WORLD="C:\path\to\copy_of_world"; $env:DAIKU_SMOKE_IMAGE="$env:TEMP\smoke.png"; Start-Process dist\DaikuEditor\DaikuEditor.exe -Wait; Get-Content "$env:TEMP\smoke.txt"
```

## Environment variables

| Name | Meaning |
| --- | --- |
| `DAIKU_MINECRAFT_JAR` | The Minecraft client JAR used for textures and the block list (default `%APPDATA%\.minecraft\versions\1.21.11\1.21.11.jar`, else the newest installed 1.18+ version) |
| `DAIKU_SETTINGS_DIR` | The settings folder (default `%APPDATA%\DaikuEditor`). Tests must always point it at a throwaway folder |
| `DAIKU_SMOKE_WORLD` / `DAIKU_SMOKE_IMAGE` | The package check above |

The earlier `MCEDIT_*` names (`MCEDIT_MINECRAFT_JAR` and so on) still work the same way. When the old folder `%APPDATA%\MCEditNext` exists and the new one does not, the first start copies it over whole (`daiku/recent.py`).

## Notes on the internals

- Supported versions: 1.6–1.21.11 (`daiku/versions.py`). The block list comes from the JAR of the world's own version (the blockstates in `.minecraft/versions/<version>/<version>.jar`); without it, the 1.21.11 list is used and the user is asked to start that version once in the launcher
- Worlds from 1.17 and earlier (Anvil `.mca`) are read by `daiku/world/legacy_chunks.py` into a view shaped like 1.18 and written back in their own format on save (untouched blocks and sections stay as they were)
  - 1.13–1.17: Level.Sections with Palette / BlockStates (packed across longs before 1.16), numeric biomes (3D from 1.15), TileEntities, and Entities inside the chunk before 1.17. Block names are brought up to date (grass → short_grass, sign → oak_sign, wall connections, cauldrons...) and changed back on save. From 1.14 on, isLightOn = 0 makes the game compute light
  - 1.2–1.12: numeric IDs in Blocks / Add / Data. Each section's palette remembers the original id:data, so untouched blocks keep their values. Edited blocks go through the game's 1.13 flattening table (read from the 1.21.11 JAR) in reverse. Forge mod blocks are shown and kept by their names registered in level.dat
  - Up to 1.13 light is stored in the chunk, so sky and block light are computed on save for edited chunks and their neighbours (`daiku/world/lighting.py`). HeightMap is recomputed too; for 1.12 and earlier LightPopulated = 0 makes the game check as well
  - Mob filters write the IDs of the world's version ("Cow" before 1.11...); pasted mobs get UUIDMost / UUIDLeast before 1.16
  - For 1.12 and earlier, bed colours, banner colours, head types, flower pot plants and note block pitch are read from block entities (data values for 1.6 flower pots), and those block entities are written when the block is edited
- Block entities are converted to the 1.21.11 format when copied and to the target world's format when pasted (`daiku/formats/block_entity_versions.py`). `.schem` / `.litematic` / `.nbt` are written in the file's version and read into today's format. A copied tag's original form is kept in the internal tag `mcedit_next:original` (the name stays for compatibility)
- Entities are converted the same way: IDs (1.11's "EntityHorse" + Type, Skeleton's SkeletonType...), equipment and drop chances (equipment ↔ HandItems / ArmorItems ↔ 1.8's Equipment), saddles, effects, names, item frame and painting facing and position, villager professions, owner UUIDs and riders
- Language: the UI's English text is translated at draw time from `daiku/data/lang/<code>.json` (overridable and extendable in `%APPDATA%\DaikuEditor\lang`; `daiku/i18n.py`). Block, mob, biome and effect names come from the game's language files (en_us from the JAR, others from `.minecraft/assets`; `daiku/game_names.py`). Symbols the Japanese font lacks (▸ ◀ ...) are drawn with Segoe UI Symbol
- `session.lock` keeps a world from being edited in two places at once

## Documents

English is the reference (`*.md`); the Japanese versions are `*.ja.md`. Update both when something changes.

- `README.md` / `README.ja.md`: the front page for users (what it does, installing, getting started, where files go). Bundled with the package
- `FEATURES.md` / `FEATURES.ja.md`: the detailed feature list. New features go here. Bundled with the package
- `DEVELOPMENT.md` / `DEVELOPMENT.ja.md`: this file. Not bundled
- The user documents bundled from `packaging\`: English `Read Me First.txt` / `How to Report Bugs.txt` / `Guide.html`, Japanese `はじめにお読みください.txt` / `不具合の報告方法.txt` / `操作ガイド.html`
