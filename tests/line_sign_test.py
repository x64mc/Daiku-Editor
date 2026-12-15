"""Line tool, sign / container editors, block info and Prune lock, on a world copy."""
import sys, time, copy, math
from pathlib import Path


def main():
    import numpy as np, pygame, nbtlib
    from OpenGL.GL import glFinish, glReadPixels, GL_RGB, GL_UNSIGNED_BYTE
    from daiku.pygame_app import PygameEditor
    from daiku import items, world_tools_ui as ui, nbt_editors_ui as ne
    from daiku.editing import lines
    from daiku.world.chunk import BlockState
    from daiku.world.level import JavaWorld

    world_path, out = Path(sys.argv[1]), Path(sys.argv[2])
    out.mkdir(exist_ok=True)
    fails = []

    def check(label, ok, *info):
        print(("ok   " if ok else "FAIL ") + label, *info, flush=True)
        if not ok:
            fails.append(label)

    # ---- geometry ----
    seg = lines.segment((0, 0, 0), (10, 3, -4))
    check("segment ends and is gap-free", seg[0] == (0, 0, 0) and seg[-1] == (10, 3, -4) and len(seg) == 11
          and all(max(abs(a - b) for a, b in zip(p, q)) == 1 for p, q in zip(seg, seg[1:])))
    pts = [(0, 64, 0), (20, 64, 10), (40, 64, 0), (60, 64, 15)]
    path = lines.path_blocks(pts, curve=True)
    check("curve passes through every point", all(tuple(p) in path for p in pts), len(path))
    check("curve is connected", all(max(abs(a - b) for a, b in zip(p, q)) <= 1 for p, q in zip(path, path[1:])))
    closed = lines.path_blocks([(0, 0, 0), (10, 0, 0), (10, 0, 10), (0, 0, 10)], curve=True, closed=True)
    check("closed curve returns to the start", max(abs(a - b) for a, b in zip(closed[-1], closed[0])) <= 1)
    thick = lines.line_blocks([(0, 0, 0), (20, 0, 0)], thickness=3)
    check("thickness 3 widens the line", len(thick) > 21 * 5 and (10, 1, 0) in thick and (10, 0, 1) in thick, len(thick))
    mir = lines.line_blocks([(5, 0, 0), (9, 0, 3)], mirror="x", centre=2.0)
    check("mirror across x = 2", (-5, 0, 3) in mir and (-1, 0, 0) in mir and (9, 0, 3) in mir)
    mir_half = lines.line_blocks([(3, 0, 0)], mirror="x", centre=2.5)
    check("mirror between rows (x = 2.5)", set(mir_half) == {(3, 0, 0), (2, 0, 0)}, mir_half)
    try:
        lines.line_blocks([(0, 0, 0), (100000, 0, 0)], thickness=15)
        check("huge line refused", False)
    except ValueError:
        check("huge line refused", True)

    # ---- items / signs format ----
    stack = items.ItemStack("minecraft:diamond_sword", 1, "Excalibur", [("minecraft:sharpness", 5)])
    new_fmt = items.write_item(stack, 3, 4671)
    check("1.21.5+ item format", int(new_fmt["count"]) == 1 and str(new_fmt["components"]["minecraft:custom_name"]) == "Excalibur"
          and int(new_fmt["components"]["minecraft:enchantments"]["minecraft:sharpness"]) == 5
          and isinstance(new_fmt["Slot"], nbtlib.Byte), nbtlib.serialize_tag(new_fmt))
    mid_fmt = items.write_item(stack, 3, 4000)
    check("1.20.5-1.21.4 item format", "levels" in mid_fmt["components"]["minecraft:enchantments"]
          and str(mid_fmt["components"]["minecraft:custom_name"]) == '"Excalibur"', nbtlib.serialize_tag(mid_fmt))
    old_fmt = items.write_item(stack, 3, 3700)
    check("old item format", int(old_fmt["Count"]) == 1 and old_fmt["tag"]["Enchantments"][0]["lvl"] == 5
          and isinstance(old_fmt["Count"], nbtlib.Byte), nbtlib.serialize_tag(old_fmt))
    for dv, item in ((4671, new_fmt), (4000, mid_fmt), (3700, old_fmt)):
        back = items.read_item(item, dv)
        check(f"read back ({dv})", back.name == "Excalibur" and back.enchantments == [("minecraft:sharpness", 5)]
              and back.count == 1)
    book = items.ItemStack("minecraft:enchanted_book", 1, "", [("minecraft:mending", 1)])
    check("books use stored_enchantments", "minecraft:stored_enchantments" in items.write_item(book, 0, 4671)["components"])
    kept = nbtlib.parse_nbt('{Slot:0b,id:"minecraft:iron_pickaxe",count:1,components:{"minecraft:damage":40,"minecraft:custom_name":{text:"Old",color:"red"}}}')
    st = items.read_item(kept, 4671)
    st.count = 1
    again = items.write_item(st, 0, 4671)
    check("untouched components kept (damage, styled name)", again == kept, nbtlib.serialize_tag(again))
    check("max stack heuristics", items.max_stack("minecraft:diamond_sword") == 1 and items.max_stack("minecraft:ender_pearl") == 16
          and items.max_stack("minecraft:stone") == 64 and items.max_stack("minecraft:oak_sign") == 16
          and items.max_stack("minecraft:bucket") == 16 and items.max_stack("minecraft:water_bucket") == 1)

    sign = nbtlib.parse_nbt('{id:"minecraft:sign",x:0,y:0,z:0,is_waxed:0b,'
                            'front_text:{messages:[{"":""},{text:"Red",color:"red"},{"":""},{"":""}],color:"black",has_glowing_text:0b},'
                            'back_text:{messages:["","","",""],color:"black",has_glowing_text:0b}}')
    front, back, waxed = items.read_sign(sign, 4671)
    check("sign read", front.lines == ["", "Red", "", ""] and back.lines == [""] * 4 and not waxed)
    front.lines[0] = "こんにちは"; front.color = "blue"; front.glowing = True; back.lines[3] = "back"
    written = items.write_sign(sign, 4671, front, back, True)
    msgs = written["front_text"]["messages"]
    check("sign written: styled line kept, new line plain", str(msgs[0]["text"]) == "こんにちは"
          and str(msgs[1]["color"]) == "red" and str(written["front_text"]["color"]) == "blue"
          and int(written["front_text"]["has_glowing_text"]) == 1 and int(written["is_waxed"]) == 1
          and str(written["back_text"]["messages"][3]) == "back", nbtlib.serialize_tag(written))
    old_sign = nbtlib.parse_nbt('{id:"minecraft:sign",front_text:{messages:[\'""\',\'{"text":"Hi"}\',\'""\',\'""\'],color:"black",has_glowing_text:0b},back_text:{messages:[\'""\',\'""\',\'""\',\'""\'],color:"black",has_glowing_text:0b}}')
    f2, b2, _w = items.read_sign(old_sign, 4000)
    check("1.20-1.21.4 sign JSON read", f2.lines == ["", "Hi", "", ""])
    f2.lines[2] = "New"
    w2 = items.write_sign(old_sign, 4000, f2, b2, False)
    check("1.20-1.21.4 sign JSON write", str(w2["front_text"]["messages"][2]) == '"New"'
          and str(w2["front_text"]["messages"][1]) == '{"text":"Hi"}')

    # ---- the app ----
    app = PygameEditor(); pygame.display.flip = glFinish
    app._load_world(world_path); app.screen = "editor"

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
        return app._edit_chunk(x >> 4, z >> 4).get_block(x & 15, y, z & 15)

    def ground(x, z):
        for y in range(200, -64, -1):
            if block(x, y, z).name not in ("minecraft:air", "minecraft:cave_air"):
                return y
        return 0

    px, _py, pz = (int(v) for v in app.player_position)
    gy = ground(px, pz)

    # block info: stays (dimmed) over the sky
    center = (app.size[0] // 2, app.size[1] // 2)
    app.camera_pos = [px + 0.5, gy + 14.0, pz + 12.5]; app.yaw, app.pitch = 0.0, -45.0
    frames(3)
    real_mouse = pygame.mouse.get_pos
    pygame.mouse.get_pos = lambda: center
    app.block_info_time = 0; app.block_info_key = None
    app._update_block_info()
    info = app.block_info
    check("block info shows XYZ", info is not None and info[0].startswith("XYZ: "), info)
    pygame.mouse.get_pos = lambda: (center[0], 45)  # top of the scene: sky
    app.yaw, app.pitch = 0.0, 30.0
    frames(1)
    app.block_info_time = 0
    app._update_block_info()
    check("block info kept (stale) over the sky", app.block_info == info and app.block_info_stale)
    shot("ls_block_info_stale.png")
    pygame.mouse.get_pos = real_mouse

    # line tool
    app.yaw, app.pitch = 0.0, -55.0
    app.camera_pos = [px + 0.5, gy + 30.0, pz + 30.5]
    app._set_tool("line")
    base = gy + 3
    app.line_points = [(px - 12, base, pz), (px, base, pz - 10), (px + 12, base, pz)]
    app._line_set_curve(True)
    app._line_set_thickness(2)
    app.line_selected = 0
    app._line_set_mirror("z")
    app._line_shift_centre(4)
    app._set_slot_block("line", BlockState("minecraft:gold_block"))
    blocks, quads, error = app._line_blocks()
    check("line preview computed", blocks and len(quads) and not error, len(blocks or ()), error)
    shot("ls_line_preview.png")
    before = {b: block(*b) for b in blocks}
    app._line_draw()
    check("line drawn", all(block(*b).name == "minecraft:gold_block" for b in blocks if -64 <= b[1] <= 319))
    app._history_step(app.undo_stack, app.redo_stack, undo=True)
    check("line undone", all(block(*b) == before[b] for b in blocks))
    app._history_step(app.redo_stack, app.undo_stack, undo=False)
    check("line redone", all(block(*b).name == "minecraft:gold_block" for b in blocks))
    shot("ls_line_drawn.png")
    app._history_step(app.undo_stack, app.redo_stack, undo=True)
    # only into air
    app.line_only_air = True
    app.line_mirror = None
    app.line_points = [(px - 3, gy, pz + 2), (px + 3, gy, pz + 2)]  # along the ground: existing blocks kept
    ground_blocks = {b: block(*b) for b in lines.line_blocks(app.line_points, thickness=2)}
    app._line_draw()
    check("only into air keeps blocks", all(block(*b) == s for b, s in ground_blocks.items()
                                            if s.name not in ("minecraft:air", "minecraft:cave_air", "minecraft:void_air")))
    if app.undo_stack and isinstance(app.undo_stack[-1], list):
        app._history_step(app.undo_stack, app.redo_stack, undo=True)
    app.line_only_air = False
    # mouse: add a point by clicking, drag it
    app.line_points = []; app.line_selected = None
    frames(2)
    app._line_mouse_down(center)
    check("click adds a point", len(app.line_points) == 1, app.line_points)
    p0 = app.line_points[0]
    frames(1)
    screen = app._line_screen(p0)
    app._line_mouse_down((int(screen[0]), int(screen[1])))
    check("click on a point starts a drag", app.line_drag is not None)
    app._line_mouse_move((int(screen[0]) + 120, int(screen[1])))
    app._line_mouse_up()
    check("drag moves the point (same height)", app.line_points[0] != p0 and app.line_points[0][1] == p0[1],
          p0, app.line_points[0])
    app._line_key(pygame.K_BACKSPACE)
    check("Backspace deletes the point", not app.line_points)

    # Prune lock
    app._set_tool("chunk")
    app._set_selection(((px, gy, pz), (px + 1, gy, pz + 1)))
    total = len(app.world.chunk_positions(app.dimension))
    app._prune_chunks(alt=False)
    check("prune locked without Alt", len(app.world.chunk_positions(app.dimension)) == total and "locked" in app.status)
    asked = {}
    real_ask = app._ask
    app._ask = lambda message, *a, **k: asked.setdefault("m", message) and False
    app._prune_chunks(alt=True)
    check("prune with Alt asks first", "outside the selection" in asked.get("m", ""), asked)
    app._ask = real_ask
    shot("ls_chunk_panel.png")

    # sign + chest through the E key flow
    sx, sy, sz = px + 2, gy + 1, pz + 2
    if sx & 15 == 15:
        sx -= 1
    cxp, czp = sx + 1, sz
    chunk = app._edit_chunk(sx >> 4, sz >> 4)
    chunk.set_block(sx & 15, sy, sz & 15, BlockState("minecraft:oak_sign", (("rotation", "0"), ("waterlogged", "false"))))
    chunk.set_block(cxp & 15, sy, czp & 15,
                    BlockState("minecraft:chest", (("facing", "north"), ("type", "single"), ("waterlogged", "false"))))

    def at(tag, x, y, z):
        tag["x"], tag["y"], tag["z"] = nbtlib.Int(x), nbtlib.Int(y), nbtlib.Int(z)
        return tag
    bes = nbtlib.List[nbtlib.Compound](list(chunk.chunk_tag.get("block_entities") or ()))
    bes.append(at(copy.deepcopy(sign), sx, sy, sz))
    bes.append(at(nbtlib.parse_nbt('{id:"minecraft:chest",keepPacked:0b,components:{},Items:['
                                   '{Slot:0b,id:"minecraft:iron_pickaxe",count:1,components:{"minecraft:damage":40}},'
                                   '{Slot:5b,id:"minecraft:bread",count:12}]}'), cxp, sy, czp))
    chunk.chunk_tag["block_entities"] = bes
    app._save_edited_chunks({chunk})
    captured = {}

    def fake_dialog(dialog):
        captured.setdefault("dialogs", []).append(dialog)
        app.dialog = dialog
        handler = captured["handler"]
        result = handler(dialog)
        app.dialog = None
        return result
    app._run_dialog = fake_dialog

    def sign_handler(dialog):
        check("E on a sign opens the sign editor", isinstance(dialog, ne.SignEditorDialog), type(dialog).__name__)
        dialog.focus = ("front", 0)
        dialog.event(app, pygame.event.Event(pygame.TEXTINPUT, text="ようこそ"))
        dialog.event(app, pygame.event.Event(pygame.KEYDOWN, key=pygame.K_DOWN, mod=0, unicode=""))
        dialog.event(app, pygame.event.Event(pygame.KEYDOWN, key=pygame.K_DOWN, mod=0, unicode=""))
        dialog.event(app, pygame.event.Event(pygame.TEXTINPUT, text="MCEdit"))
        dialog.front.color = "green"
        shot("ls_sign_editor.png")
        dialog.apply()
        return dialog.result[0]
    captured["handler"] = sign_handler
    hover = {"value": (sx, sy, sz)}
    app._hover_block = lambda: hover["value"]
    app._edit_block_under_cursor()
    be = next(e for e in app._edit_chunk(sx >> 4, sz >> 4).chunk_tag["block_entities"]
              if (int(e["x"]), int(e["y"]), int(e["z"])) == (sx, sy, sz))
    msgs = be["front_text"]["messages"]
    check("sign text applied", items.text_of(msgs[0], False) == "ようこそ" and items.text_of(msgs[2], False) == "MCEdit"
          and str(be["front_text"]["color"]) == "green", nbtlib.serialize_tag(be))
    app._history_step(app.undo_stack, app.redo_stack, undo=True)
    be = next(e for e in app._edit_chunk(sx >> 4, sz >> 4).chunk_tag["block_entities"]
              if (int(e["x"]), int(e["y"]), int(e["z"])) == (sx, sy, sz))
    check("sign undo", items.text_of(be["front_text"]["messages"][0], False) == "")
    app._history_step(app.redo_stack, app.undo_stack, undo=False)

    def chest_handler(dialog):
        check("E on a chest opens the container editor", isinstance(dialog, ne.ContainerDialog), type(dialog).__name__)
        check("chest slots read", set(dialog.slots) == {0, 5} and dialog.count_slots == 27)
        dialog.select_slot(2)
        dialog.start_choosing("item")
        dialog.search.text = "ダイヤモンドの剣"
        dialog._refresh_results()
        check("Japanese search finds the sword", "minecraft:diamond_sword" in dialog.results, dialog.results[:5])
        dialog.search.text = "だいやもんどのつるはし"
        dialog._refresh_results()
        check("hiragana search finds katakana names", "minecraft:diamond_pickaxe" in dialog.results, dialog.results[:5])
        dialog.set_item("minecraft:diamond_sword")
        dialog.start_choosing("enchant")
        dialog.search.text = "sharp"; dialog._refresh_results()
        dialog.choose(0)
        dialog.name.text = "聖剣"
        dialog.select_slot(5)
        dialog.count.text = "99"
        dialog._store_fields()
        check("count clamped to the stack size", dialog.slots[5].count == 64 and dialog.error, dialog.error)
        dialog.move_slot(5, 8)
        dialog.select_slot(2)
        app.dialog = dialog
        shot("ls_container_editor.png")
        dialog.start_choosing("item"); dialog.search.text = "pick"; dialog._refresh_results()
        shot("ls_container_chooser.png")
        dialog._stop_choosing()
        dialog.apply()
        return dialog.result[0]
    captured["handler"] = chest_handler
    hover["value"] = (cxp, sy, czp)
    app._edit_block_under_cursor()
    be = next(e for e in app._edit_chunk(cxp >> 4, czp >> 4).chunk_tag["block_entities"]
              if (int(e["x"]), int(e["y"]), int(e["z"])) == (cxp, sy, czp))
    by_slot = {int(i["Slot"]): i for i in be["Items"]}
    sword = by_slot.get(2)
    check("chest items applied", sword is not None and str(sword["id"]) == "minecraft:diamond_sword"
          and int(sword["components"]["minecraft:enchantments"]["minecraft:sharpness"]) == 5
          and str(sword["components"]["minecraft:custom_name"]) == "聖剣"
          and int(by_slot[8]["count"]) == 64 and 5 not in by_slot
          and int(by_slot[0]["components"]["minecraft:damage"]) == 40, nbtlib.serialize_tag(be))

    def advanced_handler(dialog):
        if isinstance(dialog, ne.ContainerDialog):
            dialog._advanced()
            return dialog.result[0]
        check("Advanced opens the NBT tree", isinstance(dialog, ui.NbtEditorDialog))
        return None
    captured["handler"] = advanced_handler
    app._edit_block_under_cursor()

    # E on a plain block
    hover["value"] = (px, gy, pz)
    app._edit_block_under_cursor()
    check("E on a plain block explains", "no data" in app.status, app.status)

    # save and read back from disk
    app._save_world()
    app._ask_save_changes = lambda: False
    app._close_world()
    w2 = JavaWorld(world_path)
    c2 = w2.open_chunk(cxp >> 4, czp >> 4, "Overworld")
    be2 = next(e for e in c2.chunk_tag["block_entities"] if (int(e["x"]), int(e["y"]), int(e["z"])) == (cxp, sy, czp))
    sg2 = next(e for e in w2.open_chunk(sx >> 4, sz >> 4, "Overworld").chunk_tag["block_entities"]
               if (int(e["x"]), int(e["y"]), int(e["z"])) == (sx, sy, sz))
    check("saved to disk", any(str(i["id"]) == "minecraft:diamond_sword" for i in be2["Items"])
          and items.text_of(sg2["front_text"]["messages"][0], False) == "ようこそ")
    w2.close()
    print("FAILS", fails, flush=True)
    app._ask_save_changes = lambda: False
    app._shutdown()


if __name__ == "__main__":
    main()
