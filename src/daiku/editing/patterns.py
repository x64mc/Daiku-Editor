"""WorldEdit-style block patterns and masks.

Pattern (what to place), e.g. ``50%stone,30%andesite,20%gravel``:
    comma-separated entries ``[weight%]block[props]``. An entry without a
    percentage weighs 1, so ``stone,dirt`` is an even mix. Weights need not add
    up to 100. ``oak_log[axis=x]`` sets block properties.

Mask (which blocks an operation may change), e.g. ``grass_block,dirt``:
    comma-separated blocks match any of them; ``!`` in front negates one
    entry (``!air`` = any non-air block); entries separated by spaces must all
    match (``!air !water``). ``#existing`` is any non-air block, ``#solid`` any
    block that is not air or a fluid. A block given without properties
    matches every state of it; ``oak_log[axis=y]`` matches only that state.
    ``*`` stands for any part of a name: ``*_wool`` is every colour of wool,
    ``*_planks`` every kind of planks.

Block names may omit the ``minecraft:`` namespace.
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass
from typing import Callable, Iterable

from daiku.world.chunk import BlockState


AIR_NAMES = frozenset({"minecraft:air", "minecraft:cave_air", "minecraft:void_air"})
FLUID_NAMES = frozenset({"minecraft:water", "minecraft:lava", "minecraft:bubble_column"})


class PatternError(ValueError):
    """The text is not a valid pattern or mask; the message says why."""


_ENTRY = re.compile(r"^(?:(?P<weight>\d+(?:\.\d+)?)%)?(?P<name>[a-z0-9_:./*-]+)(?:\[(?P<props>[^\]]*)\])?$")


def _split_top_level(text: str, separator: str) -> list[str]:
    """Split on separator outside [...] (properties contain commas)."""
    parts, depth, current = [], 0, []
    for char in text:
        if char == "[":
            depth += 1
        elif char == "]":
            depth = max(0, depth - 1)
        if char == separator and depth == 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(char)
    parts.append("".join(current))
    return parts


def _block(name: str, props: str | None, known_blocks: Iterable[str] | None) -> BlockState:
    if "*" in name:
        raise PatternError(f"'{name}': * works in masks and Find lists, not in blocks to place")
    full = name if ":" in name else f"minecraft:{name}"
    if known_blocks is not None and full not in known_blocks:
        raise PatternError(f"Unknown block: {name}")
    properties = ()
    if props:
        pairs = []
        for item in props.split(","):
            key, sep, value = item.strip().partition("=")
            if not sep or not key or not value:
                raise PatternError(f"Bad property '{item.strip()}' in {name}[{props}]")
            pairs.append((key.strip(), value.strip()))
        properties = tuple(sorted(pairs))
    return BlockState(full, properties)


@dataclass(frozen=True)
class Pattern:
    states: tuple[BlockState, ...]
    weights: tuple[float, ...]

    def pick(self, rng: random.Random) -> BlockState:
        if len(self.states) == 1:
            return self.states[0]
        return rng.choices(self.states, weights=self.weights)[0]

    def describe(self) -> str:
        total = sum(self.weights)
        return ", ".join(f"{weight / total:.0%} {state.name.partition(':')[2]}"
                         for state, weight in zip(self.states, self.weights))


def parse_pattern(text: str, known_blocks: Iterable[str] | None = None) -> Pattern:
    text = text.strip().lower()
    if not text:
        raise PatternError("The pattern is empty")
    known = set(known_blocks) if known_blocks is not None else None
    states, weights = [], []
    for raw in _split_top_level(text, ","):
        entry = raw.strip()
        match = _ENTRY.match(entry)
        if not match:
            raise PatternError(f"Cannot read '{entry}' (use e.g. 50%stone)")
        weight = float(match.group("weight")) if match.group("weight") else 1.0
        if weight <= 0:
            raise PatternError(f"'{entry}' has no weight")
        states.append(_block(match.group("name"), match.group("props"), known))
        weights.append(weight)
    return Pattern(tuple(states), tuple(weights))


Mask = Callable[[BlockState], bool]


def _state_matcher(state: BlockState) -> Mask:
    if not state.properties:
        return lambda block: block.name == state.name
    wanted = dict(state.properties)
    return lambda block: (block.name == state.name
                          and all(dict(block.properties).get(k) == v for k, v in wanted.items()))


def parse_mask(text: str, known_blocks: Iterable[str] | None = None) -> Mask | None:
    """None for an empty mask: every block matches."""
    text = text.strip().lower()
    if not text:
        return None
    known = set(known_blocks) if known_blocks is not None else None
    groups = []
    for group in _split_top_level(text, " "):
        group = group.strip()
        if not group:
            continue
        alternatives = []
        for raw in _split_top_level(group, ","):
            entry = raw.strip()
            negate = entry.startswith("!")
            entry = entry.lstrip("!")
            if entry == "#existing":
                test = lambda block: block.name not in AIR_NAMES
            elif entry == "#solid":
                test = lambda block: block.name not in AIR_NAMES and block.name not in FLUID_NAMES
            else:
                match = _ENTRY.match(entry)
                if not match or match.group("weight"):
                    raise PatternError(f"Cannot read mask entry '{raw.strip()}'")
                if "*" in match.group("name"):
                    # A family: *_wool is every colour of wool, *_planks every planks.
                    from daiku.editing.families import glob_matcher
                    test = glob_matcher(match.group("name"))
                    if known is not None and not any(test(BlockState(n)) for n in known):
                        raise PatternError(f"No block matches {match.group('name')}")
                else:
                    test = _state_matcher(_block(match.group("name"), match.group("props"), known))
            alternatives.append((lambda t: (lambda b: not t(b)))(test) if negate else test)
        groups.append((lambda alts: (lambda b: any(t(b) for t in alts)))(alternatives))
    if not groups:
        return None
    return lambda block: all(g(block) for g in groups)
