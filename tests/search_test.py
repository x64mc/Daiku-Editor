"""Block picker search: kana / width folding, readings, IME composition, old IDs. Args: world, out."""
import sys
import time
from pathlib import Path


def main():
    import pygame
    from daiku.pygame_app import PygameEditor  # first: PyOpenGL options
    from OpenGL.GL import glFinish, glReadPixels, GL_RGB, GL_UNSIGNED_BYTE
    import numpy as np
    from daiku import block_search
    world, out = Path(sys.argv[1]), Path(sys.argv[2]); out.mkdir(parents=True, exist_ok=True)
    fails = []

    def check(name, ok):
        print(("PASS " if ok else "FAIL ") + name, flush=True)
        if not ok:
            fails.append(name)

    app = PygameEditor(); pygame.display.flip = glFinish
    app._ask_save_changes = lambda: False
    app._load_world(world); app.screen = "editor"
    for _ in range(3):
        app._draw()

    def shot(name):
        for _ in range(2):
            app._draw()
        w, h = app.size
        px = np.frombuffer(glReadPixels(0, 0, w, h, GL_RGB, GL_UNSIGNED_BYTE), np.uint8).reshape(h, w, 3)[::-1]
        pygame.image.save(pygame.surfarray.make_surface(px.swapaxes(0, 1).copy()), str(out / name))

    def ev(**kw):
        app._event(pygame.event.Event(kw.pop("type"), **kw))

    def search(text):
        app.block_picker_query = ""
        app.block_picker_composing = ""
        for ch in text:
            ev(type=pygame.TEXTINPUT, text=ch)
        return app.block_picker_results

    print("fold", block_search.fold("ｵｰｸ ノ カイダン"), "|", block_search.reading("磨かれた閃緑岩"), flush=True)
    app._open_block_picker("brush")
    for _ in range(100):  # the old-ID table loads in the background
        if block_search.legacy_state() not in ("idle", "loading"):
            break
        time.sleep(0.05)
    print("legacy", block_search.legacy_state(), flush=True)
    shot("picker_empty.png")

    r = search("おーく")
    check(f"hiragana finds katakana ({len(r)}: {r[:3]})", "minecraft:oak_planks" in r)
    r = search("ｵｰｸ")
    check("half-width katakana", "minecraft:oak_planks" in r)
    r = search("かこうがん")
    check(f"reading finds 花崗岩 ({r[:3]})", "minecraft:granite" in r)
    r = search("せんりょくがん")
    check(f"reading finds 閃緑岩 ({r[:3]})", "minecraft:diorite" in r)
    r = search("いし")
    check(f"いし finds 石 ({len(r)})", "minecraft:stone" in r)
    r = search("stone")
    check("English ids still work", "minecraft:stone" in r)

    r = search("35:14")
    check(f"35:14 -> red wool ({r[:2]}, {app.block_picker_selected})",
          r[:1] == ["minecraft:red_wool"] and app.block_picker_selected == "minecraft:red_wool")
    r = search("35")
    wools = [b for b in r if b.endswith("_wool")]
    check(f"35 -> 16 wools ({len(wools)})", len(wools) == 16 and r[0] == "minecraft:white_wool")
    print("labels", list(app.block_picker_legacy.items())[:4], flush=True)
    shot("picker_id_35.png")
    r = search("1:1")
    check(f"1:1 -> granite ({r[:1]})", r[:1] == ["minecraft:granite"])
    r = search("wool")
    check(f"old name wool -> all colours first ({r[:2]})",
          len([b for b in r[:16] if b.endswith('_wool')]) == 16)
    r = search("planks")
    check(f"old name planks ({r[:3]})", r[0] == "minecraft:oak_planks" and "minecraft:birch_planks" in r[:6])

    # IME: composing text searches already, Enter goes to the IME, then commit.
    app.block_picker_query = ""
    ev(type=pygame.TEXTEDITING, text="かこう", start=3, length=0)
    check(f"composing searched ({app.block_picker_results[:2]})", "minecraft:granite" in app.block_picker_results)
    shot("picker_composing.png")
    ev(type=pygame.KEYDOWN, key=pygame.K_RETURN, mod=0, unicode="\r")
    check("Enter while composing keeps the picker open", app.block_picker_open)
    ev(type=pygame.TEXTEDITING, text="", start=0, length=0)
    ev(type=pygame.TEXTINPUT, text="花崗")
    check(f"committed text ({app.block_picker_query!r})", app.block_picker_query == "花崗"
          and "minecraft:granite" in app.block_picker_results and app.block_picker_composing == "")
    ev(type=pygame.KEYDOWN, key=pygame.K_RETURN, mod=0, unicode="\r")
    check("Enter after commit chooses", not app.block_picker_open)
    print("FAILS", fails, flush=True)
    app._shutdown(); pygame.quit()


if __name__ == "__main__":
    main()
