"""Line tool after the tester's notes: async sweeps, placement, Continue,
axis arrows, sliders and the Details dialog. Args: world, out."""
import math, sys, time
from pathlib import Path


def main():
    import pygame
    from daiku.pygame_app import PygameEditor  # first: PyOpenGL options
    from OpenGL.GL import glFinish, glReadPixels, GL_RGB, GL_UNSIGNED_BYTE
    import numpy as np
    from daiku.editing import lines
    world, out = Path(sys.argv[1]), Path(sys.argv[2]); out.mkdir(parents=True, exist_ok=True)
    app = PygameEditor(); pygame.display.flip = glFinish
    app._ask_save_changes = lambda: False
    app._load_world(world); app.screen = "editor"
    fails = []

    def check(name, ok):
        print(("PASS " if ok else "FAIL ") + name, flush=True)
        if not ok:
            fails.append(name)

    def ev(kind, pos, button=1):
        if kind == pygame.MOUSEMOTION:
            app._event(pygame.event.Event(kind, pos=pos, rel=(0, 0), buttons=(1, 0, 0)))
        else:
            app._event(pygame.event.Event(kind, pos=pos, button=button))

    def key(k):
        app._event(pygame.event.Event(pygame.KEYDOWN, key=k, mod=0, unicode=""))

    def shot(name):
        for _ in range(3):
            app._draw()
        w, h = app.size
        px = np.frombuffer(glReadPixels(0, 0, w, h, GL_RGB, GL_UNSIGNED_BYTE), np.uint8).reshape(h, w, 3)[::-1]
        pygame.image.save(pygame.surfarray.make_surface(px.swapaxes(0, 1).copy()), str(out / name))

    def settle(limit=30.0):
        t = time.perf_counter()
        while time.perf_counter() - t < limit:
            app._line_blocks()
            if not app.line_busy:
                return True
            time.sleep(0.02)
        return False

    app._set_tool("line")
    app.pitch = -40.0
    for _ in range(5):
        app._draw()
    cx, cy, cz = (int(v) for v in app.camera_pos)
    y = cy - 20
    fx, fz = math.sin(math.radians(app.yaw)), -math.cos(math.radians(app.yaw))
    rx, rz = math.cos(math.radians(app.yaw)), math.sin(math.radians(app.yaw))
    base = (cx + fx * 30, cz + fz * 30)
    pts = [(int(base[0] - rx * 30), y, int(base[1] - rz * 30)), (int(base[0] + rx * 30), y, int(base[1] + rz * 30))]

    # 1. A big sweep never holds the screen up.
    app.line_points = list(pts); app.line_selected = None
    app._line_set_section("ellipse")
    app._line_set_sweep("line_width", 60); app._line_set_sweep("line_height", 40)
    t = time.perf_counter(); app._line_blocks(); first = time.perf_counter() - t
    check(f"big sweep starts at once ({first:.3f}s) and is busy", first < 0.3 and app.line_busy)
    t = time.perf_counter(); app._draw(); frame = time.perf_counter() - t
    check(f"a frame while it works is quick ({frame:.3f}s)", frame < 0.5)
    shot("busy.png")
    check("the sweep finishes", settle())
    blocks = app.line_preview[0]
    check(f"the finished sweep has blocks ({len(blocks or []):,})", blocks is not None and len(blocks) > 10_000)
    # Changing the width while one works cancels it and starts again.
    app._line_set_sweep("line_width", 80); app._line_blocks()
    old_job = app.line_job
    app._line_set_sweep("line_width", 30); app._line_blocks()
    check("a new width cancels the old job", old_job is not None and old_job[1].is_set())
    check("and the new one finishes", settle())

    # 2. Placement: the points at the bottom, middle or top of the section.
    app._line_set_sweep("line_width", 9); app._line_set_sweep("line_height", 5)
    for place, test in (("bottom", lambda ys: ys.min() == y), ("centre", lambda ys: ys.min() == y - 2 and ys.max() == y + 2),
                        ("top", lambda ys: ys.max() == y)):
        app._line_set_place(place); settle()
        ys = np.asarray(app.line_preview[0])[:, 1]
        check(f"place {place}: rows {ys.min() - y}..{ys.max() - y} from the points", test(ys))
    app._line_set_sweep("line_half", "lower"); app._line_set_place("bottom"); settle()
    ys = np.asarray(app.line_preview[0])[:, 1]
    check(f"lower half on top: rows {ys.min() - y}..{ys.max() - y}", ys.min() == y and ys.max() == y + 2)
    app._line_set_sweep("line_half", "whole")
    app._line_set_place("air")
    check("In air turns Air aim on, centred", app.air_aim and app.line_anchor == "centre" and app._line_place() == "air")
    app._line_set_place("bottom")
    check("On top turns Air aim off", not app.air_aim and app.line_anchor == "bottom")

    # 3. Draw Line waits for the sweep.
    app._line_set_sweep("line_width", 40); app._line_set_sweep("line_height", 24)
    app._line_blocks()
    undo = len(app.undo_stack)
    app._line_draw()
    check(f"Draw waited and drew ({app.status[:60]})", len(app.undo_stack) == undo + 1 and not app.line_busy)
    app._history_step(app.undo_stack, app.redo_stack, undo=True)

    # 4. Continue: the next line goes on from the end, same direction and size.
    app._line_set_sweep("line_width", 9); app._line_set_sweep("line_height", 5)
    app._line_set_sweep("line_end_scale", 60)
    mid = ((pts[0][0] + pts[1][0]) // 2, y + 6, (pts[0][2] + pts[1][2]) // 2)
    app.line_points = [pts[0], mid, pts[1]]; app.line_curve = True; app.line_lead = None
    undo = len(app.undo_stack)
    app._line_continue()
    check("Continue keeps only the end point and a lead", app.line_points == [pts[1]] and app.line_lead is not None)
    check("the new piece starts at the old end size", app.line_start_scale == 60)
    check("Continue is one undo step", len(app.undo_stack) == undo + 1)
    nxt = (pts[1][0] + int(rx * 20), y, pts[1][2] + int(rz * 20))
    app.line_points.append(nxt)
    samples = lines.curve_samples(app.line_points, False, app.line_lead)
    check(f"a 2-point piece with a lead curves ({len(samples)} samples)", len(samples) > 3)
    d0 = np.subtract(samples[1], samples[0]); lead_dir = np.subtract(pts[1], app.line_lead)
    cos = float(d0 @ lead_dir / (np.linalg.norm(d0) * np.linalg.norm(lead_dir) + 1e-9))
    check(f"it leaves the joint the way the last one arrived (cos {cos:.2f})", cos > 0.8)
    check("the sweep with a lead finishes", settle() and app.line_preview[0])
    app._history_step(app.undo_stack, app.redo_stack, undo=True)
    check("undo brings the old points and no lead", len(app.line_points) == 3 and app.line_lead is None)
    app._line_set_sweep("line_end_scale", 100); app._line_set_sweep("line_start_scale", 100)
    app.line_curve = False

    # 5. The selected point's arrows: drag along Y only (a point in the middle of the screen).
    pts = [(int(base[0]), y, int(base[1])), pts[1]]
    app.line_points = list(pts); app.line_selected = 0
    for _ in range(2):
        app._draw()
    centre, length = app._line_handle_frame()
    tip = list(centre); tip[1] += length * 0.7
    sx, sy = app._line_project([[c - 0.5 for c in tip]])[0]
    press = (int(sx), int(sy))
    ev(pygame.MOUSEMOTION, press)
    check(f"hover finds the Y arrow ({app.line_hover})", app.line_hover == ("axis", 1))
    ev(pygame.MOUSEBUTTONDOWN, press)
    ev(pygame.MOUSEMOTION, (press[0] + 30, press[1] - 80))
    moved = app.line_points[0]
    shot("arrow_drag.png")
    ev(pygame.MOUSEBUTTONUP, (press[0] + 30, press[1] - 80))
    check(f"Y arrow moved only Y: {pts[0]} -> {moved}",
          moved[0] == pts[0][0] and moved[2] == pts[0][2] and moved[1] > pts[0][1])
    for axis in (0, 2):
        app.line_points = list(pts); app.line_selected = 0
        for _ in range(2):
            app._draw()
        centre, length = app._line_handle_frame()
        tip = list(centre); tip[axis] += length * 0.7
        a = app._line_project([[c - 0.5 for c in centre]])[0]
        b = app._line_project([[c - 0.5 for c in tip]])[0]
        press = (int(b[0]), int(b[1]))
        ev(pygame.MOUSEMOTION, press)
        if app.line_hover != ("axis", axis):
            check(f"hover {'XYZ'[axis]} arrow ({app.line_hover})", False)
            continue
        away = (b - a) / max(1e-6, np.linalg.norm(b - a)) * 70
        ev(pygame.MOUSEBUTTONDOWN, press)
        ev(pygame.MOUSEMOTION, (int(press[0] + away[0]), int(press[1] + away[1])))
        ev(pygame.MOUSEBUTTONUP, (int(press[0] + away[0]), int(press[1] + away[1])))
        p = app.line_points[0]
        others = [k for k in range(3) if k != axis]
        check(f"{'XYZ'[axis]} arrow: {pts[0]} -> {p}",
              all(p[k] == pts[0][k] for k in others) and p[axis] > pts[0][axis])

    # 6. Panel: sliders, the wheel, Continue, Details.
    app.line_points = list(pts); app.line_selected = None
    for _ in range(2):
        app._draw()
    shot("panel_sweep.png")
    controls = app._tool_panel_controls()
    names = [c[1] for c in controls if isinstance(c[1], str)]
    check(f"panel has number boxes {names}", "num_line_width" in names and "num_line_height" in names)
    px, py, pw, ph = app._tool_panel_rect()
    check(f"panel fits the window ({py}+{ph} <= {app.size[1] - 92})", py + ph <= app.size[1] - 92 + 1)
    rows = app.panel_wheel_rows
    width_row = rows[0][0]
    before = app.line_width
    pygame.mouse.set_pos((int(width_row[0] + 40), int(width_row[1] + 10)))
    app._wheel_rows_hit(app.panel_wheel_rows, 1, (width_row[0] + 40, width_row[1] + 10))
    check(f"wheel over Width: {before} -> {app.line_width}", app.line_width == before + 1)
    app.num_line_height = "17"; app._commit_number_field("num_line_height")
    check(f"typed Height 17 -> {app.line_height}", app.line_height == 17)
    app.num_line_height = "999"; app._commit_number_field("num_line_height")
    check(f"typed Height 999 is kept in range -> {app.line_height}", app.line_height == 96)
    app._line_set_sweep("line_height", 7)
    details = [c for c in app._tool_panel_controls() if c[1] == app._open_line_adv]
    check("panel has a Details button", len(details) == 1)
    r = details[0][0]
    ev(pygame.MOUSEBUTTONDOWN, (r[0] + 5, r[1] + 5)); ev(pygame.MOUSEBUTTONUP, (r[0] + 5, r[1] + 5))
    check("Details opens the dialog", app.line_adv_open)
    shot("details.png")
    cells = app._line_section_cells()
    check(f"section view: {len(cells)} cells", len(cells) > 20)
    app._line_adv_controls()
    row = app.line_adv_wheel[0][0]
    before = app.line_width
    app._wheel(1) if False else app._wheel_line_adv(1, (row[0] + 100, row[1] + 10))
    check(f"wheel in the dialog: width {before} -> {app.line_width}", app.line_width == before + 1)
    app._line_set_sweep("line_hollow", 2); app._line_set_sweep("line_half", "lower")
    shot("details_hollow.png")
    key(pygame.K_ESCAPE)
    check("Esc closes the dialog", not app.line_adv_open)
    cont = [c for c in app._tool_panel_controls() if c[1] == app._line_continue]
    check("panel has a Continue button", len(cont) == 1)
    app._line_set_section("line")
    for _ in range(2):
        app._draw()
    shot("panel_line.png")
    names = [c[1] for c in app._tool_panel_controls() if isinstance(c[1], str)]
    check("line mode has a Thickness box", "num_line_thickness" in names)
    print("FAILS", fails, flush=True)
    app._shutdown(); pygame.quit()


if __name__ == "__main__":
    main()
