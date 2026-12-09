from __future__ import annotations

import json
from pathlib import Path

from core.evolution.planner import plan
from core.self_awareness.engine import IDENTITY, SelfAwarenessEngine
from core.self_awareness.runtime_adapter import SelfAwarenessRuntimeAdapter
from core.self_awareness.uncertainty_ledger import UncertaintyLedger


def _project(root: Path) -> None:
    (root / "core").mkdir()
    (root / "core" / "example.py").write_text(
        "class Example:\n    def run(self):\n        return True\n",
        encoding="utf-8",
    )


def test_adapter_refresh_reuses_existing_engine_and_writes_live_summary(tmp_path):
    _project(tmp_path)
    engine = SelfAwarenessEngine(tmp_path)
    ledger = UncertaintyLedger(tmp_path / "PIKA_KNOWLEDGE" / "UNCERTAINTY_LEDGER.jsonl")
    adapter = SelfAwarenessRuntimeAdapter(
        tmp_path, engine=engine, uncertainty_ledger=ledger
    )

    result = adapter.refresh()

    assert result["success"] is True
    assert result["identity"]["name"] == IDENTITY["name"]
    assert result["inventory"]["python_file_count"] >= 1
    assert result["policy"] == "READ_ONLY_DISCOVERY_NO_SOURCE_EXECUTION_NO_SOURCE_MODIFICATION"
    assert (engine.knowledge / "SYSTEM_MAP.json").is_file()


def test_capability_map_never_promotes_discovered_code_to_verified(tmp_path):
    _project(tmp_path)
    adapter = SelfAwarenessRuntimeAdapter(tmp_path)
    adapter.refresh()

    result = adapter.capability_map()

    assert set(result) >= {
        "verified_capabilities",
        "discovered_but_unverified_capabilities",
        "known_weak_domains",
        "unknown_domains",
    }
    assert result["verified_capabilities"] == []
    assert result["discovered_but_unverified_capabilities"]
    assert result["unknown_domains"]
    assert all(item["status"] == "UNKNOWN_NOT_ASSESSED" for item in result["unknown_domains"])


def test_identity_gate_allows_local_learning_but_rejects_unsafe_goals(tmp_path):
    _project(tmp_path)
    adapter = SelfAwarenessRuntimeAdapter(tmp_path)

    local_learning = {
        "id": "learn_local_repository_patterns",
        "status": "PROPOSED",
        "risk": {"source_mutation": False, "execution": False},
        "estimated_cost": {"test_execution": "NOT_AUTOMATIC"},
    }
    unsafe = {
        "id": "run_untrusted_patch",
        "execute_untrusted_code": True,
        "risk": {"source_mutation": True},
    }

    assert adapter.enforce_identity(local_learning)["accepted"] is True
    rejected = adapter.enforce_identity(unsafe)
    assert rejected["accepted"] is False
    assert rejected["violations"]


def test_planner_turns_unknowns_and_contradictions_into_gated_learning_goals(tmp_path):
    _project(tmp_path)
    adapter = SelfAwarenessRuntimeAdapter(tmp_path)
    ledger = adapter.uncertainty_ledger
    unknown = ledger.record_unknown("unmapped parser behavior", {"source": "test"})
    conflict = ledger.record_contradiction("parser accepts X", "parser rejects X", {"source": "test"})

    result = plan(
        {"scan_errors": 0},
        {"brain_executions_reviewed": 5, "live_only": True},
        tmp_path / "PIKA_KNOWLEDGE",
        uncertainty_snapshot=ledger.snapshot(),
        goal_validator=adapter.enforce_identity,
    )

    ids = {item["id"] for item in result["goals"]}
    assert f"investigate_uncertainty_{unknown['unknown_id']}" in ids
    assert f"resolve_contradiction_{conflict['contradiction_id']}" in ids
    assert result["identity_gate"]["rejected"] == 0
    assert result["execution_policy"] == "PLAN_ONLY_NO_AUTOMATIC_EXECUTION"


def test_adapter_status_exposes_uncertainty_and_capability_sections(tmp_path):
    _project(tmp_path)
    adapter = SelfAwarenessRuntimeAdapter(tmp_path)
    adapter.refresh()
    result = adapter.status()
    assert "runtime" in result
    assert "capability_map" in result
    assert "uncertainty" in result

def test_evolution_controller_writes_uncertainty_goals_to_goal_queue(tmp_path):
    from core.evolution.controller import EvolutionController

    _project(tmp_path)
    controller = EvolutionController(tmp_path)
    unknown = controller.uncertainty_ledger.record_unknown(
        "unverified module lifecycle", {"source": "integration_test"}
    )

    result = controller.cycle()
    queue_path = tmp_path / "PIKA_KNOWLEDGE" / "GOAL_QUEUE.json"
    queue = json.loads(queue_path.read_text(encoding="utf-8"))
    ids = {item["id"] for item in queue["goals"]}

    assert result["self_awareness"]["success"] is True
    assert f"investigate_uncertainty_{unknown['unknown_id']}" in ids
    assert queue["identity_gate"]["rejected"] == 0
    assert result["resource_governor"]["active_workload_count"] == 0
