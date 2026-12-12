from __future__ import annotations

import ast
import difflib
import hashlib
import re
from pathlib import PurePosixPath
from typing import Any


_FORBIDDEN_CALLS = {"eval", "exec", "compile", "__import__", "breakpoint"}
_FORBIDDEN_IMPORTS = {"subprocess", "socket", "ctypes", "runpy", "pickle"}
_SHA = re.compile(r"[0-9a-f]{64}\Z")


def _relative(path: Any) -> str:
    if not isinstance(path, str) or not path or "\\" in path or "\x00" in path:
        raise ValueError("target must be a relative POSIX path")
    rel = PurePosixPath(path)
    if (rel.is_absolute() or rel.as_posix() != path or rel.suffix != ".py"
            or any(part in {"", ".", ".."} or part.startswith(".") for part in rel.parts)):
        raise ValueError("target path is unsafe")
    return path


def _dangerous(source: str) -> set[str]:
    tree = ast.parse(source)
    findings: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = node.func.id if isinstance(node.func, ast.Name) else (
                node.func.attr if isinstance(node.func, ast.Attribute) else ""
            )
            if name in _FORBIDDEN_CALLS:
                findings.add("call:" + name)
            if isinstance(node.func, ast.Attribute) and node.func.attr == "system":
                findings.add("call:system")
        elif isinstance(node, ast.Import):
            findings.update("import:" + alias.name.split(".")[0]
                            for alias in node.names
                            if alias.name.split(".")[0] in _FORBIDDEN_IMPORTS)
        elif isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split(".")[0]
            if root in _FORBIDDEN_IMPORTS:
                findings.add("import:" + root)
    return findings


def unified_source_diff(target: str, baseline: str, candidate: str) -> str:
    """Render a platform-neutral unified diff without changing source hash inputs."""
    baseline_lf = baseline.replace("\r\n", "\n").replace("\r", "\n")
    candidate_lf = candidate.replace("\r\n", "\n").replace("\r", "\n")
    return "".join(difflib.unified_diff(
        baseline_lf.splitlines(keepends=True),
        candidate_lf.splitlines(keepends=True),
        fromfile=f"baseline/{target}",
        tofile=f"candidate/{target}",
    ))


class PatchValidator:
    """Validate a proposal against one exact baseline; never performs writes."""

    def validate(self, request: dict[str, Any]) -> dict[str, Any]:
        try:
            target = _relative(request.get("target"))
            baseline = request.get("baseline_source")
            candidate = request.get("candidate_source")
            expected = request.get("baseline_sha256")
            if not isinstance(baseline, str) or not isinstance(candidate, str):
                raise ValueError("baseline and candidate source must be strings")
            if len(baseline.encode("utf-8")) > 500_000 or not candidate or len(candidate.encode("utf-8")) > 500_000:
                raise ValueError("source size is outside the accepted range")
            actual_base = hashlib.sha256(baseline.encode("utf-8")).hexdigest()
            if not isinstance(expected, str) or not _SHA.fullmatch(expected) or expected != actual_base:
                raise ValueError("baseline hash mismatch; regenerate the proposal")
            baseline_ast_valid = True
            try:
                ast.parse(baseline, filename=target)
            except SyntaxError:
                if request.get("allow_syntax_repair") is not True:
                    raise
                baseline_ast_valid = False
            ast.parse(candidate, filename=target)
            if candidate == baseline:
                raise ValueError("candidate is identical to baseline")
            candidate_dangerous = _dangerous(candidate)
            baseline_dangerous = _dangerous(baseline) if baseline_ast_valid else set()
            introduced = sorted(
                candidate_dangerous if not baseline_ast_valid
                else candidate_dangerous - baseline_dangerous
            )
            if introduced:
                raise ValueError("forbidden patterns introduced: " + ", ".join(introduced))
            # Hash the exact baseline text (including CRLF); normalize only diff presentation.
            diff = unified_source_diff(target, baseline, candidate)
            supplied = request.get("diff")
            if supplied is not None and supplied != diff:
                raise ValueError("provider diff does not match the actual source transformation")
            return {
                "success": True,
                "target": target,
                "baseline_sha256": actual_base,
                "candidate_sha256": hashlib.sha256(candidate.encode("utf-8")).hexdigest(),
                "diff": diff,
                "introduced_forbidden_patterns": [],
                "ast_valid": True,
                "baseline_ast_valid": baseline_ast_valid,
                "syntax_repair_mode": not baseline_ast_valid,
                "diff_integrity": True,
                "baseline_hash_verified": True,
                "live_source_modified": False,
            }
        except (ValueError, SyntaxError, TypeError) as exc:
            return {
                "success": False,
                "error": str(exc)[:500],
                "ast_valid": False,
                "live_source_modified": False,
            }
