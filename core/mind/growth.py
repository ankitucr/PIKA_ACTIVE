"""Learning from real experience, and curiosity about weak spots."""
from __future__ import annotations

from .brain import reliability
from .dream import _loaded, family, guided_search
from .operators import expand
from .primitives import innate


def experience(skills: dict[str, dict]) -> list[tuple[list, set[str]]]:
    """Training pairs from approved skills the owner has not marked unreliable."""
    return [
        (skill["examples"], {family(p["name"]) for p in skill["parts"]})
        for skill in skills.values()
        if skill.get("parts") and reliability(skill) >= 0.5
    ]


def weak_spots(guide, tasks: list[tuple[list, list[str]]], *, budget: float) -> dict[str, float]:
    """Practise on known-answer tasks; weight the blocks of the failed ones."""
    tried: dict[str, int] = {}
    failed: dict[str, int] = {}
    for examples, names in tasks:
        solved = guided_search(examples, expand(innate(), examples), guide, budget=budget) is not None
        for name in {family(n) for n in names}:
            tried[name] = tried.get(name, 0) + 1
            failed[name] = failed.get(name, 0) + (not solved)
    return {name: round(1 + 2 * failed[name] / tried[name], 3) for name in tried if failed[name]}
