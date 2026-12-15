"""block_entity_id against the game's reports, and tripwire_attached on a small box."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np


def main():
    from daiku.world.chunk import BlockState, block_entity_id
    from daiku.editing.shapes import tripwire_attached
    reports = Path(sys.argv[1])
    blocks = json.loads((reports / "blocks.json").read_text())
    types = set(json.loads((reports / "registries.json").read_text())["minecraft:block_entity_type"]["entries"])
    fails = []
    by_type = {}
    for name in blocks:
        entity = block_entity_id(name)
        if entity is None:
            continue
        if entity not in types:
            fails.append(f"{name} -> {entity} not a type")
        by_type.setdefault(entity, []).append(name.split(":")[1])
    for entity in sorted(types):
        names = by_type.get(entity, [])
        print(f"{entity:<36} {len(names):>3}  {' '.join(sorted(names)[:6])}")
    unused = types - set(by_type) - {"minecraft:piston"}
    if unused:
        fails.append(f"types with no block: {sorted(unused)}")

    def s(name, **p):
        return BlockState("minecraft:" + name, tuple(sorted(p.items())))
    air = s("air")
    # A line: hook(east) wire wire hook(west), a broken one, and one past the edge.
    rows = {
        0: [s("stone"), s("tripwire_hook", facing="east"), s("tripwire"), s("tripwire"),
            s("tripwire_hook", facing="west"), s("stone")],
        2: [s("stone"), s("tripwire_hook", facing="east"), s("tripwire"), air, s("tripwire"),
            s("tripwire_hook", facing="west")],
        4: [s("tripwire")] * 5 + [s("tripwire_hook", facing="west")],
        6: [s("tripwire_hook", facing="east", attached="true"), s("tripwire", attached="true"),
            s("stone"), air, air, air],
    }
    grid = {}
    for z, row in rows.items():
        for x, state in enumerate(row):
            grid[(x, 0, z)] = state

    def state_at(x, y, z):
        if not (0 <= x < 6 and z in rows and y == 0):
            return None if not (0 <= x < 6) else air
        return grid[(x, y, z)]
    changes = tripwire_attached(state_at, list(grid))

    def attached(x, z):
        state = changes.get((x, 0, z), grid[(x, 0, z)])
        return dict(state.properties).get("attached")

    def check(name, ok):
        print(("PASS " if ok else "FAIL ") + name)
        if not ok:
            fails.append(name)
    check("full line attached", all(attached(x, 0) == "true" for x in (1, 2, 3, 4)))
    check("broken line not attached", all(attached(x, 2) == "false" for x in (1, 2, 4, 5)))
    check("string running off the edge left", attached(3, 4) is None and attached(4, 4) is None
          and attached(5, 4) is None)
    check("line cut by stone undone", attached(0, 6) == "false" and attached(1, 6) == "false")
    print("FAILS", fails)


if __name__ == "__main__":
    main()
