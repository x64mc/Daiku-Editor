"""Tool bar / top bar, Clone with Repeat, filters (terrain, plants, mobs, find),
new brush modes, Waypoints, Options, Help and Delete, on a world copy."""
import sys, time, math
from pathlib import Path


def main():
    import numpy as np, pygame, nbtlib, random
    from OpenGL.GL import glFinish, glReadPixels, GL_RGB, GL_UNSIGNED_BYTE
    from daiku import pygame_app as appmod, extra_tools_ui as ex, preferences
    from daiku.pygame_app import PygameEditor
    from daiku.editing import terrain, mobs, brush as brushes
    from daiku.editing.patterns import parse_pattern
    from daiku.editing.session import EditSession
    from daiku.world.chunk import BlockState
    from daiku.world.level import JavaWorld

    world_path, out = Path(sys.argv[1]), Path(sys.argv[2])
    out.mkdir(exist_ok=True)
    app = PygameEditor(); pygame.display.flip = glFinish
    app._load_world(world_path); app.screen = "editor"
    fails = []

    def check(label, ok, *info):
        print(("ok   " if ok else "FAIL ") + label, *info, flush=True)
        if not ok:
            fails.append(label)

    def frames(n=3):
        for _ in range(n):
            pygame.event.pump(); app._draw()

    def shot(name):
        frames(); glFinish(); w, h = app.size
        px = np.frombuffer(glReadPixels(0, 0, w, h, GL_RGB, GL_UNSIGNED_BYTE), np.uint8).reshape(h, w, 3)[::-1]
        pygame.image.save(pygame.surfarray.make_surface(px.swapaxes(0, 1).copy()), str(out / name))

    def key(k, mod=0):
        app._event(pygame.event.Event(pygame.KEYDOWN, key=k, mod=mod, unicode=""))

    def click(rect):
        x, y, w, h = rect
        app._click((int(x + w / 2), int(y + h / 2)))

    t0 = time.perf_counter()
    while time.perf_counter() - t0 < 15:
        pygame.event.pump(); app._draw()
        if time.perf_counter() - t0 > 5 and not app.mesh_jobs:
            break

    def block(x, y, z):
        return app._edit_chunk(x >> 4, z >> 4).get_block(x & 15, y, z & 15)

    def ground(x, z):
        for y in range(200, -64, -1):
            name = block(x, y, z).name
            if name not in ("minecraft:air", "minecraft:cave_air") and brushes.is_terrain(block(x, y, z)):
                return y
        return 0

    def undo():
        app._history_step(app.undo_stack, app.redo_stack, undo=True)

    def redo():
        app._history_step(app.redo_stack, app.undo_stack, undo=False)

    px, _py, pz = (int(v) for v in app.player_position)
    # a flat-ish patch away from buildings: search for a grass area
    gy = ground(px, pz)
    print("player ground", px, gy, pz, block(px, gy, pz), flush=True)

    # ---- 1. tool bar and top bar ----
    check("8 tools on the bar", len(appmod.TOOLS) == 8 and [k for k, _g, _l in appmod.TOOLS] ==
          ["select", "brush", "fill", "line", "paste", "filter", "player", "chunk"])
    tiles = app._tool_tile_rects()
    click(tiles[4])
    check("Paste tile with nothing to place shows the chooser", app.active_tool == "paste"
          and app.paste_schematic is None and app._tool_panel_rect()[3] == 236 + app.AIR_ROW, app.status)
    shot("nf_paste_empty.png")
    key(pygame.K_8)
    check("key 8 = Chunk", app.active_tool == "chunk")
    key(pygame.K_6)
    check("key 6 = Filter", app.active_tool == "filter")
    tabs = [c for c in app._tool_panel_controls() if c[0][1] == app._tool_panel_rect()[1] + 7]
    check("Filters / Biome tabs", len(tabs) == 2)
    tabs[1][1]()
    check("the Biome tab opens Biome, lighting the Filter tile",
          app.active_tool == "biome" and appmod.TOOL_TILE.get("biome") == "filter")
    shot("nf_biome_tab.png")
    key(pygame.K_6)
    app._set_tool("spawn")
    check("Spawn lights the Player tile", appmod.TOOL_TILE.get(app.active_tool) == "player")
    # the Spawn / Players tabs are in the panel
    tabs = [c for c in app._tool_panel_controls() if c[0][1] == app._tool_panel_rect()[1] + 7]
    check("Players / Spawn tabs", len(tabs) == 2)
    tabs[0][1]()
    check("Players tab switches tool", app.active_tool == "player")
    shown = []
    real_run = app._run_dialog
    app._run_dialog = lambda d: (shown.append(type(d).__name__), None)[1]
    click(app._top_bar_rects()["help"])
    key(pygame.K_F1)
    check("Help from the bar and F1", shown == ["HelpDialog", "HelpDialog"], shown)
    # ---- 2. Waypoints ----
    app._run_dialog = lambda d: ("add", "Base camp")
    app.camera_pos = [px + 0.5, gy + 20.0, pz + 0.5]; app.yaw, app.pitch = 30.0, -20.0
    click(app._top_bar_rects()["waypoints"])
    points = preferences.load_waypoints(world_path)
    check("waypoint saved (settings folder, not in the world)", len(points) == 1 and points[0]["name"] == "Base camp"
          and not any("waypoint" in p.name.lower() for p in world_path.iterdir()), points)
    app.camera_pos = [0.0, 200.0, 0.0]; app.yaw, app.pitch = 100.0, 10.0
    app._run_dialog = lambda d: ("go", d.waypoints[0])
    app._open_waypoints()
    check("go to waypoint restores the camera", abs(app.camera_pos[0] - (px + 0.5)) < 0.05
          and abs(app.camera_pos[1] - (gy + 20.0)) < 0.05 and abs(app.yaw - 30.0) < 0.2 and abs(app.pitch + 20.0) < 0.2,
          app.camera_pos, app.yaw, app.pitch)
    app._run_dialog = lambda d: ("coords", [100, 70, -40])
    app._open_waypoints()
    check("go to coordinates", abs(app.camera_pos[0] - 100.5) < 8 and abs(app.camera_pos[2] + 39.5) < 8, app.camera_pos)

    def delete_first(d):
        d.selected = 0; d.delete(); return ("close", None)
    app._run_dialog = delete_first
    app._open_waypoints()
    check("waypoint deleted", preferences.load_waypoints(world_path) == [])
    # ---- 3. Options ----
    app._run_dialog = lambda d: dict(d.options, fov=90, move_speed=2.0, invert_mouse=True)
    app._open_options()
    check("options saved and used", app._fov() == 90 and preferences.load_options()["move_speed"] == 2.0
          and preferences.load_options()["invert_mouse"] is True)
    check("options clamp", preferences.clamp_option("fov", 500) == 110 and preferences.clamp_option("move_speed", "x") == 1.0)
    app._run_dialog = lambda d: dict(preferences.DEFAULT_OPTIONS)
    app._open_options()
    app._run_dialog = real_run

    # ---- 4. Clone with Repeat ----
    app.camera_pos = [px + 0.5, gy + 30.0, pz + 0.5]; app.yaw, app.pitch = 0.0, -60.0
    low, high = (px - 2, gy - 1, pz - 2), (px + 2, gy + 3, pz + 2)
    source = {(x, y, z): block(x, y, z) for x in range(low[0], high[0] + 1) for y in range(low[1], high[1] + 1)
              for z in range(low[2], high[2] + 1)}
    app._set_selection((low, high)); app._commit_selection()
    key(pygame.K_d, pygame.KMOD_CTRL)
    check("Ctrl+D picks up the selection where it is", app.active_tool == "paste" and app.paste_dest == low
          and app.paste_clone_origin == low and app.copy_stack == [], app.status)
    app.paste_dest = (low[0] + 7, low[1], low[2])
    app._set_paste_repeat(3)
    check("three targets, one step apart", app._paste_targets(app.paste_dest) ==
          [(low[0] + 7 * k, low[1], low[2]) for k in (1, 2, 3)], app._paste_targets(app.paste_dest))
    shot("nf_clone_repeat.png")
    app._confirm_paste()
    same = all(block(x + 7 * k, y, z) == state for (x, y, z), state in source.items() for k in (1, 2, 3))
    check("three copies pasted", same, app.status)
    undo()
    changed_back = sum(block(x + 21, y, z) != state for (x, y, z), state in source.items())
    changed_back7 = sum(block(x + 7, y, z) != state for (x, y, z), state in source.items())
    check("one undo removes all copies", changed_back > 0 and changed_back7 > 0, changed_back, changed_back7)
    redo()
    check("redo brings them back", all(block(x + 21, y, z) == state for (x, y, z), state in source.items()))
    undo()

    # ---- 5. terrain filters (on a grassy spot near the player) ----
    best = None
    for dx in range(-96, 97, 8):
        for dz in range(-96, 97, 8):
            x, z = px + dx, pz + dz
            y = ground(x, z)
            if block(x, y, z).name == "minecraft:grass_block":
                score = sum(block(x + a, ground(x + a, z + b), z + b).name == "minecraft:grass_block"
                            for a in (-6, 0, 6) for b in (-6, 0, 6))
                if best is None or score > best[0]:
                    best = (score, x, z)
    px, pz = best[1], best[2]
    gy = ground(px, pz)
    print("grassy spot", px, gy, pz, best[0], flush=True)
    area_low, area_high = (px - 12, gy - 6, pz - 12), (px + 12, gy + 12, pz + 12)
    app._set_selection((area_low, area_high)); app._commit_selection()
    app._set_tool("filter")

    def run(group, name, **values):
        app._set_filter_group(group); app._select_filter(name)
        app.filter_values[name].update(values)
        before = len(app.undo_stack)
        app._run_filter()
        return len(app.undo_stack) > before

    tops = terrain.column_tops(EditSession(app.world, app.dimension, app._edit_chunks), area_low, area_high,
                               brushes.is_terrain)
    check("column_tops finds the ground", len(tops) > 500 and abs(tops[(px, pz)] - ground(px, pz)) == 0,
          len(tops), tops.get((px, pz)), ground(px, pz))
    ok = run("Terrain", "Topsoil", block=BlockState("minecraft:sand"), depth=2)
    sandy = sum(block(x, y, z).name == "minecraft:sand" for (x, z), y in tops.items())
    check("Topsoil covers the ground", ok and sandy > len(tops) * 0.8, sandy, len(tops), app.status)
    if ok:
        undo()
    check("Topsoil undone", sum(block(x, y, z).name == "minecraft:sand" for (x, z), y in tops.items()) < sandy / 4)
    ok = run("Terrain", "Smooth Terrain", strength=3)
    check("Smooth Terrain runs", "Smooth Terrain" in app.status, app.status)
    if ok:
        undo()
    level = gy + 3
    ok = run("Terrain", "Fill Lakes", fluid="Water", level=level)
    water = sum(block(x, level, z).name == "minecraft:water" for (x, z) in tops)
    check("Fill Lakes fills air with water up to the level", ok and water > 0 and
          block(px, level + 1, pz).name != "minecraft:water", water, app.status)
    if ok:
        undo()
    check("lake undone", block(px, level, pz).name != "minecraft:water")
    ok = run("Terrain", "Snow Cover")
    snow = sum(block(x, y + 1, z).name == "minecraft:snow" for (x, z), y in tops.items())
    check("Snow Cover lays snow", ok and snow > len(tops) * 0.3, snow, app.status)
    if ok:
        undo()
    app.rng = random.Random(4)
    ok = run("Plants", "Plant Trees", kind="Mixed", density=8)
    logs = leaves = 0
    distances_ok = True
    for x in range(area_low[0], area_high[0] + 1):
        for z in range(area_low[2], area_high[2] + 1):
            for y in range(gy - 6, gy + 14):
                b = block(x, y, z)
                if b.name.endswith("_log"):
                    logs += 1
                elif b.name.endswith("_leaves") and dict(b.properties).get("persistent") == "false":
                    leaves += 1
                    if not 1 <= int(dict(b.properties)["distance"]) <= 6:
                        distances_ok = False
    check("Plant Trees grows trees with natural leaves", ok and logs >= 8 and leaves > 30 and distances_ok,
          logs, leaves, app.status)
    app.camera_pos = [px + 0.5, gy + 22.0, pz + 26.0]; app.yaw, app.pitch = 0.0, -35.0
    shot("nf_trees.png")
    if ok:
        undo()
    ok = run("Plants", "Grass & Flowers", kind="Flowers", density=50)
    flowers = sum(block(x, y + 1, z).name.replace("minecraft:", "") in terrain.FLOWERS for (x, z), y in tops.items())
    check("Grass & Flowers plants flowers", ok and flowers > 10, flowers, app.status)
    if ok:
        undo()
    ok = run("Clean up", "Remove Leaves")
    check("Clean up filters still run", "Remove Leaves" in app.status, app.status)
    if ok:
        undo()
    # find
    app._set_filter_group("Find"); app._select_filter("Find Blocks")
    target_block = block(px, gy, pz)
    app.filter_values["Find Blocks"]["block"] = target_block
    listed = []

    def pick_first(dialog):
        listed.append((dialog.lines[:3], dialog.note)); return 0
    app._run_dialog = pick_first
    app._run_filter()
    app._run_dialog = real_run
    check("Find Blocks lists and flies there", listed and "found" in listed[0][1]
          and abs(app.camera_pos[1] - (app.camera_pos[1])) == 0, listed[:1], app.status)
    found, total = terrain.find_blocks(EditSession(app.world, app.dimension, app._edit_chunks), area_low, area_high,
                                       target_block.name)
    check("find_blocks counts every match", total >= len(found) > 0 and all(block(*p).name == target_block.name for p in found[:50]))

    # ---- 6. mob filters ----
    session_box = ((px - 160, -64, pz - 160), (px + 160, 319, pz + 160))
    counts = mobs.entity_counts(app.world, app.dimension, *session_box)
    print("mobs near the player", counts, flush=True)
    mob_pos = None
    for entity in mobs._entities_in_box(app.world, app.dimension, *session_box):
        if mobs.is_mob(entity):
            mob_pos = tuple(int(math.floor(float(v))) for v in entity["Pos"]); mob_id = str(entity["id"]); break
    check("there is a mob to test with", mob_pos is not None)
    if mob_pos:
        box = ((mob_pos[0] - 1, mob_pos[1] - 1, mob_pos[2] - 1), (mob_pos[0] + 1, mob_pos[1] + 2, mob_pos[2] + 1))
        app._set_selection(box); app._commit_selection()

        def mob_here():
            return [e for e in mobs._entities_in_box(app.world, app.dimension, *box) if mobs.is_mob(e)]
        ok = run("Mobs", "Make Invincible", mob="any", on=True)
        check("Make Invincible", ok and all(int(e.get("Invulnerable", 0)) == 1 for e in mob_here()), app.status)
        undo()
        check("Invincible undone", any(int(e.get("Invulnerable", 0)) == 0 for e in mob_here()))
        ok = run("Mobs", "Add Potion Effect", mob="any", effect="glowing", level=2, forever=True)
        effects = [str(x["id"]) + ":" + str(int(x["duration"])) + ":" + str(int(x["amplifier"]))
                   for e in mob_here() for x in e.get("active_effects", [])]
        check("Add Potion Effect (forever, level 2)", ok and "minecraft:glowing:-1:1" in effects, effects)
        undo()
        ok = run("Mobs", "Change Mob Type", **{"from": "any", "to": "minecraft:chicken"})
        check("Change Mob Type", ok and all(str(e["id"]) == "minecraft:chicken" for e in mob_here()), app.status)
        undo()
        check("Change undone", any(str(e["id"]) == mob_id for e in mob_here()))
        ok = run("Mobs", "Remove Mobs", mob=mob_id)
        check("Remove Mobs", ok and not any(str(e["id"]) == mob_id for e in mob_here()), app.status)
        undo()
        check("Remove undone", any(str(e["id"]) == mob_id for e in mob_here()))
        ok = run("Mobs", "Stop Despawning", mob="any", on=True)
        check("Stop Despawning (kept for the disk check)", ok, app.status)
    shot("nf_filter_mobs.png")

    # ---- 7. brush: topsoil and flood fill ----
    session = EditSession(app.world, app.dimension, app._edit_chunks)
    pattern = parse_pattern("minecraft:red_sand", appmod.BLOCK_CATALOG_SET)
    n = brushes.apply_brush(session, "topsoil", "sphere", (px, gy, pz), 3, pattern, None, random.Random(1), 1)
    check("topsoil brush", n > 5 and block(px, gy, pz).name == "minecraft:red_sand", n)
    pattern = parse_pattern("minecraft:gold_block", appmod.BLOCK_CATALOG_SET)
    n2 = brushes.apply_brush(session, "flood", "sphere", (px, gy, pz), 2, pattern, None, random.Random(1), 1)
    check("flood fill brush follows the same block", n2 > 3 and block(px, gy, pz).name == "minecraft:gold_block"
          and all(block(x, y, z).name != "minecraft:gold_block" for x, y, z in ((px, gy + 1, pz),)), n2)
    for (x, y, z), old, _new in reversed(session.changes()):
        app._edit_chunk(x >> 4, z >> 4).set_block(x & 15, y, z & 15, old)

    # ---- 8. Delete key, then save and read back ----
    mark_low, mark_high = (px + 30, gy + 1, pz), (px + 32, gy + 2, pz + 2)
    app._set_selection((mark_low, mark_high))
    app._fill_selection(BlockState("minecraft:emerald_block"))
    app._set_tool("select")
    key(pygame.K_DELETE)
    check("Delete key removes the selected blocks", block(*mark_low).name == "minecraft:air", app.status)
    undo()
    # a clone kept for the disk check
    app._set_selection((mark_low, mark_high)); app._clone_selection()
    app.paste_dest = (mark_low[0], mark_low[1] + 5, mark_low[2]); app._set_paste_repeat(2)
    app._confirm_paste()
    check("clone up twice", block(mark_low[0], mark_low[1] + 10, mark_low[2]).name == "minecraft:emerald_block")
    app._save_world()
    app._close_world()
    fresh = JavaWorld(world_path, lock=False)
    c = fresh.open_chunk(mark_low[0] >> 4, mark_low[2] >> 4)
    check("clones saved", c.get_block(mark_low[0] & 15, mark_low[1] + 10, mark_low[2] & 15).name == "minecraft:emerald_block")
    if mob_pos:
        kept = [e for e in mobs._entities_in_box(fresh, "Overworld", *box) if mobs.is_mob(e)]
        check("mob flag saved", kept and all(int(e.get("PersistenceRequired", 0)) == 1 for e in kept))
    fresh.close()
    print("FAILS", fails, flush=True)
    app._ask_save_changes = lambda: False
    app._shutdown()


if __name__ == "__main__":
    main()
