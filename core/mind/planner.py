"""Planner: split a structured goal into independent sub-goals and recombine.

If every expected output is a dict with the same keys, or a list of the same
length, each field is solved separately and the answers are reassembled.
"""
from __future__ import annotations

from typing import Callable

from .operators import block


def split_goal(examples: list) -> tuple[str, list, list[list]] | None:
    outputs = [e[1] for e in examples]
    if all(isinstance(o, dict) for o in outputs):
        keys = list(outputs[0])
        if not 2 <= len(keys) <= 6 or any(set(o) != set(keys) for o in outputs):
            return None
        kind = "dict"
    elif all(isinstance(o, list) for o in outputs):
        size = len(outputs[0])
        if not 2 <= size <= 6 or any(len(o) != size for o in outputs):
            return None
        keys, kind = list(range(size)), "list"
    else:
        return None
    return kind, keys, [[[a, b[key]] for a, b in examples] for key in keys]


def plan(examples: list, solve: Callable[[list], list | None]) -> list[dict] | None:
    """Return one composed block solving all sub-goals, or None."""
    split = split_goal(examples)
    if split is None:
        return None
    kind, keys, subgoals = split
    parts: list[dict] = []
    calls: list[str] = []
    for subgoal in subgoals:
        steps = solve(subgoal)
        if steps is None:
            return None
        expression = "copy.deepcopy(x)"
        for step in steps:
            expression = f"f{len(parts)}({expression})"
            parts.append(step)
        calls.append(expression)
    if kind == "dict":
        result = "{" + ", ".join(f"{k!r}: {c}" for k, c in zip(keys, calls)) + "}"
    else:
        result = "[" + ", ".join(calls) + "]"
    return [block("planned", f"import copy\nreturn {result}", inner=parts, origin="planner")]
