"""Library learning: step pairs shared by approved skills become single blocks."""
from __future__ import annotations

import hashlib

from .operators import block


def _digest(*parts: dict) -> str:
    return hashlib.sha256("\x00".join(p["source"] for p in parts).encode()).hexdigest()[:8]


def learn_library(skills: dict[str, dict], *, min_uses: int = 2) -> list[dict]:
    """Return composed blocks for adjacent steps used by at least min_uses skills.

    Only trusted steps are composed, so a library block never carries third
    party code onto the host.
    """
    uses: dict[str, set[str]] = {}
    pairs: dict[str, tuple[dict, dict]] = {}
    for name, skill in skills.items():
        parts = skill.get("parts") or []
        for first, second in zip(parts, parts[1:]):
            if first["trusted"] and second["trusted"]:
                key = _digest(first, second)
                uses.setdefault(key, set()).add(name)
                pairs[key] = (first, second)
    return [
        block(f"lib_{key}", "return f1(f0(x))", inner=list(pairs[key]), origin="library")
        for key, names in sorted(uses.items(), key=lambda kv: (-len(kv[1]), kv[0]))
        if len(names) >= min_uses
    ]
