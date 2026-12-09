from __future__ import annotations

import ast
import hashlib
import json
import re
from pathlib import PurePosixPath
from typing import Any


_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


def _python_literal(value: Any, *, depth: int = 0) -> str:
    if depth > 8:
        raise ValueError("test_spec nesting exceeds limit")
    if value is None or isinstance(value, (bool, int, float, str)):
        if isinstance(value, str) and len(value) > 2000:
            raise ValueError("test_spec string too long")
        return repr(value)
    if isinstance(value, list) and len(value) <= 50:
        return "[" + ", ".join(_python_literal(v, depth=depth + 1) for v in value) + "]"
    if isinstance(value, dict) and len(value) <= 50:
        if any(not isinstance(k, str) or len(k) > 100 for k in value):
            raise ValueError("test_spec dictionary keys must be bounded strings")
        return "{" + ", ".join(
            _python_literal(k, depth=depth + 1) + ": " + _python_literal(v, depth=depth + 1)
            for k, v in sorted(value.items())
        ) + "}"
    raise ValueError("test_spec values must be JSON-compatible primitives")


def _module_from_target(target: str) -> str:
    path = PurePosixPath(target)
    if (path.is_absolute() or path.suffix != ".py"
            or any(part in {"", ".", ".."} or part.startswith(".") for part in path.parts)
            or path.name == "__init__.py"):
        raise ValueError("target must be a clean importable relative Python module path")
    module = ".".join(path.with_suffix("").parts)
    if not all(_NAME.fullmatch(part) for part in module.split(".")):
        raise ValueError("target path is not a valid Python module")
    return module


def _none_identity_spec(source: str, preferred_symbol: str | None) -> tuple[str, str]:
    tree = ast.parse(source)
    functions = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for item in ast.walk(node):
                if isinstance(item, ast.Compare) and len(item.ops) == 1 and len(item.comparators) == 1:
                    left = item.left
                    right = item.comparators[0]
                    if (isinstance(left, ast.Name) and isinstance(right, ast.Constant)
                            and right.value is None and isinstance(item.ops[0], ast.Eq)):
                        functions.append((node, left.id))
    if preferred_symbol:
        functions = [entry for entry in functions if entry[0].name == preferred_symbol]
    if len(functions) != 1:
        raise ValueError("none-comparison reproduction needs one unambiguous function")
    function, argument = functions[0]
    positional = [*function.args.posonlyargs, *function.args.args]
    if len(positional) != 1 or positional[0].arg != argument or function.args.defaults:
        raise ValueError("none-comparison reproduction requires one required positional argument")
    return function.name, argument


def build_reproduction_test(request: dict[str, Any]) -> dict[str, Any]:
    """Build a pytest source file only from bounded structured data."""
    if not isinstance(request, dict):
        raise TypeError("request must be an object")
    target = request.get("target")
    source = request.get("baseline_source")
    if not isinstance(target, str) or not isinstance(source, str):
        raise ValueError("target and baseline_source are required")
    module = _module_from_target(target)
    rule = request.get("rule_id")
    spec = request.get("test_spec")
    if not isinstance(spec, dict):
        spec = {}

    if rule == "none_comparison_identity_v1":
        symbol = request.get("symbol") or (request.get("finding") or {}).get("symbol")
        function, argument = _none_identity_spec(source, symbol if isinstance(symbol, str) else None)
        test_body = (
            "class _AdversarialEquality:\n"
            "    def __eq__(self, other):\n"
            "        return True\n\n"
            f"def test_{function}_uses_identity_for_none():\n"
            f"    from {module} import {function}\n"
            "    value = _AdversarialEquality()\n"
            f"    assert {function}(value) is False  # argument: {argument}\n"
        )
    else:
        function = spec.get("function")
        if not isinstance(function, str) or not _NAME.fullmatch(function):
            raise ValueError("test_spec.function must be a Python identifier")
        spec_module = spec.get("module", module)
        if spec_module != module:
            raise ValueError("test_spec.module must match the target module")
        args = spec.get("args", [])
        kwargs = spec.get("kwargs", {})
        if not isinstance(args, list) or not isinstance(kwargs, dict):
            raise ValueError("test_spec args/kwargs must be JSON array/object")
        expected = spec.get("expected")
        rendered_args = _python_literal(args)
        rendered_kwargs = _python_literal(kwargs)
        rendered_expected = _python_literal(expected)
        test_body = (
            f"def test_{function}_reproduces_expected_behavior():\n"
            f"    from {module} import {function}\n"
            f"    actual = {function}(*{rendered_args}, **{rendered_kwargs})\n"
            f"    assert actual == {rendered_expected}\n"
        )

    test_source = "from __future__ import annotations\n\n" + test_body
    ast.parse(test_source)
    digest = hashlib.sha256(test_source.encode("utf-8")).hexdigest()
    return {
        "test_source": test_source,
        "test_sha256": digest,
        "test_schema": "pika.phase60.reproduction-test.v1",
        "test_trust": "UNTRUSTED_STRUCTURED_TEST_PROPOSAL",
        "source_executed": False,
    }
