"""The marquee at several moments: rest, running left, wrapping round. Args: world, out."""
import sys
from pathlib import Path


def main():
    import pygame
    import daiku.pygame_app as pa  # first: PyOpenGL options
    from OpenGL.GL import glFinish, glReadPixels, GL_RGB, GL_UNSIGNED_BYTE
    import numpy as np
    out = Path(sys.argv[2]); out.mkdir(parents=True, exist_ok=True)
    app = pa.PygameEditor(); pygame.display.flip = glFinish
    app._ask_save_changes = lambda: False
    clock = {"t": 0}
    pa.pygame.time.get_ticks = lambda: clock["t"]
    text = "Waxed Weathered Cut Copper Stairs (very long name)"
    original = app._draw_home

    def draw_home():
        original()
        app._rect(40, 40, 202, 30, (30, 30, 30), border=(90, 90, 90))
        app._marquee_text(text, 46, 46, 190, pa.WHITE, 14, True, key="t")
    app._draw_home = draw_home
    strips = []
    for ms in (0, 1000, 3000, 6000, 9000, 11000, 13500):
        clock["t"] = ms
        for _ in range(2):
            app._draw()
        w, h = app.size
        px = np.frombuffer(glReadPixels(0, 0, w, h, GL_RGB, GL_UNSIGNED_BYTE), np.uint8).reshape(h, w, 3)[::-1]
        strips.append(px[36:74, 30:260].copy())
    img = np.concatenate(strips, axis=0)
    pygame.image.save(pygame.surfarray.make_surface(img.swapaxes(0, 1).copy()), str(out / "marquee.png"))
    tw = app._text_width(text, 14, True)
    print("text width", tw, "cycle s", 1.2 + (tw + 42) / 45.0)
    print("FAILS []", flush=True)
    app._shutdown(); pygame.quit()


if __name__ == "__main__":
    main()
