import sys, time
from pathlib import Path
def main():
    import numpy as np, pygame
    from OpenGL.GL import glFinish, glReadPixels, GL_RGB, GL_UNSIGNED_BYTE
    from daiku.pygame_app import PygameEditor
    world, out = Path(sys.argv[1]), Path(sys.argv[2])
    app = PygameEditor(); pygame.display.flip = glFinish
    app._load_world(world); app.screen = "editor"
    t0 = time.perf_counter()
    while not app.entity_index.done and time.perf_counter() - t0 < 10:
        time.sleep(0.05)
    idx = app.entity_index
    print("entity index done", idx.done, "chunks", len(idx.chunks), f"{time.perf_counter()-t0:.2f}s", flush=True)
    # densest chunk near the camera
    cx, cz = int(app.camera_pos[0]) >> 4, int(app.camera_pos[2]) >> 4
    best = max(idx.chunks.items(), key=lambda kv: len(kv[1]) - 0.05 * (abs(kv[0][0]-cx) + abs(kv[0][1]-cz)))
    p = best[1]["pos"].mean(axis=0)
    print("target chunk", best[0], "n", len(best[1]), "at", p.round(1), flush=True)
    app.camera_pos[:] = [float(p[0]), float(p[1]) + 9.0, float(p[2]) + 12.0]; app.yaw, app.pitch = 0.0, -35.0
    def run(limit):
        t = time.perf_counter(); n = 0
        while time.perf_counter() - t < limit:
            pygame.event.pump(); app._draw(); n += 1
            if n > 30 and not app.mesh_jobs and app.mesh_candidate_iterator is None and not app.mesh_priority_queue:
                break
    def shot(name):
        for _ in range(3):
            pygame.event.pump(); app._draw()
        glFinish(); w, h = app.size
        px = np.frombuffer(glReadPixels(0, 0, w, h, GL_RGB, GL_UNSIGNED_BYTE), np.uint8).reshape(h, w, 3)[::-1]
        pygame.image.save(pygame.surfarray.make_surface(px.swapaxes(0, 1).copy()), str(out / name))
    run(40)
    print("entities drawn", app.entity_count, flush=True)
    shot("entities_on.png")
    # frame cost with entities
    ts = []
    for _ in range(60):
        t = time.perf_counter(); pygame.event.pump(); app._draw(); glFinish(); ts.append(time.perf_counter() - t)
    print(f"frame median {np.median(ts)*1000:.1f} ms", flush=True)
    # Show menu: open, click Entities row -> hidden
    sx, sy, sw, sh = app._top_bar_rects()["show"]; show_at = (int(sx + sw / 2), int(sy + sh / 2))
    app._click(show_at); print("menu open", app.show_menu_open, flush=True)
    shot("show_menu.png")
    x, y, w, h = app._show_item_rect(1); app._click((x + 20, y + 10))
    print("after click: show_entities", app.show_entities, "menu", app.show_menu_open, "|", app.status, flush=True)
    shot("entities_off.png")
    app._click(show_at); x, y, w, h = app._show_item_rect(1); app._click((x + 20, y + 10))
    print("toggled back:", app.show_entities, "|", app.status, flush=True)
    import os; os._exit(0)
if __name__ == "__main__":
    main()
