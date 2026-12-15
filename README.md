# Daiku Editor

**English** | [日本語](README.ja.md)

A world editor for Minecraft Java Edition on Windows, a new program modelled on MCEdit (MCEdit-Unified). Look around your world in 3D, then select areas to fill, replace, copy and paste, sculpt with brushes, draw lines and curves, and shape terrain.

> **Unofficial tool.** NOT AN OFFICIAL MINECRAFT PRODUCT. NOT APPROVED BY OR ASSOCIATED WITH MOJANG OR MICROSOFT.
> Daiku Editor is a new program, not a fork of MCEdit: the behaviour, look and source code of MCEdit-Unified 1.5.6.0 served as a reference. It is an independent project, not affiliated with the MCEdit / MCEdit-Unified developers. Thanks to the MCEdit developers for the editor that inspired it.
>
> **Always back up your worlds before editing.** This software is provided free of charge and as is, with no warranty of any kind, including that it works or fits a particular purpose. The author is not liable for any damage from using it or from being unable to use it (including broken or lost worlds and data), except in case of intent or gross negligence. The full terms are in LICENSE (MIT License).

## What it does

- **View**: your world in 3D (up to 128 chunks, with coarse terrain further out), or from above as a map (Tab). Blocks are drawn with the game's own textures and models; chests, signs and the common mobs are shown in 3D. Resource packs are supported
- **Select**: drag or click to select a box, ellipsoid, cylinder or polygon; drag a face to resize it; select whole chunks
- **Fill and replace**: pick blocks from a textured list and fill or replace (walls or outline only, too), or replace across the whole world
- **Brush**: sphere, cube and cylinder brushes that paint, erase, smooth, raise hills or plant trees. Adjust the X/Y/Z radius (up to 64) and rotation in the Advanced window while you watch the real shape, and mix up to five blocks by percentage. A selection can become a stamp
- **Lines**: place points to draw straight lines and curves, and sweep an ellipse or box along them to build hulls and fuselages
- **Copy and paste**: turn, flip and rotate to any angle, or line a copy up with two points. Chest contents and mobs come along
- **Import and export**: `.schem` (WorldEdit), `.litematic` (Litematica), `.nbt` (structures) and `.schematic` (MCEdit / old format), with a thumbnail library to pick from
- **Create**: shapes from a formula, 3D text, pixel art from an image, terrain from a heightmap
- **Edit**: chest and sign contents, player positions, the world spawn, biomes, world settings such as game rules and time, and raw NBT
- **Stay safe**: Undo / Redo, three generations of backups on save, recovery after a crash

See [FEATURES.md](FEATURES.md) for the full list.

## Requirements

- Windows 10 / 11 (64-bit) with an OpenGL graphics driver
- Minecraft Java Edition installed (having started 1.21.11 once in the launcher is enough)
  - **Minecraft 1.18 or newer is required.** With only 1.17 or older installed, block types cannot be read and everything shows grey, so the editor cannot be used properly. To edit a 1.17 or older world, also start 1.18 or newer (1.21.11 if you can) once in the launcher
  - Block textures and names are read from your installed game; Daiku Editor ships no Minecraft assets
  - If the game's JAR is somewhere else, set the environment variable `DAIKU_MINECRAFT_JAR` to its path before starting

## Installing

1. Right-click `DaikuEditor-<version>-alpha-win64.zip` and choose "Extract All…" (the exe does not run from inside the zip)
2. Open the extracted `DaikuEditor` folder and double-click `DaikuEditor.exe`. There is no installer; keep the `_internal` folder and the other files next to the exe
3. If Windows shows "Windows protected your PC", click "More info" → "Run anyway" (the app is new and not signed yet)

To remove it, delete the folder.

## Getting started

1. On the main menu, click "Open World…" (Ctrl+O) and choose a world folder (the one with `level.dat`, usually inside `%APPDATA%\.minecraft\saves`). **Always open a copy of your world**
2. Move with W/A/S/D, Space / Shift for up and down; hold the right mouse button to look around; Tab for the map view
3. Pick a tool from the toolbar at the bottom (keys 1–9) and use it with the left mouse button. Hover over a tool for a description
4. Ctrl+Z / Ctrl+Y undo and redo; Ctrl+S saves. Nothing is written to the world until you save
5. Close the world in Daiku Editor before you open it in Minecraft (a world open in the game cannot be edited)

F1 shows all keys; the bundled `Guide.html` explains the tools in detail.

## Supported versions

- Worlds from 1.6 to 1.21.11, edited in their own format
- Worlds from 26.1 and newer cannot be opened yet (26.1 changed how worlds are saved)
- 1.1 and older (`.mcr`) worlds cannot be opened

## Limitations

- Only the common mobs have models, shown in a still pose; other mobs are shown as a box of their size with their name
- Sign text, banner patterns, player head skins and decorated pot patterns are not drawn (the data is kept)
- Exporting to `.schematic` (the pre-1.13 format) turns blocks added in 1.13 or later into air and leaves out chest contents and similar data
- A world cannot be open in Minecraft and Daiku Editor at the same time

## Where files go

| What | Where |
| --- | --- |
| Settings, recent worlds, waypoints, thumbnails, crash recovery | `%APPDATA%\DaikuEditor` |
| Screenshots (F2) | `screenshots` in the `DaikuEditor` folder (`daiku-date-time.png`; can be changed in Options) |
| Schematics (default folder for import and export) | `Documents\MCEdit\Schematics` (so an existing MCEdit folder works as is; can be changed in Options) |
| Backups made when saving | next to each rewritten file in the world, as `_old1` to `_old3` |

## Language

Switch between English and 日本語 under Options → Language. "Auto" follows the Windows display language. Block and mob names come from the game's own language files.

## Reporting a problem

The bundled `How to Report Bugs.txt` lists the files to attach and how to take screenshots. If the editor stops with an error, `daiku-editor-error.log` is written next to the exe; if it closes suddenly, `daiku-editor-crash.log`.

## Support

Daiku Editor is free, and every feature will stay free. If you find it useful and would like to support its development, you can do so on Ko-fi: <https://ko-fi.com/x64mc>

Donations are entirely optional. They are not a payment for the software and promise no support or features. Bug reports and feedback help just as much.

## License

Daiku Editor is released under the MIT License ([LICENSE](LICENSE)). The bundled libraries (pygame / SDL, PyOpenGL, nbtlib, NumPy, Python) keep their own licenses; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

No Minecraft textures or other assets are included; they are read at run time from the Minecraft client you installed. Minecraft is a trademark of Mojang Synergies AB.

AI is used in the development of Daiku Editor. The author decides the specifications and checks the results in the actual game.

How to run from source and build the package: DEVELOPMENT.md in the source code.
