"""Deterministic Hierarchical Task Network planner (native-only)."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class HTNTask:
    task_id: str
    name: str
    compound: bool = False
    preconditions: tuple[str, ...] = ()
    postconditions: tuple[str, ...] = ()
    dependencies: tuple[str, ...] = ()
    estimated_cost: float = 1.0
    estimated_risk: float = 0.0


@dataclass(frozen=True)
class HTNMethod:
    method_id: str
    goal: str
    subtasks: tuple[HTNTask, ...]
    strategy: str = "default"
    preconditions: tuple[str, ...] = ()


class HTNPlanner:
    """Plans with registered alternative methods and cycle-checked DAG expansion."""

    def __init__(self, strategy_weight_manager: Any = None,
                 concept_graph: Any = None) -> None:
        self.strategy_weight_manager = strategy_weight_manager
        self.concept_graph = concept_graph
        self.methods: dict[str, list[HTNMethod]] = {}
        self._attempt_penalties: set[str] = set()
        self._register_defaults()

    def register_method(self, method: HTNMethod) -> None:
        if not isinstance(method, HTNMethod) or not method.goal or not method.method_id:
            raise ValueError("valid HTNMethod required")
        self.methods.setdefault(method.goal.lower(), []).append(method)

    def _register_defaults(self) -> None:
        for goal in ("implement", "build", "create", "develop", "engineering"):
            self.register_method(HTNMethod("inspect-design-implement-test", goal, (
                HTNTask("inspect", "Inspect requirements and current state", postconditions=("inspected",)),
                HTNTask("design", "Define a minimal design", dependencies=("inspect",), postconditions=("designed",)),
                HTNTask("implement", "Implement the required change", dependencies=("design",), postconditions=("implemented",)),
                HTNTask("verify", "Run deterministic validation", dependencies=("implement",), postconditions=("verified",)),
            ), "engineering"))
            self.register_method(HTNMethod("spec-test-iterate", goal, (
                HTNTask("specify", "Specify acceptance criteria", postconditions=("specified",)),
                HTNTask("tests", "Create or select regression tests", dependencies=("specify",), postconditions=("tests_ready",)),
                HTNTask("change", "Apply a bounded implementation", dependencies=("tests",), postconditions=("changed",)),
                HTNTask("validate", "Validate behavior and regressions", dependencies=("change",), postconditions=("validated",)),
            ), "test_driven"))

    @staticmethod
    def _key(goal: dict[str, Any]) -> str:
        return str(goal.get("name") or goal.get("goal") or goal.get("description") or "general").strip().lower()

    def _weight(self, cohort: str, strategy: str) -> float:
        manager = self.strategy_weight_manager
        if manager is None:
            return 1.0
        try:
            return float(manager.get_weight(cohort, strategy))
        except (AttributeError, TypeError, ValueError):
            return 1.0

    def _rank(self, method: HTNMethod, cohort: str, context: dict[str, Any]) -> float:
        score = self._weight(cohort, method.strategy)
        if method.method_id in self._attempt_penalties:
            score *= 0.01
        if self.concept_graph is not None:
            try:
                matches = self.concept_graph.recall(method.goal + " " + method.strategy, top_k=4, max_hops=1)
                score += min(0.25, sum(float(x.get("score", 0)) for x in matches) * 0.01)
            except (AttributeError, TypeError, ValueError):
                pass
        return score

    @staticmethod
    def _ordered(tasks: list[HTNTask]) -> list[HTNTask]:
        by_id = {task.task_id: task for task in tasks}
        if len(by_id) != len(tasks):
            raise ValueError("duplicate HTN task id")
        result: list[HTNTask] = []
        pending = set(by_id)
        while pending:
            ready = sorted(k for k in pending if set(by_id[k].dependencies).issubset({x.task_id for x in result}))
            if not ready:
                raise ValueError("HTN dependency cycle or missing dependency")
            for key in ready:
                result.append(by_id[key])
                pending.remove(key)
        return result

    def decompose(self, goal: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(goal, dict) or not isinstance(context, dict):
            raise TypeError("goal and context must be dictionaries")
        name = self._key(goal)
        cohort = str(context.get("task_cohort") or goal.get("task_type") or "general")
        candidates = self.methods.get(name, []) or self.methods.get(str(goal.get("task_type", "")).lower(), [])
        if not candidates:
            candidates = [HTNMethod("generic-analysis", name, (
                HTNTask("understand", "Understand the goal"),
                HTNTask("execute", "Perform the bounded task", dependencies=("understand",)),
                HTNTask("check", "Check the result", dependencies=("execute",)),
            ), "default")]
        ranked = sorted(candidates, key=lambda m: (-self._rank(m, cohort, context), m.method_id))
        selected = ranked[0]
        ordered = self._ordered(list(selected.subtasks))
        nodes = [{"id": task.task_id, "name": task.name, "kind": "primitive",
                  "dependencies": list(task.dependencies), "preconditions": list(task.preconditions),
                  "postconditions": list(task.postconditions), "estimated_cost": task.estimated_cost,
                  "estimated_risk": task.estimated_risk, "status": "pending",
                  "method_id": selected.method_id} for task in ordered]
        return {"success": True, "goal": name, "method_id": selected.method_id,
                "selected_method": selected.strategy, "nodes": nodes,
                "execution_order": [x["id"] for x in nodes],
                "dependencies": {x["id"]: list(x["dependencies"]) for x in nodes},
                "alternatives": [{"method_id": m.method_id, "strategy": m.strategy,
                                  "score": self._rank(m, cohort, context)}
                                 for m in ranked[1:]],
                "completed_steps": [], "failed_steps": [], "context_cohort": cohort}

    def replan(self, plan: dict[str, Any], failed_step_id: str, failure_reason: str,
               context: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(plan, dict) or not isinstance(context, dict):
            raise TypeError("plan and context must be dictionaries")
        nodes = plan.get("nodes", [])
        failed = next((x for x in nodes if x.get("id") == failed_step_id), None)
        if failed is None:
            return {"success": False, "error": "failed_step_not_found", "plan": plan}
        completed = {x for x in plan.get("completed_steps", []) if isinstance(x, str)}
        self._attempt_penalties.add(str(failed.get("method_id") or plan.get("method_id")))
        goal = {"name": plan.get("goal")}
        replacement = self.decompose(goal, context)
        replacement["completed_steps"] = sorted(completed)
        for node in replacement["nodes"]:
            if node["id"] in completed:
                node["status"] = "completed"
        replacement["failed_steps"] = list(plan.get("failed_steps", [])) + [
            {"step_id": failed_step_id, "reason": str(failure_reason)[:1000],
             "method_id": failed.get("method_id")}
        ]
        replacement["replanned_from"] = failed_step_id
        replacement["preserved_completed_steps"] = sorted(completed)
        return replacement
