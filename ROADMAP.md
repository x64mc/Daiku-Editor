# Roadmap

Daiku Editor is a Windows world editor for Minecraft Java Edition, in the spirit of MCEdit. This page says where it stands and what comes next. For what it can do today, see [FEATURES.md](FEATURES.md).

## Now: 0.1.0 alpha

- Worlds from 1.6 to 1.21.11, each saved in its own format (26.1 and newer, and 1.1 and older, cannot be opened)
- 3D and map views, selections, fill and replace, brushes, lines and curves, copy and paste with any rotation, import and export (`.schem`, `.litematic`, `.nbt`, `.schematic`), shapes, text, pixel art, terrain, and NBT / chest / sign / player / world-setting editing
- Undo / Redo, three generations of backups on save, recovery after a crash
- Blocks are written as the game writes them: the whole state, stair corners and fence connections worked out, the other half of doors, beds and tall plants added, and the block entity a head, chest or sign needs

## Next

- Check a pre-1.13 world for chests and signs placed without block entity data (they may not show in the game)
- Note block instruments: worked out from the block's name today, which may be wrong under a few blocks
- Run the release package on a clean Windows PC (no Python, first start, no Minecraft JAR found)
- Feedback from the alpha

## After the alpha: in this order

1. **Worlds from 26.1 and 26.2.** 26.1 moved the folders of a world (regions to `dimensions/minecraft/<dimension>/region`, players to `players/data`) and took game rules, weather and difficulty out of `level.dat`. In a trial on a 26.1.2 world its chunks read as 1.21.11's do once the new folder is given. To do: the new folders, the player and world-setting editors on the new files, and beds, whose block entity 26.2 is reported to drop. Until then such a world is refused with a message
2. **Curves without a script.** More kinds of curve in the Line tool, each set by clicking points and dragging handles: a parabola (both ends and the top), an arc through three points, an ellipse or a hyperbola (a centre and two handles) and a cubic curve (both ends and two handles). Also: turn a drawn curve about an axis (domes, cooling towers, vases) and push it sideways (arched roofs). Today such shapes need a typed expression
3. **Smaller tools.**
   - **Cut the view at a height**: draw nothing above a chosen Y, to work on each floor of a building or each deck of a ship without taking the roof off
   - **Rotational symmetry**: Symmetry mirrors across X and Z today; also repeat what is placed around the centre, 2 to 8 times. 4 times is exact; other counts are rounded to the block grid
   - **Change the state of a placed block**: facing, open / closed, half and the like can be set only when placing today; Edit Block… (E) on any block would show the picker's state rows
   - **More mask conditions**: masks take block names only today; add "only the surface (air above)", "only above / below a height" and "only N%"
4. **Blocks from mods, drawn with their own models.** They are kept as they are today, and drawn in magenta and black. Mods for 1.13 and newer carry block models and textures in the game's own format, so a mods folder can be read as the game's jar is. Not covered: blocks a mod draws by code (moving parts, the rails of a ride), models in other formats (OBJ), and mods for 1.12 and older, which have such files only in part (1.7.10 mods have none)
5. **Worlds from 26.3 and 26.4.** These change the chunks too: 26.3 is reported to rename the block state keys, and 26.4 to change the chunk format again. Neither has been checked on a real world yet, and each needs a world saved by that version to test on. Every later release needs the same check
6. **Bedrock Edition worlds**, last, and only when the rest is done: another save format (LevelDB), no model files to draw the blocks from, and rules of its own for how blocks are written. Close to a second editor

## Ideas for later, in no order

- Replace only the kind of a block and keep its state (oak stairs to spruce stairs, facing kept)
- Paint a gradient between blocks; mix blocks by noise
- A slope between two points; a torus and polyhedra among the shapes; stairs and slabs laid along a path
- A reference picture laid over the view
- Selections that are not boxes (a lasso, connected blocks of one kind), and several selections at once
- Sculpting brushes (rock, add, melt) and a surface through rows of points
- Water flow and falling blocks, as an approximation of the game's rules

Not possible from outside the game: tools used while playing (long reach, fast placing), editing together on a server, and anything that needs the game running.

## After the alpha: making it lighter

Start-up, memory and frame cost are measured with `tests\perf\run_perf.ps1` (see [tests/README.md](tests/README.md)); the numbers below are from one PC.

- **Windows' own file dialogs instead of Tk**: the 14 places that ask for a file or a folder, or show a message, use Tk today. Calling Windows' dialogs directly would take Tcl/Tk out of the package (7.5 MB) and about 15 MB off the memory in use. Every one of those dialogs has to be checked again afterwards
- **Chunk meshes in vertex buffers**: each chunk is compiled into display lists today, and a view of 10 million corners takes about 830 MB that way. In vertex buffers, with 20 bytes for a corner instead of 32, the same view took about 470 MB in a trial (44% less). One buffer per chunk drew 6 to 7 times slower, so chunks have to share large buffers and be drawn with one call. This replaces the core of the drawing and has to be checked on Intel and AMD graphics too

## Not planned for now

- Worlds from 1.1 and older (`.mcr`)
- Drawing sign text, banner patterns, player head skins and decorated pot patterns (the data is kept and saved)

## Rules that do not change

- Never edit the only copy of a world file in place: write a staged file next to it, keep the previous version, then replace it.
- Save only the chunks and files that changed, and keep three backups (`_old1` newest to `_old3`) of each file a save rewrites.
- Keep block states and NBT the editor does not know about, unchanged.
- Keep a way back after an interrupted save of several files.
- Test on copies of worlds only (see [tests/README.md](tests/README.md)).
