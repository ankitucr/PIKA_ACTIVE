from __future__ import annotations

import ast
import hashlib
import re
from pathlib import PurePosixPath
from typing import Any


_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\\Z")
_EXPECTED_EXCEPTIONS = frozenset({
    "TypeError", "ValueError", "TimeoutError", "ConnectionError",
    "OSError", "KeyboardInterrupt", "AssertionError",
})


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
                    left, right = item.left, item.comparators[0]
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
    """Build pytest source only from bounded structured test data, never raw provider code."""
    if not isinstance(request, dict):
        raise TypeError("request must be an object")
    target, source = request.get("target"), request.get("baseline_source")
    if not isinstance(target, str) or not isinstance(source, str):
        raise ValueError("target and baseline_source are required")
    module = _module_from_target(target)
    rule = request.get("rule_id")
    spec = request.get("test_spec")
    if not isinstance(spec, dict):
        spec = {}

    if rule == "none_comparison_identity_v1":
        finding = request.get("finding") if isinstance(request.get("finding"), dict) else {}
        symbol = request.get("symbol") or finding.get("symbol")
        function, argument = _none_identity_spec(source, symbol if isinstance(symbol, str) else None)
        test_body = (
            "class _AdversarialEquality:\\n"
            "    def __eq__(self, other):\\n"
            "        return True\\n\\n"
            f"def test_{function}_uses_identity_for_none():\\n"
            f"    from {module} import {function}\\n"
            "    value = _AdversarialEquality()\\n"
            f"    assert {function}(value) is False  # argument: {argument}\\n"
        )
    else:
        function = spec.get("function")
        if not isinstance(function, str) or not _NAME.fullmatch(function):
            raise ValueError("test_spec.function must be a Python identifier")
        spec_module = spec.get("module", module)
        if spec_module != module:
            raise ValueError("test_spec.module must match the target module")
        expected_exception = spec.get("expected_exception")
        if expected_exception is not None:
            if expected_exception not in _EXPECTED_EXCEPTIONS:
                raise ValueError("test_spec.expected_exception is not in the allow-list")
            args = spec.get("args", [])
            kwargs = spec.get("kwargs", {})
            if not isinstance(args, list) or not isinstance(kwargs, dict):
                raise ValueError("test_spec args/kwargs must be JSON array/object")
            test_body = (
                "import pytest\\n\\n"
                f"def test_{function}_raises_expected_exception():\\n"
                f"    from {module} import {function}\\n"
                f"    with pytest.raises({expected_exception}):\\n"
                f"        {function}(*{_python_literal(args)}, **{_python_literal(kwargs)})\\n"
            )
        elif isinstance(spec.get("calls"), list):
            calls = spec["calls"]
            if not calls or len(calls) > 20 or any(not isinstance(item, dict) for item in calls):
                raise ValueError("test_spec.calls must contain 1 to 20 call records")
            statements = []
            for item in calls:
                args = item.get("args", [])
                kwargs = item.get("kwargs", {})
                if not isinstance(args, list) or not isinstance(kwargs, dict):
                    raise ValueError("call args/kwargs must be JSON array/object")
                statements.append(f"        {function}(*{_python_literal(args)}, **{_python_literal(kwargs)})")
            expected = _python_literal(spec.get("expected"))
            test_body = (
                f"def test_{function}_reproduces_sequence_contract():\\n"
                f"    from {module} import {function}\\n"
                "    actual = []\\n"
                "    def invoke_calls():\\n"
                + "\\n".join(statements).replace(f"        {function}(", f"        actual.append({function}(", 1)
                + ")\\n"
                + f"    assert actual == {expected}\\n"
            )
        else:
            args = spec.get("args", [])
            kwargs = spec.get("kwargs", {})
            if not isinstance(args, list) or not isinstance(kwargs, dict):
                raise ValueError("test_spec args/kwargs must be JSON array/object")
            rendered_expected = _python_literal(spec.get("expected"))
            test_body = (
                f"def test_{function}_reproduces_expected_behavior():\\n"
                f"    from {module} import {function}\\n"
                f"    actual = {function}(*{_python_literal(args)}, **{_python_literal(kwargs)})\\n"
                f"    assert actual == {rendered_expected}\\n"
            )

    test_source = "from __future__ import annotations\\n\\n" + test_body
    ast.parse(test_source)
    digest = hashlib.sha256(test_source.encode("utf-8")).hexdigest()
    return {
        "test_source": test_source,
        "test_sha256": digest,
        "test_schema": "pika.phase60.reproduction-test.v1",
        "test_spec": spec,
        "test_trust": "UNTRUSTED_STRUCTURED_TEST_PROPOSAL",
        "source_executed": False,
        "synthesis_mode": "native",
        "external_ai_bypassed": True,
    }
