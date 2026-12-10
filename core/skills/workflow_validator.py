from __future__ import annotations

import ast
import hashlib
from typing import Any


_ALLOWED_NODES = (
    ast.Module, ast.FunctionDef, ast.arguments, ast.arg, ast.If, ast.UnaryOp,
    ast.Not, ast.Call, ast.Name, ast.Load, ast.Store, ast.Raise, ast.Assign,
    ast.Subscript, ast.Constant, ast.Attribute, ast.Return, ast.Dict, ast.List,
    ast.Tuple, ast.keyword, ast.expr_context,
)


def validate_ast(source: str) -> dict[str, Any]:
    try:
        tree = ast.parse(source, filename="compiled_workflow_skill.py")
    except (SyntaxError, ValueError) as exc:
        return {"valid": False, "error": f"syntax:{type(exc).__name__}"}
    if len(tree.body) != 1 or not isinstance(tree.body[0], ast.FunctionDef) or tree.body[0].name != "run":
        return {"valid": False, "error": "only_one_run_function_is_allowed"}
    function = tree.body[0]
    if function.decorator_list or len(function.args.args) != 1 or function.args.args[0].arg != "payload":
        return {"valid": False, "error": "unexpected_function_signature"}
    for node in ast.walk(tree):
        if not isinstance(node, _ALLOWED_NODES):
            return {"valid": False, "error": f"forbidden_ast_node:{type(node).__name__}"}
        if isinstance(node, ast.Name) and node.id not in {
            "run", "payload", "result", "dict", "isinstance", "TypeError"
        }:
            return {"valid": False, "error": f"forbidden_name:{node.id}"}
        if isinstance(node, ast.Attribute) and not (
            isinstance(node.value, ast.Name)
            and node.value.id == "payload"
            and node.attr == "get"
        ):
            return {"valid": False, "error": "forbidden_attribute_access"}
        if isinstance(node, ast.Call):
            allowed = (
                isinstance(node.func, ast.Name) and node.func.id in {"isinstance", "TypeError"}
            ) or (
                isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "payload"
                and node.func.attr == "get"
            )
            if not allowed or node.keywords:
                return {"valid": False, "error": "forbidden_call"}
    return {
        "valid": True,
        "sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
        "top_level_nodes": len(tree.body),
        "policy": "PURE_DATA_TRANSFORM_ONLY",
    }


class WorkflowValidator:
    def __init__(self, tool_factory: Any):
        self.tool_factory = tool_factory

    @staticmethod
    def _run_source(source: str, payload: dict[str, Any]) -> Any:
        tree = ast.parse(source, filename="compiled_workflow_skill.py")
        code = compile(tree, "compiled_workflow_skill.py", "exec")
        safe_builtins = {
            "dict": dict,
            "isinstance": isinstance,
            "TypeError": TypeError,
        }
        namespace: dict[str, Any] = {"__builtins__": safe_builtins}
        exec(code, namespace, namespace)
        return namespace["run"](payload)

    def validate(self, skill: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(skill, dict):
            raise TypeError("skill must be a dictionary")
        source = skill.get("source")
        name = skill.get("name")
        if not isinstance(source, str) or not isinstance(name, str):
            return {"valid": False, "error": "missing_skill_source_or_name"}
        digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
        if digest != skill.get("source_sha256"):
            return {"valid": False, "error": "source_hash_mismatch"}
        ast_result = validate_ast(source)
        if not ast_result.get("valid"):
            return {"valid": False, "error": ast_result.get("error")}
        proposal = self.tool_factory.propose(
            name,
            source,
            permissions=skill.get("permissions", []),
        )
        if proposal.get("success") is not True:
            return {"valid": False, "error": proposal.get("error", "tool_factory_rejected")}
        permission = self.tool_factory.verify_permission_manifest(name, digest)
        if permission.get("valid") is not True:
            return {"valid": False, "error": "permission_manifest_invalid"}
        manifest = skill.get("permission_manifest")
        if not isinstance(manifest, dict):
            return {"valid": False, "error": "permission_manifest_missing"}
        requested = skill.get("permissions", [])
        if (
            manifest.get("schema") != "pika.workflow_skill.permission_manifest.v1"
            or manifest.get("requested_permissions") != requested
            or manifest.get("granted_permissions") != []
            or manifest.get("policy") != "DEFAULT_DENY"
            or manifest.get("execution_allowed") is not False
            or manifest.get("promotion_allowed") is not False
        ):
            return {"valid": False, "error": "permission_manifest_contract_mismatch"}
        replay_cases = skill.get("replay_cases", [])
        if not isinstance(replay_cases, list) or not 1 <= len(replay_cases) <= 100:
            return {"valid": False, "error": "deterministic_replay_cases_required"}
        replayed = 0
        try:
            for case in replay_cases:
                if not isinstance(case, dict) or not isinstance(case.get("input"), dict):
                    return {"valid": False, "error": "malformed_replay_case"}
                first = self._run_source(source, dict(case["input"]))
                second = self._run_source(source, dict(case["input"]))
                if first != second:
                    return {"valid": False, "error": "non_deterministic_replay"}
                if "expected" in case and first != case["expected"]:
                    return {"valid": False, "error": "replay_expectation_mismatch"}
                replayed += 1
        except Exception as exc:
            return {"valid": False, "error": f"replay_failed:{type(exc).__name__}"}
        return {
            "valid": True,
            "source_sha256": digest,
            "ast": ast_result,
            "permission_manifest": permission,
            "tool_factory_path": proposal.get("path"),
            "replay_cases": replayed,
            "replay_deterministic": True,
            "execution_allowed": False,
            "promotion_allowed": False,
            "status": "STATIC_AND_REPLAY_VERIFIED_SHADOW_CANDIDATE",
        }
