from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any


class EvolutionDashboardReport:
    """Persisted, hash-linked summary; local test evidence is never called attested."""

    def __init__(self, knowledge_dir: str | Path) -> None:
        self.knowledge = Path(knowledge_dir).expanduser().resolve()
        self.knowledge.mkdir(parents=True, exist_ok=True)
        self.path = self.knowledge / "EVOLUTION_DASHBOARD.json"

    @staticmethod
    def _read_json(path: Path) -> dict[str, Any]:
        if path.is_symlink() or not path.is_file():
            return {}
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError):
            return {}

    def record_candidate(self, *, candidate_hash: str, test_manifest_hash: str,
                         fitness_report: dict[str, Any], risk_classification: dict[str, Any],
                         attestation_report: dict[str, Any] | None = None,
                         synthesis_mode: str = "native",
                         external_ai_bypassed: bool = True,
                         uncertainty_context: dict[str, Any] | None = None) -> dict[str, Any]:
        if len(candidate_hash) != 64 or len(test_manifest_hash) != 64:
            raise ValueError("candidate and test manifest hashes must be SHA-256")
        event = {
            "candidate_hash": candidate_hash,
            "test_manifest_hash": test_manifest_hash,
            "fitness_report": fitness_report,
            "risk_classification": risk_classification,
            "attestation_report": attestation_report,
            "synthesis_mode": synthesis_mode,
            "external_ai_bypassed": bool(external_ai_bypassed),
            "uncertainty_context": uncertainty_context or {},
            "created_at": time.time(),
        }
        event["event_hash"] = hashlib.sha256(json.dumps(
            event, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")).hexdigest()
        current = self._read_json(self.path)
        history = current.get("candidates", []) if isinstance(current.get("candidates"), list) else []
        history.append(event)
        current = {"schema": "pika.evolution_dashboard.v1", "updated_at": time.time(),
                   "candidates": history[-500:]}
        self._write(current)
        return event

    def _write(self, value: dict[str, Any]) -> None:
        temp = self.path.with_suffix(".json.tmp")
        temp.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        temp.replace(self.path)

    def build(self) -> dict[str, Any]:
        current = self._read_json(self.path)
        rows = current.get("candidates", []) if isinstance(current.get("candidates"), list) else []
        improvements, blocked, local = [], [], []
        latency = []
        p95_latency = []
        memory = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            fitness = row.get("fitness_report", {})
            attestation = row.get("attestation_report")
            if isinstance(fitness, dict) and fitness.get("passed") is False:
                blocked.append(row.get("candidate_hash"))
            if isinstance(attestation, dict) and attestation.get("evidence_class") == "INDEPENDENT_OS_RESULT_ATTESTATION":
                decision = attestation.get("decision")
                if fitness.get("passed") is True and decision in {
                    "FUNCTIONAL_IMPROVEMENT_RESULT_ATTESTED",
                    "PARTIAL_IMPROVEMENT_RESULT_ATTESTED",
                    "PERFORMANCE_IMPROVEMENT_RESULT_ATTESTED",
                    "FUNCTIONAL_CAPABILITY_ADDITION_RESULT_ATTESTED",
                }:
                    improvements.append(row.get("candidate_hash"))
            else:
                local.append(row.get("candidate_hash"))
            metrics = fitness.get("candidate_metrics", fitness) if isinstance(fitness, dict) else {}
            for key, destination in (
                ("latency_ms", latency),
                ("p95_latency_ms", p95_latency),
                ("peak_memory_bytes", memory),
            ):
                value = metrics.get(key) if isinstance(metrics, dict) else None
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    destination.append({"candidate_hash": row.get("candidate_hash"), "value": value})
        report = {
            "schema": "pika.evolution_dashboard.v1",
            "updated_at": time.time(),
            "candidate_count": len(rows),
            "synthesis_mode": (
                rows[-1].get("synthesis_mode", "native") if rows else "native"
            ),
            "external_ai_bypassed": all(
                row.get("external_ai_bypassed", True) is True
                for row in rows if isinstance(row, dict)
            ),
            "verified_improvements": improvements,
            "regressions_blocked": blocked,
            "local_only_candidates": local,
            "latency_trend_ms": latency[-100:],
            "p95_latency_trend_ms": p95_latency[-100:],
            "peak_memory_trend_bytes": memory[-100:],
            "trust_note": "Only independently result-attested fitness-passing candidates count as verified improvements.",
        }
        self._write({"schema": report["schema"], "updated_at": report["updated_at"], "candidates": rows[-500:],
                     "summary": report})
        return report
