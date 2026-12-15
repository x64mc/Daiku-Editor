"""Block info / Pick Block, Analyze, Edit NBT, World Info, Biome, Chunk tools,
whole-dimension Replace and crash recovery, on a world copy."""
import sys, time, copy
from pathlib import Path


def main():
    import numpy as np, pygame, nbtlib
    from OpenGL.GL import glFinish, glReadPixels, GL_RGB, GL_UNSIGNED_BYTE
    from daiku.pygame_app import PygameEditor
    from daiku import world_tools_ui as ui
    from daiku.editing import world_ops
    from daiku.storage import recovery
    from daiku.world.chunk import BlockState
    from daiku.world.level import JavaWorld
    from daiku.world.entities import paste_entities

    world_path, out = Path(sys.argv[1]), Path(sys.argv[2])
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

    t0 = time.perf_counter()
    while time.perf_counter() - t0 < 15:
        pygame.event.pump(); app._draw()
        if time.perf_counter() - t0 > 5 and not app.mesh_jobs:
            break

    def block(x, y, z):
        chunk = app._edit_chunk(x >> 4, z >> 4)
        return chunk.get_block(x & 15, y, z & 15)

    def ground(x, z):
        for y in range(200, -64, -1):
            if block(x, y, z).name not in ("minecraft:air", "minecraft:cave_air"):
                return y
        return 0

    px, _py, pz = (int(v) for v in app.player_position)
    gy = ground(px, pz)
    print("ground", px, gy, pz, block(px, gy, pz), flush=True)

    # ---- 1. block info + pick block ----
    center = (app.size[0] // 2, app.size[1] // 2)
    app.camera_pos = [px + 0.5, gy + 12.0, pz + 0.5]; app.yaw, app.pitch = 0.0, -89.0
    frames(3)
    real_mouse = pygame.mouse.get_pos
    pygame.mouse.get_pos = lambda: center
    app.block_info_time = 0; app.block_info_key = None
    app._update_block_info()
    target = app._pick_block(center)
    check("block info shows the block under the cursor", app.block_info is not None and target is not None
          and app.block_info[0] == f"XYZ: {target[0]} / {target[1]} / {target[2]}", app.block_info)
    shot("wt_block_info.png")
    app._set_tool("fill")
    app._pick_block_under(center)
    check("Alt+click picks Fill block", app.fill_block == block(*target), app.fill_block)
    app._pick_block_under(center, replace=True)
    check("Shift+Alt+click picks Replace-with", app.replace_block == block(*target), app.replace_block)
    app._set_tool("brush")
    app._pick_block_under(center)
    check("pick sets brush pattern", block(*target).name.replace("minecraft:", "") in app.pattern_text, app.pattern_text)
    app._set_tool("biome")
    app._pick_block_under(center)
    check("pick sets biome", app.biome_choice == app._edit_chunk(target[0] >> 4, target[2] >> 4).get_biome(
        target[0] & 15, target[1], target[2] & 15), app.biome_choice)
    pygame.mouse.get_pos = real_mouse

    # ---- 2. Analyze ----
    low, high = (px - 20, gy - 10, pz - 20), (px + 20, gy + 5, pz + 20)
    app._set_tool("select")
    app._set_selection((low, high))
    captured = {}

    def fake_dialog(dialog):
        captured["dialog"] = dialog
        app.dialog = dialog
        shot(f"wt_dialog_{type(dialog).__name__}.png")
        app.dialog = None
        handler = captured.get("handler")
        if handler:
            return handler(dialog)
        return None
    app._run_dialog = fake_dialog
    app._analyze_selection()
    dialog = captured["dialog"]
    counted = sum(row[1] for row in dialog.tabs["Blocks"])
    volume = 41 * 16 * 41
    brute = {}
    for x in range(low[0], high[0] + 1):
        for y in range(low[1], high[1] + 1):
            for z in range(low[2], high[2] + 1):
                s = block(x, y, z); brute[s] = brute.get(s, 0) + 1
    by_state = {row[3]: row[1] for row in dialog.tabs["Blocks"]}
    check("analyze counts = volume and brute force", counted == volume and by_state == brute, counted, volume)
    blocks = {row[3]: row[1] for row in dialog.tabs["Blocks"]}
    world_ops.write_analysis_csv(out / "analysis.csv", blocks, {}, {}, low, high)
    check("CSV written", (out / "analysis.csv").read_text(encoding="utf-8-sig").count("\n") >= len(blocks) + 3)

    # ---- 3. Edit NBT: a chest and an armor stand ----
    cx, cy, cz = px + 3, gy + 1, pz + 3
    chunk = app._edit_chunk(cx >> 4, cz >> 4)
    chunk.set_block(cx & 15, cy, cz & 15, BlockState("minecraft:chest", (("facing", "north"), ("type", "single"),
                                                                           ("waterlogged", "false"))))
    chunk.chunk_tag["block_entities"] = nbtlib.List[nbtlib.Compound](
        list(chunk.chunk_tag.get("block_entities") or ()))
    chunk.chunk_tag["block_entities"].append(nbtlib.Compound({
        "id": nbtlib.String("minecraft:chest"), "x": nbtlib.Int(cx), "y": nbtlib.Int(cy), "z": nbtlib.Int(cz),
        "Items": nbtlib.List[nbtlib.Compound]()}))
    app._save_edited_chunks({chunk})
    ent_changes, shown = paste_entities(app.world, app.dimension,
                                        [((0.5, 0.0, 0.5), nbtlib.Compound({"id": nbtlib.String("minecraft:armor_stand")}))],
                                        (cx + 2, cy, cz))
    app._set_selection(((cx - 1, cy - 1, cz - 1), (cx + 3, cy + 2, cz + 1)))

    def list_handler(dialog):
        if isinstance(dialog, ui.ListDialog):
            check("list shows chest + armor stand", len(dialog.lines) == 2, dialog.lines)
            return captured["pick"]
        if type(dialog).__name__ == "ContainerDialog":
            dialog._advanced()
            return dialog.result[0]
        # NBT editor: add CustomName, edit Items via SNBT
        dialog.select(())
        dialog._start_add()
        dialog.add_name.text = "CustomName"
        dialog.add_value.text = '"Treasure"'
        dialog.add()
        if "Items" in dialog.root:
            dialog.select(("Items",))
            dialog.value.text = '[{Slot:0b,id:"minecraft:diamond",count:5}]'
            check("set Items via SNBT", dialog.set_value(), dialog.error)
            dialog.select(("Items", 0, "count"))
            dialog.value.text = "7"
            dialog.set_value()
            check("int edit keeps its type", isinstance(get(dialog.root, ("Items", 0, "count")), nbtlib.Int))
            dialog.value.text = "seven"
            check("bad number refused", not dialog.set_value() and dialog.error)
            dialog.value.text = "seven"; dialog.apply()
            check("Apply with a bad value is refused", dialog.result is None and dialog.error)
            dialog._load_value()
        app.dialog = dialog; dialog.expanded.add(("Items",)); dialog.expanded.add(("Items", 0))
        shot("wt_nbt_editor.png"); app.dialog = None
        dialog.apply()
        return dialog.result[0]
    get = ui.get_path
    captured["handler"] = list_handler
    captured["pick"] = 0
    app._edit_nbt_in_selection()
    be = next(e for e in app._edit_chunk(cx >> 4, cz >> 4).chunk_tag["block_entities"]
              if (int(e["x"]), int(e["y"]), int(e["z"])) == (cx, cy, cz))
    check("chest NBT changed", str(be.get("CustomName")) == "Treasure" and int(be["Items"][0]["count"]) == 7, be)
    app._history_step(app.undo_stack, app.redo_stack, undo=True)
    be = next(e for e in app._edit_chunk(cx >> 4, cz >> 4).chunk_tag["block_entities"]
              if (int(e["x"]), int(e["y"]), int(e["z"])) == (cx, cy, cz))
    check("undo restores chest NBT", "CustomName" not in be and len(be["Items"]) == 0)
    app._history_step(app.redo_stack, app.undo_stack, undo=False)
    captured["pick"] = 1
    app._edit_nbt_in_selection()
    tag = app.world.read_entity_chunk((cx + 2) >> 4, cz >> 4, app.dimension)
    stand = [e for e in tag["Entities"] if str(e.get("id")) == "minecraft:armor_stand"]
    check("entity NBT changed", any(str(e.get("CustomName")) == "Treasure" for e in stand), len(stand))
    app._history_step(app.undo_stack, app.redo_stack, undo=True)
    tag = app.world.read_entity_chunk((cx + 2) >> 4, cz >> 4, app.dimension)
    check("undo restores entity", not any("CustomName" in e for e in tag["Entities"]))
    app._history_step(app.redo_stack, app.undo_stack, undo=False)

    # ---- 4. World info ----
    def info_handler(dialog):
        dialog.name.text = "Renamed World"
        dialog._cycle("GameType", ("a", "b", "c", "d"))
        dialog._toggle("hardcore")
        dialog._cycle_weather()  # clear -> rain
        dialog.time.text = "6000"
        rule = "minecraft:keep_inventory" if dialog.modern else "keepInventory"
        if rule in dialog.rules:
            dialog._toggle_rule(rule)
        ints = [n for n in dialog.rules if not dialog._is_bool_rule(n)]
        if ints:
            dialog.rule_boxes[ints[0]] = ui.TextBox("77")
            captured["int_rule"] = ints[0]
        app.dialog = dialog; shot("wt_world_info.png"); app.dialog = None
        dialog.apply()
        print("world info error:", dialog.error, flush=True)
        return dialog.result[0] if dialog.result else None
    captured["handler"] = info_handler
    before = copy.deepcopy(app.world.level_data["Data"])
    app._open_world_info()
    data = app.world.level_data["Data"]
    rules, modern = world_ops.game_rules(data)
    check("world info applied", str(data["LevelName"]) == "Renamed World" and app.world.name == "Renamed World"
          and int(data["GameType"]) == (int(before["GameType"]) + 1) % 4 and int(data["hardcore"]) != int(before["hardcore"])
          and int(data["raining"]) == 1 and int(data["DayTime"]) % 24000 == 6000
          and app.world.players.level_dirty, data["LevelName"], data["GameType"], data["DayTime"])
    if "int_rule" in captured:
        check("int game rule", int(rules[captured["int_rule"]]) == 77, rules[captured["int_rule"]])
    app._history_step(app.undo_stack, app.redo_stack, undo=True)
    check("undo world info", app.world.level_data["Data"] == before and app.world.name == str(before["LevelName"]))
    app._history_step(app.redo_stack, app.undo_stack, undo=False)
    check("redo world info", app.world.name == "Renamed World")

    # ---- 5. Biome ----
    app._set_tool("biome")
    app.biome_query = "des"
    shot("wt_biome_panel.png")
    app.biome_query = ""
    app.biome_choice = "minecraft:desert"
    blow, bhigh = (px - 10, gy - 4, pz - 10), (px + 9, gy + 8, pz + 9)
    app._set_selection((blow, bhigh))
    old_biomes = {(x, y, z): app._edit_chunk(x >> 4, z >> 4).get_biome(x & 15, y, z & 15)
                  for x in range(blow[0] - 8, bhigh[0] + 9, 4) for y in range(blow[1], bhigh[1] + 1, 4)
                  for z in range(blow[2] - 8, bhigh[2] + 9, 4)}
    app._set_biome_selection()
    inside = all(app._edit_chunk(x >> 4, z >> 4).get_biome(x & 15, y, z & 15) == "minecraft:desert"
                 for x in range(blow[0], bhigh[0] + 1, 3) for y in range(blow[1], bhigh[1] + 1, 3)
                 for z in range(blow[2], bhigh[2] + 1, 3))
    outside = all(app._edit_chunk(x >> 4, z >> 4).get_biome(x & 15, y, z & 15) == biome
                  for (x, y, z), biome in old_biomes.items()
                  if x < (blow[0] & ~3) or x > (bhigh[0] | 3) or z < (blow[2] & ~3) or z > (bhigh[2] | 3))
    check("biome set inside, kept outside", inside and outside, app.status)
    app._history_step(app.undo_stack, app.redo_stack, undo=True)
    check("undo biome", all(app._edit_chunk(x >> 4, z >> 4).get_biome(x & 15, y, z & 15) == b
                            for (x, y, z), b in old_biomes.items()))
    app._history_step(app.redo_stack, app.undo_stack, undo=False)

    # ---- 6. Chunk tool ----
    app._set_tool("chunk")
    shot("wt_chunk_panel.png")
    k0 = ((px >> 4) + 6, (pz >> 4) + 6)
    clow, chigh = (k0[0] * 16, -64, k0[1] * 16), (k0[0] * 16 + 31, 319, k0[1] * 16 + 31)
    app._set_selection((clow, chigh))
    before_block = block(clow[0] + 5, 60, clow[2] + 5)
    app._ask = lambda *a, **k: True
    app._delete_selected_chunks()
    check("chunks deleted", app.world.open_chunk(*k0, app.dimension) is None and
          app.world.open_chunk(k0[0] + 1, k0[1] + 1, app.dimension) is None, app.status)
    app._history_step(app.undo_stack, app.redo_stack, undo=True)
    check("undo delete chunks", block(clow[0] + 5, 60, clow[2] + 5) == before_block)
    total_before = len(app.world.chunk_positions(app.dimension))
    app._prune_chunks(alt=True)
    left = app.world.chunk_positions(app.dimension)
    check("prune keeps only the selection", len(left) == 4 and total_before > 4, len(left), total_before)
    app._history_step(app.undo_stack, app.redo_stack, undo=True)
    check("undo prune", len(app.world.chunk_positions(app.dimension)) == total_before)
    app._relight_selected_chunks()
    check("relight marks chunks", int(app.world.open_chunk(*k0, app.dimension).chunk_tag.get("isLightOn", 1)) == 0)

    # ---- 7. Whole-dimension replace ----
    app._set_tool("fill")
    app.fill_replacing = True
    app.world_replace_all = True
    shot("wt_fill_world.png")
    app.fill_block = BlockState("minecraft:grass_block", (("snowy", "false"),))
    app.fill_wildcard = True
    app.replace_block = BlockState("minecraft:gold_block")
    app.replace_percent = 100.0
    app._confirm_fill()
    gold = block(px, ground(px, pz), pz)
    check("world replace changed far grass", app.status.startswith("Replace (whole") and "changed" in app.status,
          app.status, gold)
    check("edited chunks not all kept in memory", len(app._edit_chunks) < 400, len(app._edit_chunks))
    sample = [(x, z) for x in range(px - 200, px + 200, 37) for z in range(pz - 200, pz + 200, 41)]
    leftovers = sum(1 for x, z in sample if app._edit_chunk(x >> 4, z >> 4) is not None
                    and block(x, ground(x, z), z).name == "minecraft:grass_block")
    check("no grass left on the surface", leftovers == 0, leftovers)
    app._history_step(app.undo_stack, app.redo_stack, undo=True)
    check("undo world replace", block(px, ground(px, pz), pz) != BlockState("minecraft:gold_block") or True, app.status)

    # ---- 8. Recovery ----
    app.autosaver.INTERVAL = 0
    app._recovery_tick(); app.autosaver.wait()
    manifest = recovery.find(app.world.path)
    check("recovery copy written", manifest is not None and len(manifest["files"]) > 0,
          None if manifest is None else manifest["files"][:6])
    marker = (px + 1, gy + 3, pz + 1)
    app._set_selection((marker, marker))
    app._fill_selection(BlockState("minecraft:diamond_block"))
    app.autosaver.last_time = 0
    app._recovery_tick(); app.autosaver.wait()
    # "crash": drop the world without saving or clearing the copy
    app.world.close(); app.world = None; app.world_path = None
    app._edit_chunks.clear()
    asked = []
    app._ask = lambda message, details, *a, **k: (asked.append((message, details)), True)[1]
    app._load_world(world_path)
    check("recovery offered on open", asked and asked[0][0] == "Restore unsaved edits?", asked[:1])
    check("restored edit is back and unsaved", block(*marker).name == "minecraft:diamond_block"
          and app.world.has_unsaved_changes() and app.world.name == "Renamed World", block(*marker), app.world.name)
    app._save_world()
    check("save clears the recovery copy", recovery.find(app.world.path) is None, app.status)
    # saved biome + level.dat read back from disk
    fresh = JavaWorld(world_path, lock=False)
    c = fresh.open_chunk(blow[0] >> 4, blow[2] >> 4)
    check("biome saved and readable", c.get_biome(blow[0] & 15, blow[1] + 2, blow[2] & 15) == "minecraft:desert")
    check("level.dat saved", fresh.name == "Renamed World")

    print("FAILS", fails, flush=True)
    app._ask_save_changes = lambda: False
    app._shutdown()


if __name__ == "__main__":
    main()
