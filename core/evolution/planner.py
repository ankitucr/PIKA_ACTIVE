from __future__ import annotations
import time
from pathlib import Path

def plan(
    inventory: dict,
    reflection: dict,
    knowledge: Path,
    *,
    uncertainty_snapshot: dict | None = None,
    resource_snapshot: dict | None = None,
    goal_validator=None,
    strategy_weight_manager=None,
) -> dict:
    """Evidence-led goal proposal. It never executes a goal."""
    goals = []
    scan_errors = int(inventory.get("scan_errors") or 0)
    brain_count = int(reflection.get("brain_executions_reviewed") or 0)
    failure_count = int(reflection.get("execution_failure_count") or reflection.get("failure_count") or 0)
    incomplete_count = int(reflection.get("execution_incomplete_count") or 0)
    success_rate = reflection.get("execution_success_rate")
    quality_issue_count = int(reflection.get("quality_issue_count") or 0)
    latency = reflection.get("latency_ms") if isinstance(reflection.get("latency_ms"), dict) else {}
    latency_mean = latency.get("mean")

    if failure_count:
        goals.append({
            "id": "diagnose_recent_brain_failures", "priority": 100, "status": "PROPOSED",
            "reason": f"{failure_count} failed/error execution outcome(s) require source-backed diagnosis.",
            "evidence_required": ["execution_event", "error_trace_or_evaluation_issue", "source_backed_diagnosis"],
        })
    if quality_issue_count:
        goals.append({
            "id": "improve_answer_quality_validation", "priority": 98, "status": "PROPOSED",
            "reason": f"{quality_issue_count} answer-quality issue(s) were observed.",
            "evidence_required": ["task_intent", "worker_output_shape", "evaluator_result", "regression_test"],
        })
    if scan_errors:
        goals.append({
            "id": "inspect_inventory_errors", "priority": 90, "status": "PROPOSED",
            "reason": f"{scan_errors} project file(s) could not be inventoried.",
        })
    if incomplete_count:
        goals.append({
            "id": "complete_execution_evaluation_evidence", "priority": 88, "status": "PROPOSED",
            "reason": f"{incomplete_count} Brain execution(s) lack complete evaluator outcome evidence.",
        })
    live_mode = bool(reflection.get("live_only"))
    if brain_count < 5 and not live_mode:
        goals.append({
            "id": "collect_diverse_brain_baseline", "priority": 82, "status": "PROPOSED",
            "reason": f"Only {brain_count} Brain execution(s) are in the review window; collect varied outcomes before making strategy claims.",
        })
    if isinstance(success_rate, (int, float)) and brain_count >= 5 and success_rate < 0.8:
        goals.append({
            "id": "review_strategy_reliability", "priority": 95, "status": "PROPOSED",
            "reason": f"Evaluated success rate is {success_rate:.1%}; inspect failures before changing strategy.",
        })
    if isinstance(latency_mean, (int, float)) and brain_count >= 5 and latency_mean >= 10000:
        goals.append({
            "id": "profile_high_latency_strategies", "priority": 65, "status": "PROPOSED",
            "reason": f"Mean observed Brain latency is {latency_mean:.0f} ms.",
        })
    same_task_comparisons = reflection.get("same_task_strategy_comparisons")
    eligible_comparisons = [
        item for item in same_task_comparisons
        if isinstance(item, dict)
        and isinstance(item.get("paired_event_count"), int)
        and not isinstance(item.get("paired_event_count"), bool)
        and item["paired_event_count"] >= 5
        and item.get("evidence_level") == "SAME_TASK_PAIRED_OBSERVATIONAL_SAMPLE"
        and item.get("causal_claim") is False
        and item.get("automatic_routing_change") is False
    ] if isinstance(same_task_comparisons, list) else []
    if eligible_comparisons:
        summaries = [
            f"{item.get('strategy_a')} vs {item.get('strategy_b')} "
            f"(paired events={item.get('paired_event_count')}, "
            f"descriptive delta={item.get('success_rate_difference_a_minus_b')})"
            for item in eligible_comparisons[:3]
        ]
        goals.append({
            "id": "compare_learning_strategy_effectiveness",
            "priority": 76,
            "status": "PROPOSED",
            "reason": (
                "Exact-task, same-event observations are available for a controlled "
                "strategy experiment: " + "; ".join(summaries)
            ),
            "evidence_required": [
                "identical_task_hash_and_context",
                "randomized_or_counterbalanced_strategy_order",
                "fixed_environment_and_dependency_versions",
                "evaluator_policy_version_pinned",
                "minimum_five_paired_repetitions",
                "latency_and_resource_measurements",
                "independent_reproduction",
                "operator_review",
            ],
            "automatic_routing_change": False,
            "automatic_learning_admission": False,
        })
    if not (knowledge / "CAPABILITY_REGISTRY.json").exists():
        goals.append({
            "id": "reconcile_capability_registry", "priority": 70, "status": "PROPOSED",
            "reason": "No capability registry exists in the knowledge directory.",
        })
    if live_mode and brain_count < 5:
        goals.append({
            "id": "insufficient_live_evidence", "priority": 92, "status": "PROPOSED",
            "reason": f"Only {brain_count} live Brain execution(s) remain after excluding test/superseded records; run varied real tasks to build evidence. Test noise must not create goals.",
            "evidence_required": ["live_execution_event", "evaluator_result", "task_variety"],
        })
    uncertainty_snapshot = uncertainty_snapshot or reflection.get("uncertainty_snapshot") or {}
    unresolved_unknowns = uncertainty_snapshot.get("unresolved_unknowns", [])
    unresolved_contradictions = uncertainty_snapshot.get("unresolved_contradictions", [])
    if isinstance(unresolved_unknowns, list):
        seen_unknown_ids = set()
        for item in unresolved_unknowns[:100]:
            if not isinstance(item, dict):
                continue
            unknown_id = str(item.get("unknown_id") or "unknown")[:24]
            if unknown_id in seen_unknown_ids:
                continue
            if len(seen_unknown_ids) >= 10:
                break
            seen_unknown_ids.add(unknown_id)
            goals.append({
                "id": f"investigate_uncertainty_{unknown_id}",
                "priority": 84,
                "status": "PROPOSED",
                "reason": f"Unresolved knowledge gap: {str(item.get('concept', 'unspecified concept'))[:180]}",
                "uncertainty_ref": unknown_id,
                "evidence_required": ["structured_question", "source_provenance", "independent_verification"],
            })
    if isinstance(unresolved_contradictions, list):
        seen_contradiction_ids = set()
        for item in unresolved_contradictions[:100]:
            if not isinstance(item, dict):
                continue
            contradiction_id = str(item.get("contradiction_id") or "contradiction")[:24]
            if contradiction_id in seen_contradiction_ids:
                continue
            if len(seen_contradiction_ids) >= 10:
                break
            seen_contradiction_ids.add(contradiction_id)
            goals.append({
                "id": f"resolve_contradiction_{contradiction_id}",
                "priority": 96,
                "status": "PROPOSED",
                "reason": "Conflicting claims require provenance review; neither side is overwritten.",
                "uncertainty_ref": contradiction_id,
                "evidence_required": ["both_claims_preserved", "independent_source", "resolution_provenance"],
            })

    if not goals:
        goals.append({
            "id": "review_architecture_and_test_coverage", "priority": 50, "status": "PROPOSED",
            "reason": "No urgent evidence-backed gaps were detected; continue periodic review.",
        })
    expected_values = {
        "diagnose_recent_brain_failures": "Find source-backed causes for observed failures and define a reproducible correction.",
        "improve_answer_quality_validation": "Reduce evaluator-rejected outputs using explicit quality regressions.",
        "inspect_inventory_errors": "Restore complete source visibility so later analysis is not silently partial.",
        "complete_execution_evaluation_evidence": "Replace incomplete outcomes with evaluator-backed evidence.",
        "collect_diverse_brain_baseline": "Build a representative baseline before interpreting success or strategy differences.",
        "insufficient_live_evidence": "Collect enough real-task evidence without allowing test activity to create goals.",
        "review_strategy_reliability": "Identify whether observed reliability issues justify a controlled strategy experiment.",
        "compare_learning_strategy_effectiveness": "Compare strategies on equivalent tasks before proposing any routing change.",
        "profile_high_latency_strategies": "Locate latency bottlenecks before proposing optimization.",
        "reconcile_capability_registry": "Make capability claims match implemented and tested handlers.",
        "review_architecture_and_test_coverage": "Detect regressions and evidence gaps through periodic review.",
    }
    for goal in goals:
        goal_id = goal.get("id")
        goal["expected_value"] = expected_values.get(
            goal_id, "Improve evidence quality without assuming a capability gain."
        )
        goal["estimated_cost"] = {
            "class": "BOUNDED_REVIEW",
            "max_source_files": 5,
            "test_execution": "NOT_AUTOMATIC",
            "external_calls": 0,
        }
        goal["risk"] = {
            "level": "LOW_PLAN_ONLY",
            "source_mutation": False,
            "execution": False,
            "automatic_routing_change": False,
        }
        goal["verification_plan"] = {
            "evidence_required": list(goal.get("evidence_required", [])),
            "regression_required": True,
            "operator_review_required": True,
        }

    goals.sort(key=lambda item: (-item["priority"], item["id"]))
    gate_results = []
    if callable(goal_validator):
        accepted_goals = []
        for goal in goals:
            decision = goal_validator(goal)
            gate_results.append({
                "goal_id": goal.get("id"),
                "accepted": bool(decision.get("accepted")),
                "violations": decision.get("violations", []),
            })
            if decision.get("accepted"):
                accepted_goals.append(goal)
        goals = accepted_goals
    resource_advice = None
    if isinstance(resource_snapshot, dict):
        resource_advice = resource_snapshot.get("resource_governor")
    strategy_weights = (
        strategy_weight_manager.snapshot()
        if strategy_weight_manager is not None
        else reflection.get("strategy_weight_snapshot", {"cohorts": {}})
    )
    return {
        "strategy_weights": strategy_weights,
        "strategy_weight_policy": "COHORT_ISOLATED_ADVISORY_ONLY_PLAN_ONLY",
        "schema": "pika.goal_queue.v2",
        "generated_at": time.time(),
        "brain_executions_reviewed": brain_count,
        "goals": goals,
        "identity_gate": {
            "checked": len(gate_results),
            "rejected": sum(1 for item in gate_results if not item["accepted"]),
            "results": gate_results,
            "policy": "LOCAL_LEARNING_GOALS_ALLOWED_PLAN_ONLY",
        },
        "resource_advice": resource_advice,
        "execution_policy": "PLAN_ONLY_NO_AUTOMATIC_EXECUTION",
    }
