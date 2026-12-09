from __future__ import annotations

import ast
import copy
from pathlib import Path
from typing import Any

from core.native_evolution import _replace_none_comparison
from core.native_repair_generator import NativeRepairCandidateGenerator


class AstTransformError(ValueError):
    """A deterministic AST transformation could not be applied safely."""


class AstTransformCatalog:
    """Allow-listed deterministic Python repairs. No execution or provider calls."""

    RULES = frozenset({
        "none_comparison_identity_v1",
        "mutable_default_argument_v1",
        "strict_isinstance_guard_v1",
        "bare_except_narrowing_v1",
        "bounded_retry_backoff_v1",
        "context_manager_safety_v1",
        "syntax_repair_v1",
        "literal_replacement_v1",
        "evidence_bound_replacement_v1",
    })
    TYPE_NAMES = frozenset({"str", "int", "float", "bool", "bytes", "list", "dict", "tuple", "set"})
    RETRY_EXCEPTIONS = frozenset({"TimeoutError", "ConnectionError", "OSError"})

    def __init__(self, workspace_root: str | Path | None = None) -> None:
        self.repair_generator = NativeRepairCandidateGenerator(
            workspace_root=workspace_root or (Path.cwd() / "workspace")
        )

    @staticmethod
    def _render(tree: ast.AST) -> str:
        ast.fix_missing_locations(tree)
        result = ast.unparse(tree).rstrip() + "\n"
        ast.parse(result)
        return result

    @staticmethod
    def _function(tree: ast.Module, name: str | None) -> ast.FunctionDef | ast.AsyncFunctionDef:
        functions = [
            node for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and (name is None or node.name == name)
        ]
        if len(functions) != 1:
            raise AstTransformError("transformation must resolve exactly one target function")
        if isinstance(functions[0], ast.AsyncFunctionDef):
            raise AstTransformError("async functions are not supported by this transform")
        return functions[0]

    @staticmethod
    def _after_docstring(body: list[ast.stmt]) -> int:
        return 1 if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str) else 0

    def apply(self, source: str, rule_id: str, request: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(source, str) or len(source.encode("utf-8")) > 500_000:
            raise AstTransformError("source must be bounded UTF-8 Python text")
        if rule_id not in self.RULES:
            raise AstTransformError("rule is not in the native AST catalog")
        if rule_id == "none_comparison_identity_v1":
            candidate, count = _replace_none_comparison(source)
            return {"candidate_source": candidate, "edit_count": count, "rule_id": rule_id}

        if rule_id in {"literal_replacement_v1", "evidence_bound_replacement_v1"}:
            spec = request.get("patch_spec")
            if not isinstance(spec, dict):
                raise AstTransformError("patch_spec must be a structured object")
            before = spec.get("before")
            after = spec.get("after")
            if (not isinstance(before, str) or not before or len(before) > 20_000
                    or not isinstance(after, str) or len(after) > 20_000):
                raise AstTransformError("patch_spec before/after must be bounded strings")
            occurrences = source.count(before)
            if occurrences != 1:
                raise AstTransformError(
                    "literal replacement requires exactly one matching baseline occurrence"
                )
            candidate = source.replace(before, after, 1)
            ast.parse(candidate)
            return {"candidate_source": candidate, "edit_count": 1, "rule_id": rule_id}
        if rule_id == "syntax_repair_v1":
            proposed = request.get("proposed_source", source)
            if not isinstance(proposed, str) or len(proposed.encode("utf-8")) > 500_000:
                raise AstTransformError("bounded proposed_source is required for syntax repair")
            try:
                ast.parse(proposed)
                candidate = proposed
            except SyntaxError as exc:
                candidate = self.repair_generator._repair_missing_compound_colon(proposed, exc)
                if candidate is None:
                    repaired = self.repair_generator._repair_missing_closing_delimiter(proposed, exc)
                    if repaired is None:
                        raise AstTransformError("no reviewed syntax repair matched") from exc
                    candidate = repaired[0]
            ast.parse(candidate)
            return {"candidate_source": candidate, "edit_count": 1, "rule_id": rule_id}

        tree = ast.parse(source)
        spec = request.get("transform_spec") or request.get("patch_spec") or {}
        if not isinstance(spec, dict):
            raise AstTransformError("transform_spec must be an object")
        function_name = request.get("symbol") or spec.get("function")

        if rule_id == "mutable_default_argument_v1":
            function = self._function(tree, function_name if isinstance(function_name, str) else None)
            positional = [*function.args.posonlyargs, *function.args.args]
            defaults = function.args.defaults
            start = len(positional) - len(defaults)
            rewritten: list[ast.stmt] = []
            edits = 0
            for offset, default in enumerate(defaults):
                argument = positional[start + offset]
                if isinstance(default, (ast.List, ast.Dict, ast.Set)):
                    initial = copy.deepcopy(default)
                    defaults[offset] = ast.Constant(value=None)
                    rewritten.append(ast.If(
                        test=ast.Compare(left=ast.Name(id=argument.arg, ctx=ast.Load()),
                                         ops=[ast.Is()], comparators=[ast.Constant(value=None)]),
                        body=[ast.Assign(targets=[ast.Name(id=argument.arg, ctx=ast.Store())], value=initial)],
                        orelse=[],
                    ))
                    edits += 1
            for index, default in enumerate(function.args.kw_defaults):
                if isinstance(default, (ast.List, ast.Dict, ast.Set)):
                    argument = function.args.kwonlyargs[index]
                    initial = copy.deepcopy(default)
                    function.args.kw_defaults[index] = ast.Constant(value=None)
                    rewritten.append(ast.If(
                        test=ast.Compare(left=ast.Name(id=argument.arg, ctx=ast.Load()),
                                         ops=[ast.Is()], comparators=[ast.Constant(value=None)]),
                        body=[ast.Assign(targets=[ast.Name(id=argument.arg, ctx=ast.Store())], value=initial)],
                        orelse=[],
                    ))
                    edits += 1
            if edits == 0:
                raise AstTransformError("no mutable literal default found on the target function")
            index = self._after_docstring(function.body)
            function.body[index:index] = rewritten
            return {"candidate_source": self._render(tree), "edit_count": edits, "rule_id": rule_id}

        if rule_id == "strict_isinstance_guard_v1":
            function = self._function(tree, function_name if isinstance(function_name, str) else None)
            guard = request.get("guard_spec") or spec
            argument = guard.get("argument")
            type_name = guard.get("type_name")
            failure = guard.get("failure", "raise_type_error")
            if not isinstance(argument, str) or argument not in {
                item.arg for item in [*function.args.posonlyargs, *function.args.args, *function.args.kwonlyargs]
            }:
                raise AstTransformError("guard_spec.argument must name a target function argument")
            if type_name not in self.TYPE_NAMES:
                raise AstTransformError("guard_spec.type_name is not in the built-in allow-list")
            if failure not in {"raise_type_error", "return_none"}:
                raise AstTransformError("guard_spec.failure must be raise_type_error or return_none")
            already = any(
                isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "isinstance"
                and len(node.args) == 2 and isinstance(node.args[0], ast.Name)
                and node.args[0].id == argument and isinstance(node.args[1], ast.Name)
                and node.args[1].id == type_name
                for node in ast.walk(function)
            )
            if already:
                raise AstTransformError("equivalent isinstance guard already exists")
            invalid_body: list[ast.stmt]
            if failure == "return_none":
                invalid_body = [ast.Return(value=ast.Constant(value=None))]
            else:
                invalid_body = [ast.Raise(
                    exc=ast.Call(func=ast.Name(id="TypeError", ctx=ast.Load()),
                                 args=[ast.Constant(value=f"{argument} must be {type_name}")], keywords=[]),
                    cause=None,
                )]
            guard_node = ast.If(
                test=ast.UnaryOp(op=ast.Not(), operand=ast.Call(
                    func=ast.Name(id="isinstance", ctx=ast.Load()),
                    args=[ast.Name(id=argument, ctx=ast.Load()), ast.Name(id=type_name, ctx=ast.Load())],
                    keywords=[],
                )),
                body=invalid_body,
                orelse=[],
            )
            function.body.insert(self._after_docstring(function.body), guard_node)
            return {"candidate_source": self._render(tree), "edit_count": 1, "rule_id": rule_id}

        if rule_id == "bare_except_narrowing_v1":
            class NarrowBareExcept(ast.NodeTransformer):
                def __init__(self, target: str | None) -> None:
                    self.target = target
                    self.in_target = target is None
                    self.edits = 0

                def visit_FunctionDef(self, node: ast.FunctionDef):
                    previous = self.in_target
                    if self.target is None or node.name == self.target:
                        self.in_target = True
                    node = self.generic_visit(node)
                    self.in_target = previous
                    return node

                def visit_ExceptHandler(self, node: ast.ExceptHandler):
                    if self.in_target and node.type is None:
                        node.type = ast.Name(id="Exception", ctx=ast.Load())
                        self.edits += 1
                    return self.generic_visit(node)

            transformer = NarrowBareExcept(function_name if isinstance(function_name, str) else None)
            tree = transformer.visit(tree)
            if transformer.edits == 0:
                raise AstTransformError("no bare except handler found in the selected scope")
            return {"candidate_source": self._render(tree), "edit_count": transformer.edits, "rule_id": rule_id}

        if rule_id == "bounded_retry_backoff_v1":
            function = self._function(tree, function_name if isinstance(function_name, str) else None)
            retry = request.get("retry_spec") or spec
            attempts = retry.get("max_attempts", 3)
            delay_ms = retry.get("base_delay_ms", 1)
            exceptions = retry.get("exceptions", ["TimeoutError", "ConnectionError"])
            if isinstance(attempts, bool) or not isinstance(attempts, int) or not 2 <= attempts <= 5:
                raise AstTransformError("retry max_attempts must be from 2 through 5")
            if isinstance(delay_ms, bool) or not isinstance(delay_ms, int) or not 0 <= delay_ms <= 100:
                raise AstTransformError("retry base_delay_ms must be from 0 through 100")
            if not isinstance(exceptions, list) or not exceptions or any(x not in self.RETRY_EXCEPTIONS for x in exceptions):
                raise AstTransformError("retry exceptions must use the reviewed allow-list")
            body_index = self._after_docstring(function.body)
            if len(function.body) != body_index + 1 or not isinstance(function.body[body_index], ast.Return) or not isinstance(function.body[body_index].value, ast.Call):
                raise AstTransformError("retry transform requires one direct return-call statement")
            call = copy.deepcopy(function.body[body_index].value)
            attempt_name = "_pika_retry_attempt"
            except_type: ast.expr = ast.Name(id=exceptions[0], ctx=ast.Load()) if len(exceptions) == 1 else ast.Tuple(
                elts=[ast.Name(id=x, ctx=ast.Load()) for x in exceptions], ctx=ast.Load()
            )
            delay = ast.BinOp(
                left=ast.Constant(value=delay_ms / 1000.0),
                op=ast.Mult(),
                right=ast.BinOp(left=ast.Constant(value=2), op=ast.Pow(), right=ast.Name(id=attempt_name, ctx=ast.Load())),
            )
            retry_handler = ast.ExceptHandler(
                type=except_type,
                name=None,
                body=[
                    ast.If(
                        test=ast.Compare(left=ast.Name(id=attempt_name, ctx=ast.Load()),
                                         ops=[ast.GtE()], comparators=[ast.Constant(value=attempts - 1)]),
                        body=[ast.Raise(exc=None, cause=None)],
                        orelse=[ast.Expr(value=ast.Call(
                            func=ast.Attribute(value=ast.Name(id="time", ctx=ast.Load()), attr="sleep", ctx=ast.Load()),
                            args=[delay], keywords=[],
                        ))],
                    )
                ],
            )
            loop = ast.For(
                target=ast.Name(id=attempt_name, ctx=ast.Store()),
                iter=ast.Call(func=ast.Name(id="range", ctx=ast.Load()), args=[ast.Constant(value=attempts)], keywords=[]),
                body=[ast.Try(body=[ast.Return(value=call)], handlers=[retry_handler], orelse=[], finalbody=[])],
                orelse=[],
            )
            function.body[body_index:body_index + 1] = [loop]
            if not any(
                (isinstance(node, ast.Import) and any(alias.name == "time" for alias in node.names))
                or (isinstance(node, ast.ImportFrom) and node.module == "time")
                for node in tree.body
            ):
                insertion = 1 if (
                    tree.body and isinstance(tree.body[0], ast.Expr)
                    and isinstance(tree.body[0].value, ast.Constant)
                    and isinstance(tree.body[0].value.value, str)
                ) else 0
                while (
                    insertion < len(tree.body)
                    and isinstance(tree.body[insertion], ast.ImportFrom)
                    and tree.body[insertion].module == "__future__"
                ):
                    insertion += 1
                tree.body.insert(insertion, ast.Import(names=[ast.alias(name="time")]))
            return {"candidate_source": self._render(tree), "edit_count": 1, "rule_id": rule_id}

        if rule_id == "context_manager_safety_v1":
            function = self._function(tree, function_name if isinstance(function_name, str) else None)
            index = self._after_docstring(function.body)
            if index >= len(function.body) or not isinstance(function.body[index], ast.Assign):
                raise AstTransformError("context-manager transform requires an initial handle assignment")
            assignment = function.body[index]
            if len(assignment.targets) != 1 or not isinstance(assignment.targets[0], ast.Name):
                raise AstTransformError("context-manager target must be a single handle name")
            if not isinstance(assignment.value, ast.Call):
                raise AstTransformError("context-manager assignment must call open()")
            call_name = (
                assignment.value.func.id if isinstance(assignment.value.func, ast.Name)
                else assignment.value.func.attr if isinstance(assignment.value.func, ast.Attribute)
                else ""
            )
            if call_name != "open" or index + 1 >= len(function.body):
                raise AstTransformError("context-manager transform requires open() and a non-empty body")
            handle = copy.deepcopy(assignment.targets[0])
            context = ast.With(
                items=[ast.withitem(context_expr=copy.deepcopy(assignment.value), optional_vars=handle)],
                body=function.body[index + 1:],
                type_comment=None,
            )
            function.body[index:] = [context]
            return {"candidate_source": self._render(tree), "edit_count": 1, "rule_id": rule_id}

        raise AstTransformError("no transform matched")
