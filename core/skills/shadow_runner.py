from __future__ import annotations

import hashlib
import time
from typing import Any

from .workflow_validator import WorkflowValidator


def execute_steps(steps: list[dict[str, Any]], payload: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for step in steps:
        operation = step.get("op")
        target = step.get("target")
        if operation == "copy":
            result[target] = payload.get(step["source"])
        elif operation == "constant":
            result[target] = step.get("value")
        else:
            raise ValueError("unsupported workflow operation")
    return result


class ShadowRunner:
    """Runs pure candidate transforms beside a baseline without changing outputs."""

    def shadow_compare(self, skill: dict[str, Any], tasks: list[dict[str, Any]]) -> dict[str, Any]:
        if not isinstance(tasks, list) or not tasks or len(tasks) > 100:
            return {"success": False, "error": "tasks_must_contain_1_to_100_cases"}
        source = skill.get("source")
        workflow = skill.get("workflow", {})
        steps = workflow.get("steps") if isinstance(workflow, dict) else None
        if not isinstance(source, str) or not isinstance(steps, list):
            return {"success": False, "error": "skill_workflow_missing"}
        mismatches = []
        comparisons = []
        total_baseline_ms = 0.0
        total_candidate_ms = 0.0
        for index, task in enumerate(tasks):
            payload = task.get("input") if isinstance(task, dict) else None
            if not isinstance(payload, dict):
                return {"success": False, "error": f"invalid_task_input:{index}"}
            start = time.perf_counter()
            baseline = execute_steps(steps, dict(payload))
            total_baseline_ms += (time.perf_counter() - start) * 1000.0
            start = time.perf_counter()
            candidate = WorkflowValidator._run_source(source, dict(payload))
            total_candidate_ms += (time.perf_counter() - start) * 1000.0
            equivalent = baseline == candidate
            comparisons.append({
                "index": index,
                "equivalent": equivalent,
                "baseline": baseline,
                "candidate": candidate,
            })
            if not equivalent:
                mismatches.append(index)
        return {
            "success": True,
            "source_sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
            "equivalent": not mismatches,
            "task_count": len(tasks),
            "mismatch_indices": mismatches,
            "comparisons": comparisons,
            "latency_ms": {
                "baseline_total": round(total_baseline_ms, 4),
                "candidate_total": round(total_candidate_ms, 4),
                "baseline_mean": round(total_baseline_ms / len(tasks), 4),
                "candidate_mean": round(total_candidate_ms / len(tasks), 4),
            },
            "live_outputs_changed": False,
            "execution_policy": "SHADOW_ONLY_NO_LIVE_OUTPUT_MUTATION",
        }
