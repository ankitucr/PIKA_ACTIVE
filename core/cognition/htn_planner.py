"""Deterministic, native-only Hierarchical Task Network planner.

Methods decompose compound goals into primitive work. Dependencies are validated
as a DAG; failed methods are excluded for the lifetime of the current planning
attempt, while completed steps are carried through fallback plans.
"""
from __future__ import annotations

from dataclasses import dataclass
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
    goal: str | None = None


@dataclass(frozen=True)
class HTNMethod:
    method_id: str
    goal: str
    subtasks: tuple[HTNTask, ...]
    strategy: str = "default"
    preconditions: tuple[str, ...] = ()


class HTNPlanner:
    """Cycle-safe HTN decomposer with strategy and associative-evidence ranking."""

    def __init__(self, strategy_weight_manager: Any = None,
                 concept_graph: Any = None) -> None:
        self.strategy_weight_manager = strategy_weight_manager
        self.concept_graph = concept_graph
        self.methods: dict[str, list[HTNMethod]] = {}
        self._attempt_penalties: dict[str, dict[str, set[str]]] = {}
        self._attempt_counter = 0
        self._register_defaults()

    def register_method(self, method: HTNMethod) -> None:
        if not isinstance(method, HTNMethod) or not method.goal.strip() or not method.method_id.strip():
            raise ValueError("valid HTNMethod required")
        key = method.goal.strip().lower()
        self.methods.setdefault(key, []).append(method)

    def _register_defaults(self) -> None:
        for goal in ("implement", "build", "create", "develop", "engineering"):
            self.register_method(HTNMethod("inspect-design-implement-test", goal, (
                HTNTask("inspect", "Inspect requirements and current state",
                        postconditions=("inspected",)),
                HTNTask("design", "Define a minimal design",
                        dependencies=("inspect",), postconditions=("designed",)),
                HTNTask("implement", "Implement the required change",
                        dependencies=("design",), postconditions=("implemented",)),
                HTNTask("verify", "Run deterministic validation",
                        dependencies=("implement",), postconditions=("verified",)),
            ), "engineering"))
            self.register_method(HTNMethod("spec-test-iterate", goal, (
                HTNTask("specify", "Specify acceptance criteria",
                        postconditions=("specified",)),
                HTNTask("tests", "Create or select regression tests",
                        dependencies=("specify",), postconditions=("tests_ready",)),
                HTNTask("change", "Apply a bounded implementation",
                        dependencies=("tests",), postconditions=("changed",)),
                HTNTask("validate", "Validate behavior and regressions",
                        dependencies=("change",), postconditions=("validated",)),
            ), "test_driven"))

    @staticmethod
    def _key(goal: dict[str, Any]) -> str:
        return str(goal.get("name") or goal.get("goal") or goal.get("description") or "general").strip().lower()

    @staticmethod
    def _facts(context: dict[str, Any]) -> set[str]:
        values = context.get("facts", context.get("preconditions", ()))
        if isinstance(values, dict):
            return {str(k) for k, value in values.items() if value}
        if isinstance(values, str):
            return {values}
        if isinstance(values, (list, tuple, set, frozenset)):
            return {str(value) for value in values}
        return set()

    def _weight(self, cohort: str, strategy: str) -> float:
        manager = getattr(self, "strategy_weight_manager", None)
        if manager is None:
            return 1.0
        try:
            return float(manager.get_weight(cohort, strategy))
        except (AttributeError, TypeError, ValueError):
            return 1.0

    def _rank(self, method: HTNMethod, cohort: str, context: dict[str, Any]) -> float:
        score = self._weight(cohort, method.strategy)
        graph = getattr(self, "concept_graph", None)
        if graph is not None:
            try:
                matches = graph.recall(method.goal + " " + method.strategy,
                                       top_k=4, max_hops=1)
                score += min(0.25, sum(float(row.get("score", 0.0))
                                       for row in matches) * 0.01)
            except (AttributeError, TypeError, ValueError):
                pass
        return score

    @staticmethod
    def _ordered(tasks: list[HTNTask]) -> list[HTNTask]:
        by_id = {task.task_id: task for task in tasks}
        if len(by_id) != len(tasks) or any(not key for key in by_id):
            raise ValueError("duplicate or empty HTN task id")
        unknown = {
            dependency for task in tasks for dependency in task.dependencies
            if dependency not in by_id
        }
        if unknown:
            raise ValueError("HTN dependency references unknown task: " + ", ".join(sorted(unknown)))
        result: list[HTNTask] = []
        completed: set[str] = set()
        pending = set(by_id)
        while pending:
            ready = sorted(key for key in pending
                           if set(by_id[key].dependencies).issubset(completed))
            if not ready:
                raise ValueError("HTN dependency cycle detected")
            for key in ready:
                result.append(by_id[key])
                completed.add(key)
                pending.remove(key)
        return result

    def _select_method(self, goal_name: str, cohort: str, context: dict[str, Any],
                       attempt_id: str, *, allow_generic: bool) -> tuple[HTNMethod | None, list[HTNMethod], str | None]:
        methods = list(self.methods.get(goal_name.lower(), []))
        if not methods and allow_generic:
            methods = [HTNMethod("generic-analysis", goal_name, (
                HTNTask("understand", "Understand the goal"),
                HTNTask("execute", "Perform the bounded task", dependencies=("understand",)),
                HTNTask("check", "Check the result", dependencies=("execute",)),
            ), "default")]
        facts = self._facts(context)
        penalties = self._attempt_penalties.setdefault(attempt_id, {}).get(goal_name.lower(), set())
        eligible = [method for method in methods
                    if set(method.preconditions).issubset(facts)
                    and method.method_id not in penalties]
        if not eligible:
            return None, [], "NO_VIABLE_FALLBACK" if methods else "NO_METHOD_FOR_COMPOUND_TASK"
        ranked = sorted(eligible,
                        key=lambda method: (-self._rank(method, cohort, context), method.method_id))
        return ranked[0], ranked[1:], None

    def _expand(self, goal_name: str, prefix: str, stack: tuple[str, ...],
                inherited_dependencies: tuple[str, ...], cohort: str,
                context: dict[str, Any], attempt_id: str,
                *, allow_generic: bool = False) -> dict[str, Any]:
        key = goal_name.strip().lower()
        if key in stack:
            return {"success": False, "error": "HTN_RECURSIVE_CYCLE",
                    "cycle": list(stack) + [key]}
        selected, alternatives, error = self._select_method(
            key, cohort, context, attempt_id, allow_generic=allow_generic
        )
        if selected is None:
            return {"success": False, "error": error or "NO_METHOD",
                    "goal": key, "cycle": list(stack)}
        try:
            ordered = self._ordered(list(selected.subtasks))
        except ValueError as exc:
            return {"success": False, "error": "INVALID_METHOD_DAG",
                    "goal": key, "method_id": selected.method_id,
                    "detail": str(exc)}
        facts = self._facts(context)
        for task in ordered:
            missing = sorted(set(task.preconditions) - facts)
            if missing:
                return {"success": False, "error": "TASK_PRECONDITIONS_UNSATISFIED",
                        "goal": key, "method_id": selected.method_id,
                        "task_id": task.task_id, "missing_preconditions": missing}

        method_path = prefix or "goal:" + key
        tree = {"id": method_path, "goal": key, "kind": "compound",
                "method_id": selected.method_id, "strategy": selected.strategy,
                "children": []}
        all_nodes: list[dict[str, Any]] = [{
            "id": method_path, "name": key, "kind": "compound",
            "dependencies": list(inherited_dependencies), "status": "pending",
            "method_id": selected.method_id, "method_goal": key,
        }]
        leaves_by_task: dict[str, list[str]] = {}
        leaf_ids: list[str] = []
        selected_methods = {method_path: selected.method_id}
        fallback_methods = [{
            "goal": key, "method_id": method.method_id,
            "strategy": method.strategy,
            "score": self._rank(method, cohort, context),
        } for method in alternatives]

        for task in ordered:
            node_id = f"{prefix}/{task.task_id}" if prefix else task.task_id
            dependencies: list[str] = []
            for dependency in task.dependencies:
                dependencies.extend(leaves_by_task.get(dependency, []))
            if not task.dependencies:
                dependencies.extend(inherited_dependencies)
            dependencies = list(dict.fromkeys(dependencies))
            if task.compound:
                child_goal = (task.goal or task.task_id or task.name).strip().lower()
                child = self._expand(
                    child_goal, node_id, stack + (key,), tuple(dependencies),
                    cohort, context, attempt_id, allow_generic=False,
                )
                if child.get("success") is not True:
                    return child
                tree["children"].append(child["tree"])
                compound_node = {
                    "id": node_id, "name": task.name, "kind": "compound",
                    "dependencies": dependencies, "status": "pending",
                    "method_id": child["method_id"], "method_goal": child_goal,
                    "preconditions": list(task.preconditions),
                    "postconditions": list(task.postconditions),
                }
                all_nodes.append(compound_node)
                all_nodes.extend(child["nodes"])
                leaves_by_task[task.task_id] = list(child["leaf_ids"])
                leaf_ids.extend(child["leaf_ids"])
                selected_methods.update(child["selected_methods"])
                fallback_methods.extend(child["alternatives"])
            else:
                tree["children"].append({
                    "id": node_id, "name": task.name, "kind": "primitive",
                    "method_id": selected.method_id,
                })
                node = {
                    "id": node_id, "name": task.name, "kind": "primitive",
                    "dependencies": dependencies, "preconditions": list(task.preconditions),
                    "postconditions": list(task.postconditions),
                    "estimated_cost": float(task.estimated_cost),
                    "estimated_risk": float(task.estimated_risk),
                    "status": "pending", "method_id": selected.method_id,
                    "method_goal": key,
                }
                all_nodes.append(node)
                leaves_by_task[task.task_id] = [node_id]
                leaf_ids.append(node_id)

        return {
            "success": True, "tree": tree, "nodes": all_nodes,
            "leaf_ids": list(dict.fromkeys(leaf_ids)),
            "selected_methods": selected_methods, "alternatives": fallback_methods,
            "method_id": selected.method_id, "selected_method": selected.strategy,
        }

    @staticmethod
    def _execution_order(nodes: list[dict[str, Any]]) -> list[str]:
        primitive = {row["id"]: row for row in nodes
                     if row.get("kind") == "primitive" and row.get("status") != "completed"}
        completed = {row["id"] for row in nodes if row.get("status") == "completed"}
        result: list[str] = []
        pending = set(primitive)
        while pending:
            ready = sorted(key for key in pending
                           if set(primitive[key].get("dependencies", [])).issubset(completed | set(result)))
            if not ready:
                raise ValueError("expanded HTN dependency cycle or unresolved dependency")
            result.extend(ready)
            pending.difference_update(ready)
        return result

    def decompose(self, goal: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(goal, dict) or not isinstance(context, dict):
            raise TypeError("goal and context must be dictionaries")
        name = self._key(goal)
        cohort = str(context.get("task_cohort") or goal.get("task_type") or "general")
        attempt_id = str(context.get("attempt_id") or "")
        if not attempt_id:
            self._attempt_counter += 1
            attempt_id = f"attempt:{self._attempt_counter}"
        expanded = self._expand(name, "", (), (), cohort, context, attempt_id,
                                allow_generic=True)
        if expanded.get("success") is not True:
            return {"success": False, "error": expanded.get("error", "DECOMPOSITION_FAILED"),
                    "goal": name, "detail": expanded.get("detail"),
                    "cycle": expanded.get("cycle", []), "attempt_id": attempt_id,
                    "nodes": [], "execution_order": [], "alternatives": []}
        try:
            order = self._execution_order(expanded["nodes"])
        except ValueError as exc:
            return {"success": False, "error": "INVALID_EXPANDED_DAG",
                    "goal": name, "detail": str(exc), "attempt_id": attempt_id,
                    "nodes": expanded["nodes"], "execution_order": [], "alternatives": []}
        return {
            "success": True, "goal": name, "method_id": expanded["method_id"],
            "selected_method": expanded["selected_method"],
            "selected_methods": expanded["selected_methods"],
            "tree": expanded["tree"], "nodes": expanded["nodes"],
            "execution_order": order,
            "dependencies": {row["id"]: list(row.get("dependencies", []))
                             for row in expanded["nodes"]},
            "alternatives": expanded["alternatives"],
            "completed_steps": [], "failed_steps": [],
            "context_cohort": cohort, "attempt_id": attempt_id,
        }

    def replan(self, plan: dict[str, Any], failed_step_id: str, failure_reason: str,
               context: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(plan, dict) or not isinstance(context, dict):
            raise TypeError("plan and context must be dictionaries")
        nodes = plan.get("nodes", [])
        if not isinstance(nodes, list):
            return {"success": False, "error": "INVALID_PLAN", "plan": plan}
        failed = next((row for row in nodes
                       if isinstance(row, dict) and row.get("id") == failed_step_id), None)
        if failed is None or failed.get("kind") != "primitive":
            return {"success": False, "error": "FAILED_STEP_NOT_FOUND_OR_NOT_PRIMITIVE",
                    "failed_step_id": failed_step_id, "plan": plan}
        completed = {value for value in plan.get("completed_steps", [])
                     if isinstance(value, str)}
        completed.update(row["id"] for row in nodes
                         if isinstance(row, dict) and row.get("status") == "completed")
        attempt_id = str(plan.get("attempt_id") or context.get("attempt_id") or "attempt:legacy")
        goal_name = str(failed.get("method_goal") or plan.get("goal") or "general").lower()
        method_id = str(failed.get("method_id") or "")
        if method_id:
            self._attempt_penalties.setdefault(attempt_id, {}).setdefault(goal_name, set()).add(method_id)

        next_context = dict(context)
        next_context["attempt_id"] = attempt_id
        replacement = self.decompose({"name": plan.get("goal", "general")}, next_context)
        failed_record = {
            "step_id": failed_step_id, "reason": str(failure_reason)[:1000],
            "method_id": method_id, "method_goal": goal_name,
        }
        if replacement.get("success") is not True:
            return {
                "success": False, "error": "NO_VIABLE_FALLBACK",
                "detail": replacement.get("error"),
                "failed_steps": list(plan.get("failed_steps", [])) + [failed_record],
                "preserved_completed_steps": sorted(completed),
                "plan": plan, "attempt_id": attempt_id,
            }

        previous_by_id = {row.get("id"): row for row in nodes
                          if isinstance(row, dict) and row.get("id")}
        replacement_by_id = {row["id"]: row for row in replacement["nodes"]}
        for step_id in sorted(completed):
            if step_id in replacement_by_id:
                replacement_by_id[step_id]["status"] = "completed"
            elif step_id in previous_by_id:
                archived = dict(previous_by_id[step_id])
                archived["status"] = "completed"
                replacement["nodes"].append(archived)
                replacement_by_id[step_id] = archived
        replacement["completed_steps"] = sorted(completed)
        replacement["failed_steps"] = list(plan.get("failed_steps", [])) + [failed_record]
        replacement["preserved_completed_steps"] = sorted(completed)
        replacement["replanned_from"] = failed_step_id
        replacement["penalized_method"] = {"goal": goal_name, "method_id": method_id}
        try:
            replacement["execution_order"] = self._execution_order(replacement["nodes"])
        except ValueError as exc:
            return {"success": False, "error": "INVALID_FALLBACK_DAG",
                    "detail": str(exc), "plan": plan,
                    "failed_steps": replacement["failed_steps"],
                    "preserved_completed_steps": sorted(completed)}
        return replacement
