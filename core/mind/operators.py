"""Derived building blocks: constants, two inputs, map, filter and if/else.

Every block is an ordinary one-argument function with standalone source, so the
search and the generated tool need nothing special to use it.
"""
from __future__ import annotations

import json
from typing import Any

_PREDICATES = {
    "is_even": "x % 2 == 0", "is_odd": "x % 2 == 1", "is_positive": "x > 0",
    "is_negative": "x < 0", "is_empty": "len(x) == 0", "is_digit": "x.isdigit()",
    "is_upper": "x.isupper()", "is_palindrome": "x == x[::-1]",
    "is_text": "isinstance(x, str)", "is_list": "isinstance(x, list)",
}

# Two inputs arrive as x == [a, b].
_PAIR = {
    "add": "a + b", "subtract": "a - b", "multiply": "a * b", "divide": "a / b",
    "floor_divide": "a // b", "remainder": "a % b", "power": "a ** b if abs(b) < 20 else None",
    "larger": "max(a, b)", "smaller": "min(a, b)", "percent_of": "a * b / 100",
    "contains": "b in a", "split_by": "a.split(b)", "join_with": "b.join(a)",
    "join_space_pair": "a + ' ' + b", "take": "a[:b]", "drop": "a[b:]",
    "count_of": "a.count(b)", "common": "[v for v in a if v in b]",
    "difference": "[v for v in a if v not in b]", "lookup": "a[b]", "equals": "a == b",
}


def block(name: str, body: str, *, trusted: bool = True, origin: str = "innate",
          predicate: bool = False, inner: list[dict] | None = None) -> dict:
    """Build a block; inner sources are nested so names never clash."""
    lines = [f"def {name}(x):"]
    for number, part in enumerate(inner or []):
        lines.append(f"    def _make{number}():")
        lines += [f"        {row}" for row in part["source"].rstrip().splitlines()]
        lines.append(f"        return {part['name']}")
        lines.append(f"    f{number} = _make{number}()")
    lines += [f"    {row}" for row in body.splitlines()]
    return {
        "name": name, "source": "\n".join(lines) + "\n", "origin": origin,
        "trusted": trusted and all(p["trusted"] for p in inner or []), "predicate": predicate,
    }


def constants(examples: list) -> tuple[list[int], list[str]]:
    """Guess useful constants from the examples themselves."""
    numbers = {1, 2, 3, 5, 10, 100}
    texts: set[str] = set()

    def walk(value: Any) -> None:
        if isinstance(value, bool):
            return
        if isinstance(value, int) and abs(value) <= 10_000:
            numbers.add(value)
        elif isinstance(value, str):
            if len(value) <= 12:
                texts.add(value)
            texts.update(c for c in value if not c.isalnum())
        elif isinstance(value, list):
            for item in value[:20]:
                walk(item)
        elif isinstance(value, dict):
            for key, item in list(value.items())[:20]:
                texts.add(str(key))
                walk(item)

    walk(examples)
    return sorted(numbers, key=abs)[:12], sorted(texts, key=lambda t: (len(t), t))[:10]


def parameterized(examples: list) -> list[dict]:
    numbers, texts = constants(examples)
    blocks = []
    for index, number in enumerate(numbers):
        value = f"({number!r})"
        blocks += [
            block(f"add_{index}", f"return x + {value}"),
            block(f"times_{index}", f"return x * {value}"),
            block(f"over_{index}", f"return x > {value}", predicate=True),
            block(f"under_{index}", f"return x < {value}", predicate=True),
        ]
        if number:
            blocks += [block(f"divide_{index}", f"return x / {value}"),
                       block(f"floor_{index}", f"return x // {value}")]
    for rate in (5, 10, 12, 18, 28):  # common GST and discount rates
        blocks += [
            block(f"plus_{rate}_percent", f"return round(x * {100 + rate} / 100, 2)"),
            block(f"minus_{rate}_percent", f"return round(x * {100 - rate} / 100, 2)"),
            block(f"take_{rate}_percent", f"return round(x * {rate} / 100, 2)"),
        ]
    for index, text in enumerate(texts):
        value = json.dumps(text)
        blocks += [
            block(f"split_at_{index}", f"return x.split({value})"),
            block(f"join_at_{index}", f"return {value}.join(x)"),
            block(f"remove_{index}", f"return x.replace({value}, '')"),
            block(f"field_{index}", f"return x[{value}]"),
            block(f"each_field_{index}", f"return [v[{value}] for v in x]"),
            block(f"starts_{index}", f"return x.startswith({value})", predicate=True),
            block(f"ends_{index}", f"return x.endswith({value})", predicate=True),
            block(f"has_{index}", f"return {value} in x", predicate=True),
        ]
    return blocks


def expand(base: list[dict], examples: list) -> list[dict]:
    """Base blocks plus predicates, pair operations, constants, map and filter."""
    predicates = [block(n, f"return {e}", predicate=True) for n, e in _PREDICATES.items()]
    pairs = [block(n, f"a, b = x\nreturn {e}") for n, e in _PAIR.items()]
    special = parameterized(examples)
    tests = predicates + [b for b in special if b["predicate"]]

    mappable = [b for b in base if b["trusted"]] + [b for b in special if not b["predicate"]]
    mapped = [
        block(f"map_{b['name']}", "return [f0(v) for v in x]", inner=[b]) for b in mappable
    ]
    filtered = [
        block(f"{verb}_{p['name']}", f"return [v for v in x if {negate}f0(v)]", inner=[p])
        for p in tests for verb, negate in (("keep", ""), ("drop", "not "))
    ]
    counted = [
        block(f"count_{p['name']}", "return sum(1 for v in x if f0(v))", inner=[p]) for p in tests
    ]
    # Harvested two-argument functions read their inputs from a pair.
    harvested = [
        block(b["name"], "return f0(*x)", inner=[b], origin=b["origin"]) if b.get("arity") == 2 else b
        for b in base if not b["trusted"]
    ]
    trusted = [b for b in base if b["trusted"]]
    return trusted + pairs + special + predicates + filtered + mapped + counted + harvested
