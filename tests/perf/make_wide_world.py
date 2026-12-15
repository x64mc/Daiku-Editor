"""Makes a wide world of natural terrain for measuring long distances: the four
fullest regions of the 1.21.11 test world, side by side, 6 x 6 regions (about
310 MB). The test world's own player stands near the middle of it, with whole
chunks 48 and more chunks away on every side. The terrain does not join at the
seams, which does not matter for measuring. Args: the folder to make.

    .venv\\Scripts\\python.exe tests\\perf\\make_wide_world.py D:\\somewhere\\wide_world
    powershell -ExecutionPolicy Bypass -File tests\\perf\\run_perf.ps1 -World D:\\somewhere\\wide_world -View 32 -Detail 32 -Turn
"""
import shutil
import sys
from pathlib import Path


def main():
    source = Path(__file__).resolve().parents[1] / "fixtures" / "world_1.21.11"
    target = Path(sys.argv[1])
    if target.exists():
        raise SystemExit(f"{target} is there already: give a folder that does not exist yet")
    shutil.copytree(source, target, ignore=shutil.ignore_patterns("region", "session.lock", "entities", "poi"))
    (target / "region").mkdir()
    size = 0
    for region_z in range(-4, 2):
        for region_x in range(-2, 4):
            name = f"r.{region_x % 2}.{-2 + region_z % 2}.mca"
            shutil.copy2(source / "region" / name, target / "region" / f"r.{region_x}.{region_z}.mca")
            size += (source / "region" / name).stat().st_size
    print(f"{target}: 36 regions, {size / 2**20:.0f} MB")


if __name__ == "__main__":
    main()
