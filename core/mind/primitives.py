"""PIKA's own innate operations, plus safe harvesting from learned source."""
from __future__ import annotations

import ast
import builtins
import hashlib
from pathlib import Path

# name -> one-argument expression over x. These are innate and fully trusted.
_INNATE = {
    "lower": "x.lower()", "upper": "x.upper()", "strip": "x.strip()",
    "title": "x.title()", "split_words": "x.split()", "split_lines": "x.splitlines()",
    "split_commas": "[p.strip() for p in x.split(',')]", "join_space": "' '.join(x)",
    "join_underscore": "'_'.join(x)", "join_dash": "'-'.join(x)", "join_empty": "''.join(x)",
    "reverse": "x[::-1]", "first": "x[0]", "last": "x[-1]", "rest": "x[1:]",
    "length": "len(x)", "total": "sum(x)", "maximum": "max(x)", "minimum": "min(x)",
    "ascending": "sorted(x)", "descending": "sorted(x, reverse=True)",
    "unique": "list(dict.fromkeys(x))", "evens": "[n for n in x if n % 2 == 0]",
    "odds": "[n for n in x if n % 2 == 1]", "positives": "[n for n in x if n > 0]",
    "square_each": "[n * n for n in x]", "to_ints": "[int(v) for v in x]",
    "to_strings": "[str(v) for v in x]", "lower_each": "[v.lower() for v in x]",
    "capitalize_each": "[v.capitalize() for v in x]", "initials": "[v[0] for v in x]",
    "double": "x * 2", "increment": "x + 1", "negate": "-x", "absolute": "abs(x)",
    "to_int": "int(x)", "to_string": "str(x)", "keys": "list(x.keys())",
    "values": "list(x.values())", "flatten": "[v for row in x for v in row]",
}

SAFE_BUILTINS = frozenset("""abs all any bin bool chr dict divmod enumerate filter float
format frozenset hex int isinstance iter len list map max min next oct ord pow range repr
reversed round set slice sorted str sum tuple zip ValueError TypeError KeyError
IndexError ZeroDivisionError Exception""".split())


def innate() -> list[dict]:
    return [
        {"name": name, "source": f"def {name}(x):\n    return {expr}\n",
         "trusted": True, "origin": "innate"}
        for name, expr in _INNATE.items()
    ]


def is_self_contained(node: ast.FunctionDef) -> bool:
    """True for a small one- or two-argument function that needs nothing but safe builtins.

    This is a relevance filter, not a security boundary: harvested code is
    still only ever executed inside the Docker sandbox.
    """
    args = node.args
    if (node.decorator_list or args.vararg or args.kwarg or args.kwonlyargs
            or len(args.posonlyargs + args.args) - len(args.defaults) not in (1, 2)):
        return False
    if any(not isinstance(d, ast.Constant) for d in args.defaults):
        return False
    bound = {a.arg for a in args.posonlyargs + args.args}
    bound |= {n.id for n in ast.walk(node) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
    returns = False
    for child in ast.walk(node):
        if isinstance(child, (ast.Import, ast.ImportFrom, ast.Global, ast.Nonlocal, ast.While,
                              ast.AsyncFunctionDef, ast.ClassDef, ast.Yield, ast.YieldFrom,
                              ast.Await, ast.With)):
            return False
        if isinstance(child, ast.FunctionDef) and child is not node:
            return False
        if isinstance(child, ast.Attribute) and child.attr.startswith("_"):
            return False
        if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Load):
            if child.id not in bound and child.id not in SAFE_BUILTINS:
                return False
        returns = returns or (isinstance(child, ast.Return) and child.value is not None)
    return returns


def harvest(corpus: Path, words: set[str], limit: int = 60) -> list[dict]:
    """Pick reusable functions from learned repositories, most relevant first."""
    found: dict[str, tuple[int, str, dict]] = {}
    for path in sorted(Path(corpus).rglob("*.py"))[:3000]:
        if path.is_symlink() or path.stat().st_size > 180_000:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, SyntaxError, ValueError, RecursionError):
            continue
        for node in tree.body:
            if not isinstance(node, ast.FunctionDef) or not is_self_contained(node):
                continue
            node.returns = None
            for arg in node.args.posonlyargs + node.args.args:
                arg.annotation = None
            source = ast.unparse(node) + "\n"
            if len(source) > 2000:
                continue
            digest = hashlib.sha256(source.encode()).hexdigest()
            text = f"{node.name} {ast.get_docstring(node) or ''}".lower()
            score = sum(word in text for word in words)
            found[digest] = (-score, digest, {
                "name": node.name, "source": source, "trusted": False,
                "arity": len(node.args.posonlyargs + node.args.args) - len(node.args.defaults),
                "origin": path.relative_to(corpus).as_posix(),
            })
    return [item for _, _, item in sorted(found.values(), key=lambda v: v[:2])[:limit]]


assert all(hasattr(builtins, name) for name in SAFE_BUILTINS)
