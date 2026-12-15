"""What the far terrain (the coarse region meshes past the chunk meshes) costs:
the time to make one region's mesh at each cell size and where that time goes,
its size, and what keeping the region's heights and colours on disk would save.
Args: world (a copy), out."""
import cProfile
import io
import json
import os
import pstats
import sys
import time
from pathlib import Path

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")


def main():
    world_path, out = Path(sys.argv[1]), Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    import numpy as np
    import pygame
    from daiku.pygame_app import PygameEditor  # first: PyOpenGL options
    from OpenGL.GL import glFinish
    from daiku.render import region_lod
    from daiku.render.region_lod import LodColors, build_region_lod, drop_region
    app = PygameEditor(); pygame.display.flip = glFinish
    app._ask_save_changes = lambda: False
    app._load_world(world_path); app.screen = "editor"
    world, dimension = app.world, app.dimension
    colors = LodColors(*app._lod_args())
    result = {}

    files = sorted(world.region_directory(dimension).glob("r.*.*.mca"), key=lambda f: f.stat().st_size, reverse=True)
    result["regions_in_world"] = len(files)
    biggest = files[0]
    rx, rz = (int(part) for part in biggest.name.split(".")[1:3])
    result["region"] = [biggest.name, round(biggest.stat().st_size / 2**20, 1)]

    # One region at each cell size, as a worker does it (the first run also reads the file).
    for cell in (4, 8, 16, 2, 1):  # (4, 8 and 16 are in use; 2 and 1 are what finer far terrain would cost)
        begin = time.perf_counter()
        built = build_region_lod(world, dimension, rx, rz, cell, colors, colors.block_shapes)
        seconds = time.perf_counter() - begin
        drop_region(world, dimension, rx, rz)
        vertices = built[0]
        result[f"cell_{cell}"] = {"seconds": round(seconds, 2), "quads": len(vertices) // 4,
                                  "MB": round(vertices.nbytes / 2**20, 2),
                                  "chunks": int((built[2] > 0).sum())}

    # Where the time goes.
    profile = cProfile.Profile()
    profile.enable()
    build_region_lod(world, dimension, rx, rz, 4, colors, colors.block_shapes)
    profile.disable()
    drop_region(world, dimension, rx, rz)
    text = io.StringIO()
    pstats.Stats(profile, stream=text).strip_dirs().sort_stats("cumulative").print_stats(22)
    (out / "profile_region.txt").write_text(text.getvalue(), encoding="utf-8")

    # The same mesh from kept columns (what a file on disk would hold): the chunks
    # are not read at all.
    begin = time.perf_counter()
    columns = region_lod.region_columns(world, dimension, rx, rz, 4, colors, colors.block_shapes)
    result["columns_s"] = round(time.perf_counter() - begin, 2)
    drop_region(world, dimension, rx, rz)
    floats = region_lod.open_gaps(columns["heights"], columns["floor"], columns["under"])
    result["columns_with_gaps"] = 0 if columns["under"] is None else int((columns["under"] != region_lod.NO_HEIGHT).sum())
    result["columns_that_float"] = 0 if floats is None else int(floats.sum())
    kept = {name: (np.clip(value, 0, 255).astype(np.uint8) if name.endswith("rgb") else value)
            for name, value in columns.items() if value is not None}
    grid_file = out / "region_grid.npz"
    np.savez_compressed(grid_file, **kept)
    result["kept_grid_KB"] = round(grid_file.stat().st_size / 1024, 1)

    def from_grid(cell):
        """region_mesh from the kept columns."""
        found = dict.fromkeys(columns)
        with np.load(grid_file) as data:
            for name in data.files:
                found[name] = data[name].astype(np.float32 if name.endswith("rgb") else np.int32)
        return region_lod.region_mesh(found, rx, rz, cell)

    for cell in (4, 8, 16):
        begin = time.perf_counter()
        built = from_grid(cell)
        result[f"from_kept_cell_{cell}"] = {"seconds": round(time.perf_counter() - begin, 3),
                                            "quads": len(built[0]) // 4}

    (out / "far_result.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    print(json.dumps(result), flush=True)
    app._shutdown(); pygame.quit()


if __name__ == "__main__":
    main()
