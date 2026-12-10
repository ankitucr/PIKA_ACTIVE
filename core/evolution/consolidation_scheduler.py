from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from core.evolution.resource_governor import ResourceGovernor
from core.evolution.strategy_weights import StrategyWeightManager
from core.memory.version_registry import MemoryVersionRegistry
from memory.manager import MemoryManager


class ConsolidationScheduler:
    """Bounded wake bookkeeping and reversible, resource-gated sleep work."""

    def __init__(
        self,
        root: str | Path,
        *,
        memory_manager: MemoryManager | None = None,
        version_registry: MemoryVersionRegistry | None = None,
        strategy_weight_manager: StrategyWeightManager | None = None,
        uncertainty_ledger: Any = None,
        resource_governor: ResourceGovernor | None = None,
        evidence_verifier=None,
    ) -> None:
        self.root = Path(root).expanduser().resolve()
        self.memory = memory_manager or MemoryManager(self.root / "data" / "memory.json")
        self.version_registry = version_registry or MemoryVersionRegistry(
            self.memory, root=self.root, uncertainty_ledger=uncertainty_ledger
        )
        self.strategy_weights = strategy_weight_manager or StrategyWeightManager(self.memory)
        self.uncertainty_ledger = uncertainty_ledger
        self.resource_governor = resource_governor or ResourceGovernor(self.root)
        self.evidence_verifier = evidence_verifier
        self._wake_count = 0
        self._version_summary = {"pinned": 0, "stale": 0}
        self.refresh_version_summary()

    def run_wake_cycle(self) -> dict[str, Any]:
        """Do only bounded counters and state snapshots; no file-tree scan or synthesis."""
        self._wake_count += 1
        stats = self.memory.stats()
        # Do not scan append-only event history in the latency-sensitive wake path.
        versions = self._version_summary
        return {
            "status": "AWAKE",
            "wake_count": self._wake_count,
            "memory_counts": stats,
            "memory_versions": {
                "pinned": versions["pinned"],
                "stale": versions["stale"],
            },
            "sleep_work": "DEFERRED",
            "policy": "BOUNDED_BOOKKEEPING_NO_BLOCKING_CONSOLIDATION",
        }

    @staticmethod
    def _canonical(value: Any) -> str:
        return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)

    def refresh_version_summary(self) -> dict[str, Any]:
        summary = self.version_registry.summary()
        self._version_summary = {
            "pinned": summary["pinned"],
            "stale": summary["stale"],
        }
        return dict(self._version_summary)

    def consolidate_episodes(self) -> dict[str, Any]:
        groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for episode in list(self.memory.episodes)[-2000:]:
            if not isinstance(episode, dict):
                continue
            is_stale = getattr(self.memory, "_is_stale", None)
            if callable(is_stale) and is_stale(episode):
                continue
            evaluation = episode.get("evaluation") if isinstance(episode.get("evaluation"), dict) else {}
            success = (
                episode.get("outcome_status") == "SUCCEEDED"
                or evaluation.get("passed") is True
                or episode.get("evaluation_passed") is True
            )
            steps = episode.get("workflow_steps") or episode.get("steps")
            if success is not True or not isinstance(steps, list) or len(steps) < 2:
                continue
            signature = str(
                episode.get("task_signature")
                or episode.get("task_cohort")
                or episode.get("strategy")
                or "unspecified"
            )[:256]
            pattern = {
                "task_signature": signature,
                "strategy": str(episode.get("strategy") or "unspecified")[:80],
                "steps": steps[:32],
            }
            key = hashlib.sha256(self._canonical(pattern).encode("utf-8")).hexdigest()
            groups[key].append(episode)
        existing = {
            row.get("pattern_id")
            for row in self.memory.knowledge
            if isinstance(row, dict) and row.get("schema") == "pika.consolidated_pattern.v1"
        }
        candidates = []
        for pattern_id, episodes in sorted(groups.items()):
            if len(episodes) < 3 or pattern_id in existing:
                continue
            first = episodes[0]
            steps = first.get("workflow_steps") or first.get("steps") or []
            signature = str(first.get("task_signature") or first.get("task_cohort") or first.get("strategy") or "unspecified")[:256]
            candidate = {
                "schema": "pika.consolidated_pattern.v1",
                "pattern_id": pattern_id,
                "task_signature": signature,
                "strategy": str(first.get("strategy") or "unspecified")[:80],
                "steps": steps[:32],
                "supporting_episode_count": len(episodes),
                "supporting_episode_ids": [
                    str(row.get("event_id") or row.get("id") or "")[:128]
                    for row in episodes[:20]
                ],
                "status": "CANDIDATE_UNVERIFIED",
                "trust": "UNVERIFIED_EPISODIC_PATTERN",
                "execution_allowed": False,
                "promotion_allowed": False,
            }
            self.memory.remember_knowledge(candidate)
            candidates.append(candidate)
        return {
            "status": "CANDIDATES_CREATED",
            "candidate_count": len(candidates),
            "patterns": candidates,
            "policy": "DISTILL_ONLY_NO_EXECUTION_OR_TRUST_ADMISSION",
        }

    def _verified_evidence(self, evidence: Any) -> bool:
        # A self-asserted trust label is not verification. Contradictions are
        # resolved only when the existing trust/attestation verifier is injected.
        if not isinstance(evidence, dict) or not callable(self.evidence_verifier):
            return False
        try:
            return self.evidence_verifier(evidence) is True
        except Exception:
            return False

    def resolve_contradictions(self) -> dict[str, Any]:
        if self.uncertainty_ledger is None:
            return {"status": "UNAVAILABLE", "resolved": [], "pending": 0}
        snapshot = self.uncertainty_ledger.snapshot()
        contradictions = snapshot.get("unresolved_contradictions", [])
        resolved = []
        pending = 0
        for item in contradictions[:100]:
            if not isinstance(item, dict):
                continue
            evidence = item.get("evidence")
            if not self._verified_evidence(evidence):
                pending += 1
                continue
            contradiction_id = item.get("contradiction_id")
            if not isinstance(contradiction_id, str) or not contradiction_id:
                pending += 1
                continue
            result = self.uncertainty_ledger.resolve(contradiction_id, {
                **evidence,
                "resolution_basis": "verified_evidence_review",
                "both_original_claims_preserved": True,
            })
            resolved.append(result)
        return {
            "status": "REVIEWED",
            "resolved": resolved,
            "resolved_count": len(resolved),
            "pending": pending,
            "policy": "ONLY_EXPLICIT_VERIFIED_ATTESTED_EVIDENCE_CAN_RESOLVE",
        }

    def prune_stale_memory(self) -> dict[str, Any]:
        stale = [
            (memory_id, row)
            for memory_id, row in self.version_registry.current_records().items()
            if row.get("status") == "STALE"
        ]
        archived = []
        existing_archive_ids = {
            row.get("archive_id")
            for row in self.memory.knowledge
            if isinstance(row, dict) and row.get("schema") == "pika.memory_archive.v1"
        }
        history = self.version_registry.history()
        for memory_id, current in stale:
            source = current.get("source", {})
            archive_id = hashlib.sha256(
                f"{memory_id}:{source.get('sha256')}".encode("utf-8")
            ).hexdigest()
            if archive_id in existing_archive_ids:
                continue
            archive = {
                "schema": "pika.memory_archive.v1",
                "archive_id": archive_id,
                "memory_id": memory_id,
                "source": source,
                "status": "ARCHIVED_STALE",
                "audit_history_preserved": True,
                "execution_allowed": False,
            }
            self.memory.remember_knowledge(archive)
            archived.append(archive)
        pruned = {}
        decayed = {}
        for cohort in self.strategy_weights.cohorts():
            decay_report = self.strategy_weights.decay(cohort, decay_factor=0.99)
            if decay_report.get("weights"):
                decayed[cohort] = decay_report["weights"]
            names = self.strategy_weights.prune(cohort)
            if names:
                pruned[cohort] = names
        self.refresh_version_summary()
        return {
            "status": "ARCHIVED_WITHOUT_DELETION",
            "stale_memory_count": len(stale),
            "archived_count": len(archived),
            "archived": archived,
            "decayed_strategy_weights": decayed,
            "pruned_strategies": pruned,
            "version_audit_events": len(history),
            "policy": "HISTORY_RETAINED_NO_PHYSICAL_DELETION",
        }

    def run_sleep_cycle(self, force: bool = False) -> dict[str, Any]:
        if not isinstance(force, bool):
            raise TypeError("force must be a Boolean")
        gate = {"allowed": True, "reason": "operator_forced"} if force else None
        if not force:
            allowed, reason = self.resource_governor.can_run("sleep_consolidation")
            gate = {"allowed": bool(allowed), "reason": reason}
            if not allowed:
                return {
                    "status": "DEFERRED_RESOURCE_GUARD",
                    "resource_gate": gate,
                    "steps": {},
                    "reversible": True,
                }
        steps = {}
        try:
            with self.resource_governor.workload("sleep_consolidation"):
                for name, operation in (
                    ("episodes", self.consolidate_episodes),
                    ("contradictions", self.resolve_contradictions),
                    ("stale_memory", self.prune_stale_memory),
                ):
                    try:
                        steps[name] = operation()
                    except Exception as exc:
                        steps[name] = {
                            "status": "ERROR",
                            "error": type(exc).__name__,
                            "detail": str(exc)[:200],
                        }
        except Exception as exc:
            return {
                "status": "FAILED",
                "resource_gate": gate,
                "steps": steps,
                "error": type(exc).__name__,
                "reversible": True,
            }
        return {
            "status": "COMPLETED" if all(
                value.get("status") not in {"ERROR"} for value in steps.values()
            ) else "PARTIAL",
            "resource_gate": gate,
            "steps": steps,
            "reversible": True,
            "policy": "CANDIDATES_AND_APPEND_ONLY_ARCHIVES_ONLY",
        }
