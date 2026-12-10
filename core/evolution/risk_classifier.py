from __future__ import annotations

import re
from pathlib import Path
from typing import Any


_TRUST_TOKENS = {
    "attestor", "attestation", "trust", "approval", "signing", "signature",
    "promotion", "rollback", "policy", "capability_attestation", "result_attestation",
}
_CORE_TOKENS = {
    "core", "brain", "planner", "router", "reasoning", "cognition", "runtime",
    "evolution", "memory", "security", "auth", "sandbox",
}


class EvolutionRiskClassifier:
    """Conservative source-change risk classification with optional graph impact."""

    def __init__(
        self,
        impact_analyzer: Any = None,
        *,
        project_root: str | Path | None = None,
        core_blast_radius: int = 8,
    ) -> None:
        self.impact_analyzer = impact_analyzer
        self.core_blast_radius = max(2, min(int(core_blast_radius), 100))
        if self.impact_analyzer is None and project_root is not None:
            try:
                from core.native_code_impact_analysis import NativeCodeImpactAnalyzer
                from core.native_knowledge_graph_adapter import NativeKnowledgeGraphAdapter
                self.impact_analyzer = NativeCodeImpactAnalyzer(
                    NativeKnowledgeGraphAdapter(project_root)
                )
            except Exception:
                # Classification remains conservative; missing graph evidence is not
                # interpreted as evidence of a small blast radius.
                self.impact_analyzer = None

    @staticmethod
    def _paths(changes: list[dict[str, Any]]) -> list[str]:
        paths = []
        for item in changes:
            if not isinstance(item, dict):
                continue
            path = item.get("path") or item.get("target")
            if isinstance(path, str) and path:
                paths.append(path.replace("\\", "/").lower())
        return paths

    def symbol_blast_radius(self, changes: list[dict[str, Any]]) -> dict[str, Any]:
        paths = self._paths(changes)
        impacts = []
        errors = []
        for change in changes:
            if not isinstance(change, dict):
                continue
            repository = change.get("repository")
            target = change.get("impact_target") or change.get("symbol") or change.get("path")
            if self.impact_analyzer is None or not isinstance(repository, str) or not isinstance(target, str):
                continue
            try:
                report = self.impact_analyzer.analyze(repository, target)
                if report.get("success"):
                    graph = report.get("impact_analysis", {})
                    impacts.append({
                        "target": target,
                        "repository": repository,
                        "impact_count": int(graph.get("impact_count", 0)),
                        "coverage_status": graph.get("coverage_status"),
                        "status": graph.get("status"),
                    })
                else:
                    errors.append(str(report.get("error", "impact_analysis_incomplete")))
            except Exception as exc:
                errors.append(type(exc).__name__)
        count = max([item["impact_count"] for item in impacts], default=0)
        return {
            "paths": sorted(set(paths)),
            "impact_count": count,
            "impact_reports": impacts[:20],
            "coverage_complete": bool(impacts) and all(
                item.get("coverage_status") == "COMPLETE_REGISTERED_SOURCE_SET" for item in impacts
            ),
            "errors": errors[:10],
            "trust": "STATIC_SOURCE_GRAPH_ONLY",
        }

    def classify(self, changes: list[dict[str, Any]]) -> dict[str, Any]:
        if not isinstance(changes, list) or not changes:
            return {"success": False, "tier": 3, "classification": "TIER_3_FAIL_CLOSED",
                    "reason": "no_valid_change_manifest"}
        paths = self._paths(changes)
        if not paths:
            return {"success": False, "tier": 3, "classification": "TIER_3_FAIL_CLOSED",
                    "reason": "change_paths_missing"}
        tokens = set()
        for path in paths:
            tokens.update(re.findall(r"[a-z0-9]+", path))
        blast = self.symbol_blast_radius(changes)
        trust_sensitive = bool(tokens & _TRUST_TOKENS) or any(
            any(token in path for token in (
                "attestor", "attestation", "operator_approval",
                "capability_promotion", "production_promotion",
            ))
            for path in paths
        )
        core_sensitive = bool(tokens & _CORE_TOKENS) or blast["impact_count"] >= self.core_blast_radius
        if trust_sensitive:
            tier, label, reason = 3, "TIER_3_GLOBAL_TRUST_BOUNDARY", "trust_or_attestation_surface_changed"
        elif core_sensitive:
            tier, label, reason = 2, "TIER_2_CORE_OR_HIGH_BLAST_RADIUS", "core_logic_or_high_blast_radius"
        else:
            tier, label, reason = 1, "TIER_1_BOUNDED_LOW_RISK", "bounded_leaf_change"
        return {
            "success": True,
            "tier": tier,
            "classification": label,
            "reason": reason,
            "paths": sorted(set(paths)),
            "symbol_blast_radius": blast,
            "local_free_experimentation": True,
            "global_auto_promotion": False,
        }

    @staticmethod
    def promotion_tier(classification: dict[str, Any], mode: str = "global") -> str:
        if not isinstance(classification, dict) or classification.get("success") is not True:
            return "BLOCKED_FAIL_CLOSED"
        tier = classification.get("tier")
        if mode not in {"global", "local"}:
            return "BLOCKED_INVALID_MODE"
        if tier == 3:
            return "TIER_3_SIGNED_APPROVAL_AND_ATTESTATION_REQUIRED"
        if tier == 2:
            return "TIER_2_EXPLICIT_APPROVAL_REQUIRED"
        if tier == 1 and mode == "local":
            return "TIER_1_LOCAL_EXPERIMENT_ONLY"
        if tier == 1:
            return "TIER_1_BOUNDED_POLICY_GATED_PROMOTION"
        return "BLOCKED_UNKNOWN_RISK"
