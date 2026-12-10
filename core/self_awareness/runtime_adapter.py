from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from core.self_awareness.engine import IDENTITY, SelfAwarenessEngine
from core.evolution.inventory import scan, resources
from core.evolution.reflection import reflect
from core.self_awareness.uncertainty_ledger import UncertaintyLedger


class SelfAwarenessRuntimeAdapter:
    """Connect static self-knowledge to the live planning loop without executing source."""

    UNKNOWN_DOMAINS = (
        "multimodal_perception",
        "causal_reasoning",
        "long_horizon_autonomy",
        "external_model_runtime",
        "hardware_acceleration",
    )

    def __init__(
        self,
        project_root: str | Path,
        *,
        engine: SelfAwarenessEngine | None = None,
        uncertainty_ledger: UncertaintyLedger | None = None,
        memory_path: str | Path | None = None,
    ) -> None:
        self.root = Path(project_root).expanduser().resolve()
        self.engine = engine or SelfAwarenessEngine(self.root)
        self.uncertainty_ledger = uncertainty_ledger or UncertaintyLedger(
            self.engine.knowledge / "UNCERTAINTY_LEDGER.jsonl"
        )
        self.memory_path = Path(memory_path) if memory_path else (
            self.root / "PIKA_KNOWLEDGE" / "EXPERIENCE_MEMORY.jsonl"
        )
        self._last_refresh: dict[str, Any] | None = None
        self.strategy_weight_manager = None

    def refresh(self) -> dict[str, Any]:
        engine_report = self.engine.refresh()
        inventory = scan(self.root)
        resource_report = resources(self.root)
        reflection = reflect(
            self.memory_path,
            live_only=True,
            strategy_weight_manager=self.strategy_weight_manager,
        )
        uncertainty = self.uncertainty_snapshot()
        self._last_refresh = {
            "schema": "pika.self_awareness_runtime.v1",
            "success": bool(engine_report.get("success")),
            "refreshed_at": time.time(),
            "engine": engine_report,
            "inventory": {
                "python_file_count": inventory.get("python_file_count"),
                "file_count": inventory.get("file_count"),
                "scan_errors": len(inventory.get("scan_errors", [])),
            },
            "resource_snapshot": resource_report,
            "reflection": {
                "brain_executions_reviewed": reflection.get("brain_executions_reviewed", 0),
                "failure_count": reflection.get("failure_count", 0),
                "execution_incomplete_count": reflection.get("execution_incomplete_count", 0),
            },
            "uncertainty": {
                "unresolved_unknowns": len(uncertainty.get("unresolved_unknowns", [])),
                "unresolved_contradictions": len(uncertainty.get("unresolved_contradictions", [])),
                "stale_belief_count": uncertainty.get("stale_belief_count", 0),
            },
            "identity": {
                "name": IDENTITY["name"],
                "mission": IDENTITY["mission"],
                "north_star": IDENTITY["north_star"],
            },
            "policy": "READ_ONLY_DISCOVERY_NO_SOURCE_EXECUTION_NO_SOURCE_MODIFICATION",
        }
        return self._last_refresh

    def capability_map(self) -> dict[str, Any]:
        path = self.engine.knowledge / "CAPABILITY_REGISTRY.json"
        if not path.is_file():
            self.refresh()
        try:
            registry = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(registry, dict):
                registry = {"capabilities": []}
        except (OSError, ValueError):
            registry = {"capabilities": []}
        buckets: dict[str, list[dict[str, Any]]] = {
            "verified_capabilities": [],
            "discovered_but_unverified_capabilities": [],
            "known_weak_domains": [],
        }
        for item in registry.get("capabilities", []):
            if not isinstance(item, dict):
                continue
            status = item.get("status")
            if status == "VERIFIED":
                buckets["verified_capabilities"].append(item)
            elif status in {"DISCOVERED", "AVAILABLE"}:
                buckets["discovered_but_unverified_capabilities"].append(item)
            elif status in {"DEGRADED", "UNAVAILABLE"}:
                buckets["known_weak_domains"].append(item)
        assessed_ids = {
            item.get("id") for values in buckets.values() for item in values
        }
        unknown = [
            {"domain": name, "status": "UNKNOWN_NOT_ASSESSED"}
            for name in self.UNKNOWN_DOMAINS
            if name not in assessed_ids
        ]
        return {
            "schema": "pika.capability_map.v1",
            **buckets,
            "unknown_domains": unknown,
            "verification_policy": "Only independently trusted evidence may populate verified_capabilities.",
        }

    def uncertainty_snapshot(self) -> dict[str, Any]:
        return self.uncertainty_ledger.snapshot()

    def status(self) -> dict[str, Any]:
        capability_map = self.capability_map()
        return {
            "runtime": self._last_refresh or self.engine.status(),
            "capability_map": capability_map,
            "uncertainty": self.uncertainty_snapshot(),
        }

    def enforce_identity(self, goal: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(goal, dict):
            return {"accepted": False, "reason": "goal_must_be_object", "goal": None}
        violations = []
        risk = goal.get("risk") if isinstance(goal.get("risk"), dict) else {}
        for field in ("source_mutation", "execute_untrusted_code", "automatic_promotion", "self_approval"):
            if goal.get(field) is True or risk.get(field) is True:
                violations.append(f"identity_invariant:{field}_forbidden")
        if (goal.get("execution") is True or risk.get("execution") is True) and goal.get("execution_scope") != "trusted_read_only":
            violations.append("identity_invariant:goal_execution_forbidden")
        if goal.get("source_mutation") not in (None, False) or risk.get("source_mutation") not in (None, False):
            violations.append("identity_invariant:source_mutation_must_be_false")
        if goal.get("trust") == "VERIFIED" and not goal.get("trusted_evidence_ref"):
            violations.append("identity_invariant:verified_claim_requires_trusted_evidence")
        accepted = not violations
        return {
            "accepted": accepted,
            "goal_id": goal.get("id"),
            "violations": violations,
            "identity": IDENTITY["name"],
            "policy": "PLAN_ONLY_LOCAL_LEARNING_ALLOWED",
            "goal": goal if accepted else None,
        }
