from __future__ import annotations

import hashlib
import json
import keyword
import re
from pathlib import Path
from typing import Any

from core.evolution.factory import ToolFactory
from core.evolution.strategy_weights import StrategyWeightManager
from core.memory.version_registry import MemoryVersionRegistry
from memory.manager import MemoryManager
from skills.registry import SkillRegistry

from .skill_promotion import SkillPromotionManager
from .shadow_runner import ShadowRunner
from .workflow_validator import WorkflowValidator, validate_ast


class WorkflowSkillCompiler:
    """Compile high-reliability workflows into bounded pure-data Python skills."""

    ALLOWED_OPERATIONS = frozenset({"copy", "constant"})

    def __init__(
        self,
        project_root: str | Path,
        *,
        registry: SkillRegistry | None = None,
        strategy_weight_manager: StrategyWeightManager | None = None,
        memory_manager: MemoryManager | None = None,
    ) -> None:
        self.root = Path(project_root).expanduser().resolve()
        self.knowledge = self.root / "PIKA_KNOWLEDGE"
        self.knowledge.mkdir(parents=True, exist_ok=True)
        self.registry = registry or SkillRegistry()
        self.memory = memory_manager or MemoryManager(self.root / "data" / "memory.json")
        self.strategy_weights = strategy_weight_manager or StrategyWeightManager(self.memory)
        self.version_registry = MemoryVersionRegistry(self.memory, root=self.root)
        self.factory = ToolFactory(self.knowledge)
        self.validator = WorkflowValidator(self.factory)
        self.shadow_runner = ShadowRunner()
        self.promotion_manager = SkillPromotionManager(self.registry, self.version_registry, self.root)

    @staticmethod
    def _identifier(value: Any, label: str) -> str:
        if not isinstance(value, str) or re.fullmatch(r"[a-z][a-z0-9_]{1,47}", value) is None or keyword.iskeyword(value):
            raise ValueError(f"invalid {label}")
        return value

    def _normalise(self, workflow: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        if not isinstance(workflow, dict):
            raise TypeError("workflow must be a dictionary")
        name = self._identifier(workflow.get("name"), "workflow name")
        strategy = str(workflow.get("strategy") or "").strip()
        cohort = str(workflow.get("task_cohort") or workflow.get("task_cohort_id") or "").strip()
        if not strategy or not cohort:
            raise ValueError("strategy and task_cohort are required")
        state = self.strategy_weights.summary(cohort).get("strategies", {}).get(strategy, {})
        samples = int(state.get("samples", workflow.get("sample_count", 0)) or 0)
        success_rate = state.get("success_rate", workflow.get("success_rate"))
        weight = float(state.get("weight", workflow.get("weight", 1.0)) or 0.0)
        if samples < self.strategy_weights.minimum_samples or not isinstance(success_rate, (int, float)) or float(success_rate) < 0.9 or weight < 1.0:
            raise ValueError("workflow lacks repeated high-reliability cohort evidence")
        raw_steps = workflow.get("steps")
        if not isinstance(raw_steps, list) or not 2 <= len(raw_steps) <= 32:
            raise ValueError("workflow must contain between 2 and 32 steps")
        steps = []
        targets = set()
        for raw in raw_steps:
            if not isinstance(raw, dict):
                raise ValueError("each workflow step must be an object")
            op = raw.get("op")
            target = raw.get("target")
            if op not in self.ALLOWED_OPERATIONS:
                raise ValueError("workflow operation is not in the deterministic allow-list")
            if not isinstance(target, str) or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", target) is None or keyword.iskeyword(target):
                raise ValueError("invalid workflow output field")
            if target in targets:
                raise ValueError("workflow output fields must be unique")
            targets.add(target)
            if op == "copy":
                source = raw.get("source")
                if not isinstance(source, str) or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", source) is None:
                    raise ValueError("invalid workflow source field")
                steps.append({"op": "copy", "target": target, "source": source})
            else:
                try:
                    value = json.loads(json.dumps(raw.get("value"), sort_keys=True, ensure_ascii=False, allow_nan=False))
                except (TypeError, ValueError) as exc:
                    raise ValueError("workflow constants must be finite JSON values") from exc
                steps.append({"op": "constant", "target": target, "value": value})
        permissions, error = ToolFactory._validate_permissions(workflow.get("permissions", []))
        if error:
            raise ValueError(f"permission manifest rejected: {error}")
        normalized = {
            "name": name,
            "description": str(workflow.get("description") or "Deterministic workflow skill")[:256],
            "strategy": strategy,
            "task_cohort": cohort,
            "steps": steps,
            "permissions": permissions,
            "replay_cases": workflow.get("replay_cases", []),
            "sample_count": samples,
            "success_rate": float(success_rate),
            "weight": weight,
            "capabilities": sorted({
                str(value)[:80] for value in workflow.get("capabilities", [])
                if isinstance(value, str) and value
            })[:20],
        }
        return normalized, state

    @staticmethod
    def _source(steps: list[dict[str, Any]]) -> str:
        lines = [
            "def run(payload):",
            "    if not isinstance(payload, dict):",
            "        raise TypeError(\"payload must be a dictionary\")",
            "    result = {}",
        ]
        for step in steps:
            target = json.dumps(step["target"], ensure_ascii=False)
            if step["op"] == "copy":
                source = json.dumps(step["source"], ensure_ascii=False)
                lines.append(f"    result[{target}] = payload.get({source})")
            else:
                value = repr(step["value"])
                lines.append(f"    result[{target}] = {value}")
        lines.append("    return result")
        return "\n".join(lines) + "\n"

    def compile(self, workflow: dict[str, Any]) -> dict[str, Any]:
        normalized, _state = self._normalise(workflow)
        source = self._source(normalized["steps"])
        syntax = validate_ast(source)
        if syntax.get("valid") is not True:
            raise ValueError(f"compiled workflow failed AST validation: {syntax.get('error')}")
        digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
        return {
            "schema": "pika.workflow_skill.v1",
            "name": normalized["name"],
            "description": normalized["description"],
            "source": source,
            "source_sha256": digest,
            "workflow": normalized,
            "permissions": normalized["permissions"],
            "permission_manifest": {
                "schema": "pika.workflow_skill.permission_manifest.v1",
                "requested_permissions": list(normalized["permissions"]),
                "granted_permissions": [],
                "policy": "DEFAULT_DENY",
                "execution_allowed": False,
                "promotion_allowed": False,
            },
            "ast_validation": syntax,
            "replay_cases": normalized["replay_cases"],
            "reliability": {
                "task_cohort": normalized["task_cohort"],
                "strategy": normalized["strategy"],
                "sample_count": normalized["sample_count"],
                "success_rate": normalized["success_rate"],
                "weight": normalized["weight"],
            },
            "status": "COMPILED_CANDIDATE",
            "execution_allowed": False,
            "promotion_allowed": False,
        }

    def validate(self, skill: dict[str, Any]) -> dict[str, Any]:
        report = self.validator.validate(skill)
        skill["validation"] = report
        if report.get("valid"):
            skill["status"] = "VALIDATED_SHADOW_CANDIDATE"
        return report

    def shadow_compare(self, skill: dict[str, Any], tasks: list[dict[str, Any]]) -> dict[str, Any]:
        if not isinstance(skill.get("validation"), dict) or skill["validation"].get("valid") is not True:
            return {"success": False, "error": "skill_validation_required"}
        report = self.shadow_runner.shadow_compare(skill, tasks)
        skill["shadow_report"] = report
        return report

    def promote(self, skill: dict[str, Any]) -> dict[str, Any]:
        return self.promotion_manager.promote(skill)

    def rollback(self, skill: dict[str, Any]) -> dict[str, Any]:
        return self.promotion_manager.rollback(skill)
