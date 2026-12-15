"""Block reads and writes over a world, recording every change for undo."""

from __future__ import annotations

from daiku.world.chunk import BlockState


AIR = BlockState("minecraft:air")
WORLD_HEIGHT = {"Overworld": (-64, 319), "Nether": (0, 255), "End": (0, 255)}


class EditSession:
    """Collects (position -> (original, current)) for one undoable operation.

    ``chunks`` is the editor's open-chunk cache, shared so unsaved edits are
    what later reads see. Chunks that do not exist (ungenerated) are skipped.
    """

    def __init__(self, world, dimension: str, chunks: dict):
        self.world = world
        self.dimension = dimension
        self.chunks = chunks
        self.min_y, self.max_y = WORLD_HEIGHT.get(dimension, (-64, 319))
        self.original: dict[tuple[int, int, int], BlockState] = {}
        self.current: dict[tuple[int, int, int], BlockState] = {}
        self.touched: set = set()

    def _chunk(self, x: int, z: int):
        key = (self.dimension, x >> 4, z >> 4)
        chunk = self.chunks.get(key)
        if chunk is None:
            chunk = self.world.open_chunk(x >> 4, z >> 4, self.dimension)
            if chunk is not None:
                self.chunks[key] = chunk
        return chunk

    def get(self, x: int, y: int, z: int) -> BlockState | None:
        """The block now (including this session's edits); None outside the world."""
        if not self.min_y <= y <= self.max_y:
            return None
        chunk = self._chunk(x, z)
        if chunk is None:
            return None
        return chunk.get_block(x & 15, y, z & 15)

    def set(self, x: int, y: int, z: int, state: BlockState) -> bool:
        if not self.min_y <= y <= self.max_y:
            return False
        chunk = self._chunk(x, z)
        if chunk is None:
            return False
        old = chunk.get_block(x & 15, y, z & 15)
        if old == state:
            return False
        position = (x, y, z)
        self.original.setdefault(position, old)
        self.current[position] = state
        chunk.set_block(x & 15, y, z & 15, state)
        self.touched.add(chunk)
        return True

    def changes(self) -> list[tuple[tuple[int, int, int], BlockState, BlockState]]:
        """(position, before, after) for undo; positions set back to their
        original state drop out."""
        return [(pos, self.original[pos], new) for pos, new in self.current.items()
                if self.original[pos] != new]

    def take_touched(self) -> set:
        """Chunks changed since the last call (to save and re-mesh)."""
        touched, self.touched = self.touched, set()
        return touched
