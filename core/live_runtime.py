from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path, PurePosixPath
from typing import Any

from core.evolution.controller import EvolutionController
from core.phase36.local_diagnostics import LocalCandidateDiagnostics
from core.phase36.staging import CandidateStagingManager
from core.self_awareness.runtime_adapter import SelfAwarenessRuntimeAdapter
from core.evolution.resource_governor import ResourceGovernor
from core.evolution.approval import EvolutionApprovalManager
from core.evolution.dashboard_report import EvolutionDashboardReport
from core.evolution.verified_patch_pipeline import VerifiedPatchPipeline


class PIKALiveRuntime:
    """Continuous PIKA session coordinator.

    This layer joins the existing Brain, persistent Memory, Evolution cycle,
    Phase 36 candidate staging, and explicitly acknowledged local diagnostics.
    It never writes a staged candidate into the live source tree and never
    enables automatic execution or promotion.
    """

    def __init__(
        self,
        root: str | Path | None = None,
        *,
        brain: Any = None,
        memory: Any = None,
        evolution: EvolutionController | None = None,
        staging: CandidateStagingManager | None = None,
        diagnostics: LocalCandidateDiagnostics | None = None,
        attestor_policy: Any = None,
        result_runner: Any = None,
        result_attestor_config: str | Path | None = None,
        trusted_test_paths: list[str] | None = None,
        autonomous_policy_path: str | Path | None = None,
        autonomous_policy_trust_config: str | Path | None = None,
        capability_rollback_root: str | Path | None = None,
        result_runner_error: str | None = None,
        allow_external_synthesis: bool = False,
    ) -> None:
        self.root = Path(root or Path(__file__).resolve().parents[1]).expanduser().resolve()
        if not self.root.is_dir():
            raise ValueError(f"PIKA project root does not exist: {self.root}")
        self.brain = brain
        self.memory = memory
        self.attestor_policy = (
            attestor_policy if attestor_policy is not None
            else getattr(brain, "attestor_policy", None)
        )
        self.evolution = evolution or EvolutionController(self.root)
        self.resource_governor = getattr(
            self.evolution, "resource_governor", None
        ) or ResourceGovernor(self.root)
        self.self_awareness = getattr(
            self.evolution, "self_awareness", None
        ) or SelfAwarenessRuntimeAdapter(self.root)
        self.staging = staging or CandidateStagingManager(self.root)
        self.diagnostics = diagnostics or LocalCandidateDiagnostics(self.root)
        self.result_runner = result_runner
        self.result_attestor_config = str(result_attestor_config) if result_attestor_config else None
        self.trusted_test_paths = list(trusted_test_paths or [])
        self.autonomous_policy_path = str(autonomous_policy_path) if autonomous_policy_path else None
        self.autonomous_policy_trust_config = (
            str(autonomous_policy_trust_config) if autonomous_policy_trust_config else None
        )
        self.capability_rollback_root = str(capability_rollback_root) if capability_rollback_root else None
        self.result_runner_error = result_runner_error
        self._evolution_lock = threading.Lock()
        self._native_cognition = None
        self._body_task_router = None
        self.uncertainty_ledger = getattr(
            self.evolution, "uncertainty_ledger",
            getattr(self.self_awareness, "uncertainty_ledger", None),
        )
        from memory.manager import MemoryManager
        from core.memory.version_registry import MemoryVersionRegistry
        from core.evolution.strategy_weights import StrategyWeightManager
        from core.evolution.consolidation_scheduler import ConsolidationScheduler

        self.memory_manager = (
            memory if callable(getattr(memory, "remember_knowledge", None))
            and callable(getattr(memory, "stats", None))
            else MemoryManager(self.root / "data" / "memory.json")
        )
        self.version_registry = MemoryVersionRegistry(
            self.memory_manager,
            root=self.root,
            uncertainty_ledger=self.uncertainty_ledger,
        )
        self.strategy_weight_manager = StrategyWeightManager(self.memory_manager)
        from core.memory.concept_graph import AssociativeConceptGraph
        from core.cognition.htn_planner import HTNPlanner
        self.concept_graph = AssociativeConceptGraph(
            self.root / "data" / "associative_concept_graph.json",
            version_registry=self.version_registry,
        )
        research_claims = self.list_research_claims(limit=200)
        knowledge_store = (
            {"claims": research_claims.get("claims", [])}
            if research_claims.get("success") is True else None
        )
        self.concept_graph.sync_from_runtime(
            self.memory_manager,
            knowledge_store=knowledge_store,
            uncertainty_ledger=self.uncertainty_ledger,
        )
        self.htn_planner = HTNPlanner(
            strategy_weight_manager=self.strategy_weight_manager,
            concept_graph=self.concept_graph,
        )
        if self.brain is not None:
            planner = getattr(self.brain, "planner", None)
            if planner is not None:
                try:
                    planner.htn_planner = self.htn_planner
                except (AttributeError, TypeError):
                    pass
            task_analyzer = getattr(self.brain, "task_analyzer", None)
            if task_analyzer is not None:
                try:
                    task_analyzer.concept_graph = self.concept_graph
                except (AttributeError, TypeError):
                    pass
            knowledge_extractor = getattr(self.brain, "native_engineering_knowledge", None)
            if knowledge_extractor is not None:
                try:
                    knowledge_extractor.concept_graph = self.concept_graph
                except (AttributeError, TypeError):
                    pass
        self.consolidation_scheduler = ConsolidationScheduler(
            self.root,
            memory_manager=self.memory_manager,
            version_registry=self.version_registry,
            strategy_weight_manager=self.strategy_weight_manager,
            uncertainty_ledger=self.uncertainty_ledger,
            resource_governor=self.resource_governor,
            evidence_verifier=getattr(self.attestor_policy, "verify", None),
        )
        self.memory_manager.version_registry = self.version_registry
        try:
            self.staging.version_registry = self.version_registry
        except (AttributeError, TypeError):
            # Test doubles and alternate staging adapters need not expose hooks.
            pass
        try:
            self.evolution.memory_manager = self.memory_manager
            self.evolution.version_registry = self.version_registry
            self.evolution.strategy_weight_manager = self.strategy_weight_manager
            verified_memory = getattr(self.evolution, "verified_memory", None)
            if verified_memory is not None:
                verified_memory.version_registry = self.version_registry
            discovery = getattr(self.evolution, "discovery", None)
            discovery_staging = getattr(discovery, "staging", None)
            if discovery_staging is not None:
                discovery_staging.version_registry = self.version_registry
        except (AttributeError, TypeError):
            pass
        try:
            self.self_awareness.strategy_weight_manager = self.strategy_weight_manager
        except (AttributeError, TypeError):
            pass
        decision_engine = getattr(self.brain, "decision_engine", None)
        if decision_engine is not None:
            try:
                decision_engine.strategy_weight_manager = self.strategy_weight_manager
                decision_engine.version_registry = self.version_registry
            except (AttributeError, TypeError):
                pass
        self.allow_external_synthesis = bool(
            allow_external_synthesis or os.getenv("PIKA_ENABLE_EXTERNAL_SYNTHESIS") == "1"
        )
        knowledge_root = Path(getattr(
            self.evolution, "knowledge", self.root / "PIKA_KNOWLEDGE"
        )).expanduser().resolve()
        self.verified_patch_pipeline = VerifiedPatchPipeline(
            self.root,
            knowledge_dir=knowledge_root,
            resource_governor=self.resource_governor,
            uncertainty_ledger=self.uncertainty_ledger,
            allow_external_synthesis=self.allow_external_synthesis,
        )
        self.dashboard = EvolutionDashboardReport(knowledge_root)
        self.approvals = EvolutionApprovalManager(
            self.root, self.verified_patch_pipeline.engine.candidates
        )

    @classmethod
    def build(
        cls,
        root: str | Path | None = None,
        *,
        attestor_policy: Any = None,
        result_attestor_config: str | Path | None = None,
        result_attestor_url: str | None = None,
        result_attestor_token_file: str | Path | None = None,
        result_attestor_backend_id: str | None = None,
        replay_journal: str | Path | None = None,
        trusted_test_paths: list[str] | None = None,
        autonomous_policy_path: str | Path | None = None,
        autonomous_policy_trust_config: str | Path | None = None,
        capability_rollback_root: str | Path | None = None,
        allow_external_synthesis: bool = False,
    ) -> "PIKALiveRuntime":
        project_root = Path(root or Path(__file__).resolve().parents[1]).expanduser().resolve()
        os.environ.setdefault("PIKA_KNOWLEDGE_DIR", str(project_root / "PIKA_KNOWLEDGE"))

        from core.brain import PIKABrain
        from core.planner import Planner
        from core.runtime import create_runtime, create_tool_runtime
        from memory.manager import MemoryManager
        from evaluation.evaluator import Evaluator
        from learning.experience import ExperienceEngine

        result_attestor_config = result_attestor_config or os.getenv("PIKA_RESULT_ATTESTOR_CONFIG")
        result_attestor_url = result_attestor_url or os.getenv("PIKA_RESULT_ATTESTOR_URL")
        result_attestor_token_file = result_attestor_token_file or os.getenv("PIKA_RESULT_ATTESTOR_TOKEN_FILE")
        result_attestor_backend_id = result_attestor_backend_id or os.getenv("PIKA_RESULT_ATTESTOR_BACKEND_ID")
        replay_journal = replay_journal or os.getenv("PIKA_RESULT_ATTESTATION_REPLAY_JOURNAL")
        autonomous_policy_path = autonomous_policy_path or os.getenv("PIKA_AUTONOMOUS_CAPABILITY_POLICY")
        autonomous_policy_trust_config = (
            autonomous_policy_trust_config or os.getenv("PIKA_AUTONOMOUS_POLICY_TRUST_CONFIG")
        )
        capability_rollback_root = capability_rollback_root or os.getenv("PIKA_CAPABILITY_ROLLBACK_ROOT")

        if trusted_test_paths is None:
            raw_tests = os.getenv("PIKA_TRUSTED_TEST_PATHS", "")
            if raw_tests:
                try:
                    decoded_tests = json.loads(raw_tests)
                    trusted_test_paths = decoded_tests if isinstance(decoded_tests, list) else []
                except json.JSONDecodeError:
                    trusted_test_paths = [item.strip() for item in raw_tests.split(",") if item.strip()]
            else:
                trusted_test_paths = []

        memory = MemoryManager(project_root / "data" / "memory.json")
        brain = PIKABrain(
            router=create_runtime(project_root),
            memory=memory,
            planner=Planner(),
            evaluator=Evaluator(),
            experience=ExperienceEngine(),
            tool_runtime=create_tool_runtime(project_root / "workspace"),
            max_retries=2,
            attestor_policy=attestor_policy,
        )
        evolution = EvolutionController(project_root)
        result_runner = None
        result_runner_error = None
        runner_config = {
            "result_attestor_config": result_attestor_config,
            "attestor_url": result_attestor_url,
            "attestor_token_file": result_attestor_token_file,
            "attestor_backend_id": result_attestor_backend_id,
            "replay_journal": replay_journal,
        }
        if any(runner_config.values()):
            missing = sorted(key for key, value in runner_config.items() if not value)
            if missing:
                result_runner_error = "INCOMPLETE_RESULT_ATTESTOR_CONFIGURATION:" + ",".join(missing)
            else:
                try:
                    result_runner = evolution.create_result_attested_runner(**runner_config)
                except Exception as exc:
                    result_runner_error = f"RESULT_ATTESTOR_CONFIGURATION_REJECTED:{type(exc).__name__}"

        return cls(
            project_root, brain=brain, memory=memory, evolution=evolution,
            attestor_policy=attestor_policy, result_runner=result_runner,
            result_attestor_config=result_attestor_config,
            trusted_test_paths=trusted_test_paths,
            autonomous_policy_path=autonomous_policy_path,
            autonomous_policy_trust_config=autonomous_policy_trust_config,
            capability_rollback_root=capability_rollback_root,
            result_runner_error=result_runner_error,
            allow_external_synthesis=allow_external_synthesis,
        )

    def _read_knowledge_report(self, filename: str) -> dict[str, Any]:
        path = self.root / "PIKA_KNOWLEDGE" / filename
        if path.is_symlink() or not path.is_file():
            return {}
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            return {}
        return value if isinstance(value, dict) else {}

    def _run_verified_self_improvement(self) -> dict[str, Any]:
        """Generate and re-check source-backed improvement hypotheses every cycle."""
        try:
            from core.native_cognition import NativeCognitionEngine
            from core.verified_self_improvement import VerifiedSelfImprovement

            if self._native_cognition is None:
                self._native_cognition = NativeCognitionEngine(
                    self.root,
                    uncertainty_ledger=self.uncertainty_ledger,
                )
            self.verified_patch_pipeline.impact_planner = self._native_cognition.test_impact_planner
            analysis = self._native_cognition.analyze_self()
            planner = VerifiedSelfImprovement(self.root)
            plan = planner.build_plan()
            proposal_count = len(plan.get("proposals", [])) if isinstance(plan, dict) else 0
            verification = (
                planner.verify_plan() if proposal_count else {
                    "success": False,
                    "valid": False,
                    "state": "NO_ELIGIBLE_PROPOSALS",
                    "errors": ["No source-backed proposal was eligible for verification."],
                }
            )
            report = {
                "schema": "pika.live.verified_self_improvement_cycle.v1",
                "analysis_mode": analysis.get("mode"),
                "python_files_analyzed": analysis.get("metrics", {}).get("python_files_analyzed", 0),
                "static_findings": len(analysis.get("findings", [])),
                "native_hypotheses": analysis.get("hypothesis_count", 0),
                "hypotheses": analysis.get("hypotheses", []) if isinstance(analysis.get("hypotheses"), list) else [],
                "plan_path": plan.get("plan_path"),
                "proposal_count": proposal_count,
                "plan_status": plan.get("plan_status"),
                "verification": verification,
                "live_source_modified": False,
                "downloaded_source_executed": False,
                "automatic_learning_admission": False,
                "promotion": "BLOCKED_PENDING_INDEPENDENT_EVIDENCE_AND_OWNER_POLICY",
            }
        except Exception as exc:
            report = {
                "schema": "pika.live.verified_self_improvement_cycle.v1",
                "success": False,
                "error_type": type(exc).__name__,
                "live_source_modified": False,
                "downloaded_source_executed": False,
                "promotion": "BLOCKED",
            }
        self._atomic_report(
            self.root / "PIKA_KNOWLEDGE" / "VERIFIED_SELF_IMPROVEMENT_CYCLE.json",
            report,
        )
        return report

    def _has_attested_bundle_report(self, bundle_id: str, manifest_sha256: str) -> bool:
        report_root = self.root / "PIKA_KNOWLEDGE" / "CAPABILITY_EVALUATIONS"
        if report_root.is_symlink() or not report_root.is_dir():
            return False
        for path in report_root.glob("*.json"):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                if path.stat().st_size > 2_000_000:
                    continue
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError, RecursionError):
                continue
            if (
                isinstance(data, dict)
                and data.get("schema") == "pika.phase50.capability-delta.v1"
                and data.get("bundle_id") == bundle_id
                and data.get("bundle_manifest_sha256") == manifest_sha256
                and data.get("evidence_class") == "INDEPENDENT_OS_RESULT_ATTESTATION"
            ):
                return True
        return False

    def _run_capability_pipeline(self) -> dict[str, Any]:
        """Verify staged bundles and evaluate at most one new bundle per live cycle."""
        bundle_engine = getattr(self.evolution, "capability_bundles", None)
        list_bundles = getattr(bundle_engine, "list_staged_bundles", None)
        if not callable(list_bundles):
            report = {
                "schema": "pika.live.capability_pipeline.v1",
                "state": "CAPABILITY_ENGINE_UNAVAILABLE",
                "staged_bundle_count": 0,
                "verified_bundle_count": 0,
                "evaluations": [],
                "live_source_modified": False,
                "promotion": "BLOCKED",
            }
            self._atomic_report(
                self.root / "PIKA_KNOWLEDGE" / "CAPABILITY_AUTONOMOUS_PIPELINE.json",
                report,
            )
            return report
        listing = list_bundles(limit=100)
        items = listing.get("items", []) if isinstance(listing, dict) else []
        report: dict[str, Any] = {
            "schema": "pika.live.capability_pipeline.v1",
            "staged_bundle_count": len(items),
            "verified_bundle_count": sum(
                item.get("verified") is True for item in items
                if isinstance(item, dict)
            ),
            "evaluations": [],
            "runner": (
                self.result_runner.status()
                if self.result_runner is not None and callable(getattr(self.result_runner, "status", None))
                else {"available": False, "error": self.result_runner_error or "NOT_CONFIGURED"}
            ),
            "trusted_test_paths_configured": bool(self.trusted_test_paths),
            "automatic_promotion_policy_configured": bool(
                self.autonomous_policy_path and self.autonomous_policy_trust_config
                and self.capability_rollback_root
            ),
            "live_source_modified": False,
        }
        if self.result_runner is None or not self.trusted_test_paths:
            report["state"] = (
                "WAITING_FOR_PINNED_RESULT_ATTESTOR"
                if self.result_runner is None
                else "WAITING_FOR_EXPLICIT_TRUSTED_TEST_PATHS"
            )
            self._atomic_report(
                self.root / "PIKA_KNOWLEDGE" / "CAPABILITY_AUTONOMOUS_PIPELINE.json",
                report,
            )
            return report

        attempted = False
        for item in items:
            bundle_id = item.get("bundle_id")
            if item.get("verified") is not True or not isinstance(bundle_id, str):
                continue
            if item.get("internal_dependency_gaps") or item.get("external_dependencies"):
                report["evaluations"].append({
                    "bundle_id": bundle_id,
                    "state": "BLOCKED_UNRESOLVED_DEPENDENCIES",
                })
                continue
            manifest_sha = item.get("manifest_sha256")
            if not isinstance(manifest_sha, str) or self._has_attested_bundle_report(bundle_id, manifest_sha):
                continue
            if attempted:
                break
            attempted = True
            try:
                evaluation = self.evolution.evaluate_capability_bundle_attested(
                    bundle_id,
                    trusted_test_paths=self.trusted_test_paths,
                    result_runner=self.result_runner,
                    timeout=120,
                    repetitions=3,
                )
                outcome: dict[str, Any] = {
                    "bundle_id": bundle_id,
                    "evaluation": evaluation,
                    "state": evaluation.get("decision", "EVALUATION_COMPLETED"),
                }
                if (
                    evaluation.get("success") is True
                    and evaluation.get("decision") == "FUNCTIONAL_CAPABILITY_ADDITION_RESULT_ATTESTED"
                ):
                    if (
                        self.autonomous_policy_path
                        and self.autonomous_policy_trust_config
                        and self.capability_rollback_root
                        and self.result_attestor_config
                    ):
                        prepared = self.evolution.prepare_capability_promotion(
                            bundle_id,
                            report_path=evaluation["report_path"],
                            result_attestor_config=self.result_attestor_config,
                            rollback_root=self.capability_rollback_root,
                        )
                        promoted = self.evolution.promote_capability_bundle_autonomously(
                            plan_path=prepared["plan_path"],
                            policy_path=self.autonomous_policy_path,
                            policy_trust_config=self.autonomous_policy_trust_config,
                            result_attestor_config=self.result_attestor_config,
                            result_runner=self.result_runner,
                            rollback_root=self.capability_rollback_root,
                        )
                        outcome["promotion"] = promoted
                        outcome["state"] = promoted.get("state", "PROMOTION_ATTEMPTED")
                    else:
                        outcome["promotion"] = (
                            "PENDING_OWNER_SIGNED_STANDING_POLICY_AND_EXTERNAL_ROLLBACK_STORAGE"
                        )
                report["evaluations"].append(outcome)
            except Exception as exc:
                report["evaluations"].append({
                    "bundle_id": bundle_id,
                    "state": "EVALUATION_OR_PROMOTION_REJECTED",
                    "error_type": type(exc).__name__,
                })
        report["state"] = "EVALUATION_ATTEMPTED" if attempted else "NO_NEW_VERIFIED_BUNDLE_READY"
        self._atomic_report(
            self.root / "PIKA_KNOWLEDGE" / "CAPABILITY_AUTONOMOUS_PIPELINE.json",
            report,
        )
        return report

    def _live_observations(self) -> list[dict[str, Any]]:
        import json
        path = self.root / "PIKA_KNOWLEDGE" / "EXPERIENCE_MEMORY.jsonl"
        rows: list[dict[str, Any]] = []
        if not path.is_file():
            return rows
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines()[-2000:]:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            obs = row.get("observation") if isinstance(row, dict) else None
            if isinstance(obs, dict) and obs.get("kind") == "brain_execution" and obs.get("origin") == "live":
                rows.append(row)
        return rows

    @staticmethod
    def _atomic_report(path: Path, data: dict[str, Any]) -> None:
        import json
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(path.suffix + ".tmp")
        temp.write_text(json.dumps(data, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
        temp.replace(path)

    def evolve(self) -> dict[str, Any]:
        """Serialize heartbeat and manual evolution requests into one cycle."""
        with self._evolution_lock:
            with self.resource_governor.workload("live_evolution"):
                return self._evolve_once()

    def _evolve_once(self) -> dict[str, Any]:
        """Run observe/reflect/plan plus evidence-backed improvement analysis.

        This closes the continuous cognition loop without claiming that analysis
        is source repair or that unverified observations are trusted knowledge.
        """
        from collections import defaultdict
        from statistics import fmean, median
        from core.evolution.diagnostic_analysis import analyze_rows

        result = self.evolution.cycle()
        result["self_awareness"] = result.get(
            "self_awareness",
            self.self_awareness._last_refresh or self.self_awareness.engine.status(),
        )
        result["capability_map"] = result.get(
            "capability_map", self.self_awareness.capability_map()
        )
        result["uncertainty"] = result.get(
            "uncertainty", self.self_awareness.uncertainty_snapshot()
        )
        result["resource_governor"] = self.resource_governor.snapshot()
        result["resource_throttle"] = self.resource_governor.throttle("live_evolution")
        rows = self._live_observations()
        observations = [row.get("observation", {}) for row in rows]
        diagnostics = analyze_rows(rows)

        strategy_rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
        latency_rows: dict[str, list[float]] = defaultdict(list)
        evaluation_values: dict[str, int] = {"passed": 0, "failed": 0, "missing": 0}
        outcome_values: dict[str, int] = {"SUCCEEDED": 0, "FAILED": 0, "ERROR": 0, "INCOMPLETE": 0}
        for obs in observations:
            strategy = str(obs.get("strategy") or "unknown")[:80]
            strategy_rows[strategy].append(obs)
            value = obs.get("latency_ms")
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
                latency_rows[strategy].append(float(value))
            evaluation = obs.get("evaluation_passed")
            if evaluation is True:
                evaluation_values["passed"] += 1
            elif evaluation is False:
                evaluation_values["failed"] += 1
            else:
                evaluation_values["missing"] += 1
            outcome = obs.get("outcome_status")
            if outcome in outcome_values:
                outcome_values[outcome] += 1

        strategy_report = {
            "schema": "pika.live.strategy_reliability.v1",
            "events_analyzed": len(observations),
            "strategies": {},
            "policy": "Descriptive live telemetry only; correlation is not causation and no strategy is automatically changed.",
        }
        latency_report = {
            "schema": "pika.live.latency_profile.v1",
            "events_analyzed": sum(len(v) for v in latency_rows.values()),
            "strategies": {},
            "policy": "Descriptive latency statistics only; no provider/model setting is changed automatically.",
        }
        for strategy, items in strategy_rows.items():
            completed = [x for x in items if x.get("outcome_status") in {"SUCCEEDED", "FAILED", "ERROR"}]
            successes = sum(x.get("outcome_status") == "SUCCEEDED" for x in completed)
            strategy_report["strategies"][strategy] = {
                "events": len(items),
                "completed": len(completed),
                "successes": successes,
                "failures_or_errors": sum(x.get("outcome_status") in {"FAILED", "ERROR"} for x in completed),
                "incomplete": sum(x.get("outcome_status") == "INCOMPLETE" for x in items),
                "success_rate": round(successes / len(completed), 4) if completed else None,
            }
        for strategy, values in latency_rows.items():
            latency_report["strategies"][strategy] = {
                "count": len(values),
                "mean_ms": round(fmean(values), 3),
                "median_ms": round(median(values), 3),
                "max_ms": round(max(values), 3),
            }

        coverage_report = {
            "schema": "pika.live.evaluation_coverage.v1",
            "events_analyzed": len(observations),
            "evaluation_status_counts": evaluation_values,
            "outcome_status_counts": outcome_values,
            "missing_evaluation_event_ids": [
                obs.get("event_id") for obs in observations if obs.get("evaluation_passed") is None
            ][:100],
            "policy": "Missing evaluation evidence is surfaced; historical outcomes are never guessed or rewritten.",
        }

        knowledge = self.root / "PIKA_KNOWLEDGE"
        self._atomic_report(knowledge / "DIAGNOSTIC_ANALYSIS.json", diagnostics)
        self._atomic_report(knowledge / "STRATEGY_RELIABILITY.json", strategy_report)
        self._atomic_report(knowledge / "LATENCY_PROFILE.json", latency_report)
        self._atomic_report(knowledge / "EVALUATION_COVERAGE.json", coverage_report)

        goal_work = {
            "diagnose_recent_brain_failures": "ANALYSIS_GENERATED" if diagnostics.get("events_analyzed") else "WAITING_FOR_LIVE_EVIDENCE",
            "review_strategy_reliability": "PROFILE_GENERATED" if len(observations) >= 5 else "COLLECTING_LIVE_EVIDENCE",
            "complete_execution_evaluation_evidence": "GAPS_IDENTIFIED" if evaluation_values["missing"] else ("EVIDENCE_CAPTURED" if observations else "WAITING_FOR_LIVE_EVIDENCE"),
            "profile_high_latency_strategies": "PROFILE_GENERATED" if sum(len(v) for v in latency_rows.values()) >= 5 else "COLLECTING_LIVE_EVIDENCE",
        }
        work_report = {
            "schema": "pika.live.evolution_work_report.v1",
            "live_events_analyzed": len(observations),
            "goal_work": goal_work,
            "reports": ["DIAGNOSTIC_ANALYSIS.json", "STRATEGY_RELIABILITY.json", "LATENCY_PROFILE.json", "EVALUATION_COVERAGE.json"],
            "execution_policy": "READ_ONLY_ANALYSIS_ONLY_NO_SOURCE_MODIFICATION_OR_GOAL_AUTOMATION",
        }
        self._atomic_report(knowledge / "EVOLUTION_WORK_REPORT.json", work_report)
        result["live_analysis"] = {
            **work_report,
            "strategy_reliability": strategy_report,
            "diagnostic_analysis": diagnostics,
            "latency_profile": latency_report,
            "evaluation_coverage": coverage_report,
            "strategy_weight_snapshot": self.strategy_weight_manager.snapshot(),
            "memory_versioning": self.version_registry.summary(),
        }
        result["verified_self_improvement"] = self._run_verified_self_improvement()
        result["verified_patch_pipeline"] = self._run_phase60_hypotheses(
            result["verified_self_improvement"].get("hypotheses", [])
        )
        result["capability_pipeline"] = self._run_capability_pipeline()
        result["evolution_dashboard"] = self.dashboard.build()
        return result


    def dispatch_body_task(self, task: dict[str, Any]) -> dict[str, Any]:
        """Dispatch only allow-listed PC-body actions and persist every audit row."""
        from core.host.body_task_router import BodyTaskRouter
        from core.host.pc_body import PCBodyRuntime

        if self._body_task_router is None:
            body = PCBodyRuntime(self.root)
            audit_path = (
                self.root / "data" / "body_task_audit" / "events.jsonl"
            )
            self._body_task_router = BodyTaskRouter(body, audit_path=audit_path)
        return self._body_task_router.dispatch(task)

    def verify_body_task_audit_journal(self) -> dict[str, Any]:
        """Verify the durable audit journal, initializing its configured path if needed."""
        if self._body_task_router is None:
            from core.host.body_task_router import BodyTaskRouter
            from core.host.pc_body import PCBodyRuntime

            self._body_task_router = BodyTaskRouter(
                PCBodyRuntime(self.root),
                audit_path=self.root / "data" / "body_task_audit" / "events.jsonl",
            )
        return self._body_task_router.verify_audit_journal()

    def verify_attestor_deployment(self) -> dict[str, Any]:
        """Fail-closed deployment check for the independent global attestor.

        No local execution path is selected here. When global attested mode is
        requested, any missing deployment prerequisite blocks attested work.
        """
        import hashlib
        import json
        import re
        import stat
        import urllib.request
        from urllib.parse import urlsplit, urlunsplit
        from core.phase36.remote_backend import HttpResultAttestationBackend
        from core.phase36.result_attestation import (
            ResultBoundSandboxRunner,
            RunAttestationReplayGuard,
            RunResultAttestationTrustPolicy,
        )

        truthy = {"1", "true", "yes", "required", "enforced"}
        global_requested = os.getenv("PIKA_GLOBAL_ATTESTED_MODE", "").strip().lower() in truthy
        configured_names = (
            "PIKA_RESULT_ATTESTOR_CONFIG",
            "PIKA_RESULT_ATTESTOR_URL",
            "PIKA_RESULT_ATTESTOR_TOKEN_FILE",
            "PIKA_RESULT_ATTESTOR_BACKEND_ID",
            "PIKA_RESULT_ATTESTATION_REPLAY_JOURNAL",
        )
        any_configured = any(os.getenv(name) for name in configured_names)
        requested = global_requested or any_configured
        if not requested:
            return {
                "success": True,
                "state": "NOT_REQUESTED",
                "global_attested_mode_requested": False,
                "fallback_allowed": True,
                "checks": {},
                "errors": [],
            }

        checks: dict[str, bool] = {
            "runner_available": False,
            "backend_identity": False,
            "service_reachable": False,
            "pinned_public_key": False,
            "approver_attestor_key_separation": False,
            "replay_nonce_store_persistent": False,
            "runner_image_digest": False,
            "network_isolation": False,
        }
        details: dict[str, Any] = {}
        errors: list[str] = []
        runner = self.result_runner
        if runner is None:
            errors.append("GLOBAL_ATTESTED_MODE_REQUIRES_CONFIGURED_RESULT_RUNNER")
        else:
            try:
                runner_status = runner.status()
                backend = getattr(runner, "backend", None)
                trust_policy = getattr(runner, "trust_policy", None)
                replay_guard = getattr(runner, "replay_guard", None)
                checks["runner_available"] = bool(
                    isinstance(runner, ResultBoundSandboxRunner)
                    and getattr(runner, "available", False)
                    and isinstance(runner_status, dict)
                    and runner_status.get("local_execution_fallback") is False
                )
                checks["backend_identity"] = isinstance(
                    backend, HttpResultAttestationBackend
                )
                checks["pinned_public_key"] = isinstance(
                    trust_policy, RunResultAttestationTrustPolicy
                )
                replay_guard_is_real = isinstance(
                    replay_guard, RunAttestationReplayGuard
                )
                backend_id = getattr(backend, "backend_id", None)
                expected_backend = (
                    os.getenv("PIKA_RESULT_ATTESTOR_BACKEND_ID") or backend_id
                )
                checks["backend_identity"] = checks["backend_identity"] and bool(
                    isinstance(backend_id, str)
                    and backend_id
                    and expected_backend == backend_id
                    and runner_status.get("backend_id") == backend_id
                )
                endpoint = getattr(backend, "endpoint", None)
                if isinstance(endpoint, str):
                    parsed = urlsplit(endpoint)
                    if (
                        parsed.scheme == "https"
                        and parsed.hostname
                        and parsed.username is None
                        and parsed.password is None
                    ):
                        health_url = urlunsplit((
                            parsed.scheme, parsed.netloc, "/health", "", ""
                        ))
                        request = urllib.request.Request(
                            health_url,
                            headers={"Accept": "application/json"},
                            method="GET",
                        )
                        with urllib.request.urlopen(request, timeout=5) as response:
                            health_raw = response.read(65537)
                            if response.status == 200 and len(health_raw) <= 65536:
                                health = json.loads(health_raw.decode("utf-8"))
                                if isinstance(health, dict):
                                    details["service"] = {
                                        key: health.get(key) for key in (
                                            "status", "backend_id", "attestor_id",
                                            "integration_type", "runtime",
                                            "runner_image", "runner_image_digest_pinned",
                                            "public_key_sha256",
                                            "replay_nonce_store_persistent",
                                            "network_isolation",
                                        )
                                    }
                                    checks["service_reachable"] = health.get("status") == "ready"
                                    checks["backend_identity"] = checks["backend_identity"] and (
                                        health.get("backend_id") == backend_id
                                        and health.get("integration_type")
                                        == "core.phase36.remote_backend.HttpResultAttestationBackend"
                                    )
                                    checks["runner_image_digest"] = bool(
                                        health.get("runner_image_digest_pinned") is True
                                        and isinstance(health.get("runner_image"), str)
                                        and re.search(
                                            r"@sha256:[0-9a-f]{64}$",
                                            health.get("runner_image", ""),
                                        )
                                    )
                                    checks["network_isolation"] = (
                                        health.get("network_isolation") == "none"
                                        and health.get("runtime") == "rootless-podman"
                                    )
                                    checks["replay_nonce_store_persistent"] = (
                                        health.get("replay_nonce_store_persistent") is True
                                    )
                                    trusted = getattr(trust_policy, "_trusted", {})
                                    attestor_id = health.get("attestor_id")
                                    trusted_entry = (
                                        trusted.get(attestor_id)
                                        if isinstance(trusted, dict)
                                        and isinstance(attestor_id, str)
                                        else None
                                    )
                                    key_hex = (
                                        trusted_entry.get("public_key_hex")
                                        if isinstance(trusted_entry, dict)
                                        else None
                                    )
                                    if isinstance(key_hex, str):
                                        try:
                                            key_bytes = bytes.fromhex(key_hex)
                                            expected_fingerprint = hashlib.sha256(
                                                key_bytes
                                            ).hexdigest()
                                            checks["pinned_public_key"] = (
                                                checks["pinned_public_key"]
                                                and len(key_bytes) == 32
                                                and expected_fingerprint
                                                == health.get("public_key_sha256")
                                                and backend_id in trusted_entry.get(
                                                    "backend_ids", ()
                                                )
                                            )
                                        except ValueError:
                                            checks["pinned_public_key"] = False
                details["runner"] = runner_status

                guard_path = getattr(replay_guard, "path", None)
                guard_root = getattr(replay_guard, "project_root", None)
                if replay_guard_is_real and guard_path is not None and guard_root is not None:
                    path = Path(guard_path)
                    parent = path.parent
                    try:
                        path.relative_to(Path(guard_root).resolve())
                        outside_project = False
                    except ValueError:
                        outside_project = True
                    safe = (
                        outside_project
                        and parent.is_dir()
                        and not path.is_symlink()
                        and not parent.is_symlink()
                    )
                    if safe and os.name == "posix":
                        safe = not (stat.S_IMODE(parent.stat().st_mode) & 0o077)
                    elif safe and os.name == "nt":
                        from core.windows_acl import is_owner_only_acl
                        safe = is_owner_only_acl(parent)
                    checks["replay_nonce_store_persistent"] = (
                        checks["replay_nonce_store_persistent"] and safe
                    )
                else:
                    checks["replay_nonce_store_persistent"] = False

                approval_config = os.getenv("PIKA_OPERATOR_APPROVAL_TRUST_CONFIG")
                if approval_config and isinstance(trust_policy, object):
                    from core.phase36.operator_approval import (
                        load_operator_approval_trust_policy,
                    )
                    approval_policy = load_operator_approval_trust_policy(
                        approval_config,
                        project_root=self.root,
                        purpose="PRODUCTION_PROMOTION",
                    )
                    operator_keys = set(getattr(approval_policy, "_keys", {}).values())
                    attestor_keys = set()
                    trusted = getattr(trust_policy, "_trusted", {})
                    if isinstance(trusted, dict):
                        for entry in trusted.values():
                            if isinstance(entry, dict):
                                try:
                                    attestor_keys.add(
                                        bytes.fromhex(entry.get("public_key_hex", ""))
                                    )
                                except (TypeError, ValueError):
                                    continue
                    checks["approver_attestor_key_separation"] = bool(
                        operator_keys and attestor_keys
                        and operator_keys.isdisjoint(attestor_keys)
                    )
                    details["operator_approval_purpose"] = approval_policy.purpose
            except Exception as exc:
                errors.append(f"DEPLOYMENT_CHECK_ERROR:{type(exc).__name__}")
        for name, passed in checks.items():
            if not passed:
                errors.append("CHECK_FAILED:" + name)
        success = all(checks.values())
        return {
            "success": success,
            "state": "VERIFIED" if success else "BLOCKED_DEPLOYMENT_UNVERIFIED",
            "global_attested_mode_requested": global_requested,
            "fallback_allowed": not requested,
            "execution_mode": (
                "GLOBAL_ATTESTED_REQUIRED" if global_requested
                else "ATTESTED_MODE_CONFIGURED_BUT_NOT_ENFORCED"
            ),
            "checks": checks,
            "details": details,
            "errors": errors,
        }

    def _run_phase60_hypotheses(self, hypotheses: list[dict[str, Any]]) -> dict[str, Any]:
        """Prioritize ledger-backed failures and run at most one native-first proposal."""
        base = {
            "schema": "pika.phase60.closed_loop.v1",
            "synthesis_mode": self.verified_patch_pipeline.synthesis_mode,
            "external_ai_bypassed": self.verified_patch_pipeline.external_ai_bypassed,
            "live_source_modified": False,
            "promotion_allowed": False,
            "trust": "UNVERIFIED_LOCAL",
        }
        if not isinstance(hypotheses, list) or not hypotheses:
            return {**base, "attempted": 0, "staged": 0, "status": "NO_HYPOTHESES"}
        try:
            allowed, reason = self.resource_governor.can_run("phase60_synthesis")
            throttle = self.resource_governor.throttle("phase60_synthesis")
        except Exception as exc:
            return {**base, "attempted": 0, "staged": 0, "status": "RESOURCE_GOVERNOR_ERROR",
                    "reason": type(exc).__name__}
        if not allowed:
            return {**base, "attempted": 0, "staged": 0, "status": "THROTTLED",
                    "reason": reason, "resource_policy": throttle}

        try:
            snapshot = self.uncertainty_ledger.snapshot() if self.uncertainty_ledger else {}
        except Exception:
            snapshot = {}
        unknowns = snapshot.get("unresolved_unknowns", []) if isinstance(snapshot, dict) else []
        contradictions = snapshot.get("unresolved_contradictions", []) if isinstance(snapshot, dict) else []
        unresolved = []
        for collection in (unknowns, contradictions):
            if isinstance(collection, list):
                unresolved.extend(item for item in collection[:100] if isinstance(item, dict))
        ref_ids = {
            str(item.get("unknown_id") or item.get("contradiction_id"))
            for item in unresolved
            if item.get("unknown_id") or item.get("contradiction_id")
        }
        prioritized = []
        for item in hypotheses[:200]:
            if not isinstance(item, dict):
                continue
            finding = item.get("finding") if isinstance(item.get("finding"), dict) else {}
            explicit_ref = item.get("uncertainty_ref")
            source_path = finding.get("path") or item.get("target")
            matching = [
                row for row in unresolved
                if (row.get("unknown_id") or row.get("contradiction_id")) == explicit_ref
                or (source_path and row.get("path") == source_path)
            ]
            boost = 25 if isinstance(explicit_ref, str) and explicit_ref in ref_ids else (10 if matching else 0)
            severity = {"high": 3, "medium": 2, "low": 1}.get(finding.get("severity"), 0)
            prioritized.append((-(boost + severity), str(item.get("hypothesis_id", "")), {
                **item,
                "uncertainty_context": {
                    "source": "PHASE59_UNCERTAINTY_LEDGER",
                    "matched_refs": [
                        str(row.get("unknown_id") or row.get("contradiction_id"))
                        for row in matching[:10]
                    ],
                    "priority_boost": boost,
                    "unresolved_unknown_count": len(unknowns) if isinstance(unknowns, list) else 0,
                    "unresolved_contradiction_count": len(contradictions) if isinstance(contradictions, list) else 0,
                },
            }))
        prioritized.sort(key=lambda row: (row[0], row[1]))
        limit = max(1, min(1, int(throttle.get("batch_size", 1))))
        attempts = []
        for _score, _identity, hypothesis in prioritized[:limit]:
            attempts.append(self.verified_patch_pipeline.run_hypothesis(hypothesis))
        for attempt in attempts:
            staged = attempt.get("staged", {}) if isinstance(attempt, dict) else {}
            green = attempt.get("green", {}) if isinstance(attempt, dict) else {}
            if staged.get("success") is True:
                self.dashboard.record_candidate(
                    candidate_hash=staged["candidate_sha256"],
                    test_manifest_hash=staged["test_manifest_hash"],
                    fitness_report=green["fitness_gate"],
                    risk_classification=staged["risk_classification"],
                    attestation_report=None,
                    synthesis_mode=self.verified_patch_pipeline.synthesis_mode,
                    external_ai_bypassed=self.verified_patch_pipeline.external_ai_bypassed,
                    uncertainty_context=attempt.get("uncertainty_context", {}),
                )
            elif (
                isinstance(attempt, dict) and isinstance(attempt.get("patch"), dict)
                and isinstance(green, dict) and isinstance(green.get("fitness_gate"), dict)
                and isinstance(green.get("test_manifest_hash"), str)
                and isinstance(attempt["patch"].get("candidate_sha256"), str)
            ):
                from core.evolution.risk_classifier import EvolutionRiskClassifier
                risk = EvolutionRiskClassifier(project_root=self.root).classify(
                    [{"path": attempt["patch"].get("target", "")}]
                )
                self.dashboard.record_candidate(
                    candidate_hash=attempt["patch"]["candidate_sha256"],
                    test_manifest_hash=green["test_manifest_hash"],
                    fitness_report=green["fitness_gate"],
                    risk_classification=risk,
                    attestation_report=None,
                    synthesis_mode=self.verified_patch_pipeline.synthesis_mode,
                    external_ai_bypassed=self.verified_patch_pipeline.external_ai_bypassed,
                    uncertainty_context=attempt.get("uncertainty_context", {}),
                )
        return {
            **base,
            "attempted": len(attempts),
            "staged": sum(1 for item in attempts if item.get("staged", {}).get("success") is True),
            "status": "CYCLE_COMPLETE",
            "resource_policy": throttle,
            "attempts": attempts,
        }

    def run_wake_cycle(self) -> dict[str, Any]:
        """Perform bounded wake bookkeeping; heavy consolidation remains deferred."""
        return self.consolidation_scheduler.run_wake_cycle()

    def run_sleep_cycle(self, force: bool = False) -> dict[str, Any]:
        """Run reversible consolidation behind the existing ResourceGovernor."""
        return self.consolidation_scheduler.run_sleep_cycle(force=force)

    def notify_source_changes(
        self,
        changed_files: dict[str, str],
        *,
        reason: str = "source_hash_changed",
    ) -> dict[str, Any]:
        registry = getattr(self, "version_registry", None)
        if registry is None:
            return {"status": "NOT_CONFIGURED", "detected": [], "marked": 0}
        result = registry.invalidate_sources(changed_files, reason=reason)
        scheduler = getattr(self, "consolidation_scheduler", None)
        refresh = getattr(scheduler, "refresh_version_summary", None)
        if callable(refresh):
            refresh()
        return result

    def handle_approval(self, candidate_id: str) -> dict[str, Any]:
        return self.approvals.handle_approval(candidate_id)

    def dashboard_report(self) -> dict[str, Any]:
        return self.dashboard.build()

    def attestor_status(self) -> dict[str, Any]:
        policy = self.attestor_policy
        verify = getattr(policy, "verify", None)
        raw_ids = getattr(policy, "trusted_attestor_ids", ())
        if isinstance(raw_ids, (tuple, list, set, frozenset)):
            ids = sorted({value for value in raw_ids if isinstance(value, str) and value})
        else:
            ids = []
        configured = bool(ids) and callable(verify)
        return {
            "configured": configured,
            "mode": "PINNED_ED25519" if configured else "DENY_ALL",
            "trusted_attestor_ids": ids if configured else [],
            "learning_replay": "ATTESTOR_GATED" if configured else "BLOCKED_NO_PINNED_ATTESTORS",
            "execution": "BLOCKED_UNTIL_AUDITED_OS_SANDBOX",
            "promotion": "BLOCKED_UNTIL_INDEPENDENT_EVIDENCE_AND_APPROVAL",
        }

    def status(self) -> dict[str, Any]:
        base = self.evolution.status()
        memory = self.memory
        return {
            "identity": base.get("identity", "PIKA"),
            "mission": base.get("mission", "True Evolution through Verified Self-Improvement"),
            "ledger": base.get("ledger", {}),
            "python_file_count": base.get("python_file_count"),
            "concept_graph": {
                "nodes": len(self.concept_graph.edges),
                "edges": sum(len(v) for v in self.concept_graph.edges.values()) // 2,
                "items": len(self.concept_graph.items),
            },
            "memory": {
                "episodes": len(getattr(memory, "episodes", [])),
                "failures": len(getattr(memory, "failures", [])),
                "lessons": len(getattr(memory, "lessons", [])),
                "knowledge": len(getattr(memory, "knowledge", [])),
            },
            "provider": {
                "name": "none (native cognition)",
                "configured": False,
                "model": None,
            },
            "external_llm": False,
            "model_api": False,
            "attestor_trust": self.attestor_status(),
            "self_awareness": self.self_awareness.status(),
            "capability_map": self.self_awareness.capability_map(),
            "uncertainty": self.self_awareness.uncertainty_snapshot(),
            "resource_governor": self.resource_governor.snapshot(),
            "verified_self_improvement": self._read_knowledge_report("VERIFIED_SELF_IMPROVEMENT_CYCLE.json"),
            "capability_pipeline": self._read_knowledge_report("CAPABILITY_AUTONOMOUS_PIPELINE.json"),
            "result_attested_runner": (
                self.result_runner.status()
                if self.result_runner is not None and callable(getattr(self.result_runner, "status", None))
                else {"available": False, "error": self.result_runner_error or "NOT_CONFIGURED"}
            ),
            "self_repair": {
                "candidate_generation": "available_when_Brain_detects_supported_failure",
                "candidate_staging": "enabled_without_live_source_writes",
                "local_diagnostics": "explicit_acknowledgement_required",
                "automatic_execution": "BLOCKED_UNTIL_AUDITED_OS_SANDBOX",
                "automatic_promotion": "BLOCKED",
            },
            "safety": base.get("safety", {}),
        }

    def goals(self) -> dict[str, Any]:
        path = self.root / "PIKA_KNOWLEDGE" / "GOAL_QUEUE.json"
        if not path.is_file():
            return {"goals": [], "error": "No goal queue yet. Run /evolve first."}
        import json
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {"goals": []}
        except (OSError, ValueError) as exc:
            return {"goals": [], "error": f"Goal queue unreadable: {type(exc).__name__}"}

    def associative_recall(self, query: str, *, top_k: int = 8,
                           max_hops: int = 2, include_stale: bool = False) -> list[dict[str, Any]]:
        return self.concept_graph.recall(
            query, top_k=top_k, max_hops=max_hops, include_stale=include_stale
        )

    def plan_goal(self, goal: str) -> dict[str, Any]:
        return self.htn_planner.decompose(
            {"name": goal, "goal": goal},
            {"task_cohort": "general", "memory": self.memory_manager.stats()},
        )

    def memory_status(self) -> dict[str, Any]:
        return {
            key: len(getattr(self.memory, key, []))
            for key in ("episodes", "skills", "failures", "knowledge", "lessons")
        }

    def inspect_architecture(self) -> dict[str, Any]:
        """Static inspection only; this does not import or execute project code."""
        from core.phase36.controller import EvolutionIntelligence
        report = EvolutionIntelligence(self.root).inspect()
        if isinstance(report, dict):
            report["self_awareness"] = self.self_awareness.status()
            report["capability_map"] = self.self_awareness.capability_map()
            report["uncertainty"] = self.self_awareness.uncertainty_snapshot()
        return report

    def stage_repairs_from_result(self, task: str, result: dict[str, Any]) -> list[dict[str, Any]]:
        """Store generated replacement candidates as inert, hash-checked proposals."""
        staged: list[dict[str, Any]] = []
        seen: set[str] = set()
        attempts = result.get("attempts", []) if isinstance(result, dict) else []
        if not isinstance(attempts, list):
            attempts = []

        # Brain isolation-unavailable path stores proposals at result level.
        # Normalize that shape into the existing staging pipeline.
        top_level_generation = (
            result.get("phase33_generation")
            if isinstance(result, dict) else None
        )
        if isinstance(top_level_generation, dict):
            attempts = [
                *attempts,
                {
                    "result": {
                        "phase33_generation": top_level_generation,
                        "workspace_execution": result.get("workspace_execution", {}),
                    }
                },
            ]

        for attempt in attempts:
            attempt = attempt if isinstance(attempt, dict) else {}
            worker_result = attempt.get("result", {})
            worker_result = worker_result if isinstance(worker_result, dict) else {}
            generation = worker_result.get("phase33_generation", {})
            if not isinstance(generation, dict) or generation.get("success") is not True:
                continue

            target = generation.get("target_path")
            old_text = generation.get("old_text")
            test_path = generation.get("test_path")
            candidates = generation.get("candidates", [])
            if not isinstance(target, str) or not isinstance(old_text, str) or not old_text:
                continue
            if not isinstance(candidates, list):
                continue

            pure = PurePosixPath(target)
            if pure.is_absolute() or ".." in pure.parts or "\\" in target or not pure.parts:
                continue

            # Phase 33 paths are normally relative to the controlled workspace.
            if pure.parts[0] == "workspace":
                project_relative = pure.as_posix()
                source_path = self.root.joinpath(*pure.parts)
            else:
                project_relative = (PurePosixPath("workspace") / pure).as_posix()
                source_path = self.root / "workspace" / Path(*pure.parts)

            try:
                resolved = source_path.resolve(strict=True)
                workspace_root = (self.root / "workspace").resolve(strict=True)
                resolved.relative_to(workspace_root)
                cursor = self.root
                for part in PurePosixPath(project_relative).parts:
                    cursor = cursor / part
                    if cursor.is_symlink():
                        raise ValueError("symlink path blocked")
                if not resolved.is_file() or resolved.stat().st_size > 1_000_000:
                    continue
                source = resolved.read_text(encoding="utf-8")
            except (OSError, UnicodeError, ValueError):
                continue

            # Ambiguous replacement anchors are not staged.
            if source.count(old_text) != 1:
                continue

            diagnosis = worker_result.get("workspace_execution", {}).get("diagnosis", {})
            if not isinstance(diagnosis, dict):
                diagnosis = {}
            reason = str(diagnosis.get("root_cause") or diagnosis.get("error_type") or "Brain generated a bounded repair candidate.")[:3000]

            for candidate in candidates[:3]:
                if not isinstance(candidate, str) or not candidate.strip():
                    continue
                candidate_source = source.replace(old_text, candidate, 1)
                digest = hashlib.sha256(candidate_source.encode("utf-8")).hexdigest()
                if digest in seen:
                    continue
                seen.add(digest)
                try:
                    record = self.staging.prepare(
                        task=task,
                        reason=reason,
                        expected_outcome=f"Repair {project_relative} while preserving the workspace baseline.",
                        verification_plan=[
                            "Review the generated diff against the recorded baseline.",
                            f"Focused test candidate: {test_path}" if isinstance(test_path, str) and test_path else "Select a focused regression test before diagnostics.",
                            "Run diagnostics only with explicit acknowledgement; local diagnostics are not OS sandbox evidence.",
                        ],
                        files=[{"path": project_relative, "content": candidate_source}],
                        risk_level="high",
                    )
                    static = self.staging.validate_static(record["candidate_id"])
                    source_versioning = self.notify_source_changes(
                        {project_relative: hashlib.sha256(candidate_source.encode("utf-8")).hexdigest()},
                        reason="source_hash_changed_during_candidate_staging",
                    )
                    staged.append({
                        "candidate_id": record.get("candidate_id"),
                        "target": project_relative,
                        "source_versioning": source_versioning,
                        "static_validation": static.get("state"),
                        "static_success": static.get("success") is True,
                        "execution": "NOT_EXECUTED",
                        "promotion": "BLOCKED",
                        "test_path": test_path,
                    })
                except Exception as exc:
                    staged.append({
                        "target": project_relative,
                        "success": False,
                        "error": f"staging_failed:{type(exc).__name__}",
                    })
        return staged

    async def think(self, task: str) -> dict[str, Any]:
        if self.brain is None:
            raise RuntimeError("PIKA Brain is not initialized.")
        result = await self.brain.think(task)
        staged = self.stage_repairs_from_result(task, result)
        if staged:
            result["staged_repair_candidates"] = staged
        return result

    def list_candidates(self) -> list[dict[str, Any]]:
        return self.staging.list_candidates()

    def inspect_candidate(self, candidate_id: str) -> dict[str, Any]:
        integrity = self.staging.verify_integrity(candidate_id)
        loaded = self.staging.load(candidate_id)
        if not loaded.get("success"):
            return {"success": False, "integrity": integrity, "error": loaded.get("error")}
        manifest = loaded["manifest"]
        diff_path = Path(loaded["record_dir"]) / "DIFF.patch"
        try:
            diff = diff_path.read_text(encoding="utf-8")[:12000]
        except OSError:
            diff = "[diff unavailable]"
        return {
            "success": integrity.get("success") is True,
            "manifest": manifest,
            "integrity": integrity,
            "diff": diff,
            "execution": "NOT_EXECUTED",
            "promotion": "BLOCKED",
        }

    def run_local_diagnostics(
        self,
        candidate_id: str,
        test_path: str,
        *,
        acknowledged_not_os_sandboxed: bool = False,
        context_paths: list[str] | None = None,
    ) -> dict[str, Any]:
        global_attested = os.getenv("PIKA_GLOBAL_ATTESTED_MODE", "").strip().lower()
        if global_attested in {"1", "true", "yes", "required", "enforced"}:
            return {
                "success": False,
                "stage": "global_attested_mode_required",
                "execution_started": False,
                "trust": "UNVERIFIED_LOCAL",
                "attested": False,
                "promotion_allowed": False,
                "message": (
                    "Local diagnostics are disabled while global attested mode is required. "
                    "Configure and verify the independent result-attested runner."
                ),
            }
        return self.diagnostics.run(
            candidate_id,
            test_path=test_path,
            context_paths=context_paths,
            acknowledge_untrusted_local_execution=acknowledged_not_os_sandboxed,
        )


    # Phase 61: research facts are persisted as unverified observations only.
    def ingest_public_research(self, source: str, source_type: str = "auto") -> dict[str, Any]:
        from core.research import PublicResearchIngestor
        return PublicResearchIngestor(self.root).ingest(source, source_type=source_type)

    def list_research_claims(self, limit: int = 20) -> dict[str, Any]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
            return {"success": False, "error": "limit must be between 1 and 200"}
        index = self.root / "PIKA_KNOWLEDGE" / "research" / "claims.jsonl"
        if index.is_symlink():
            return {"success": False, "error": "research claim index symlink rejected"}
        rows = []
        if index.is_file():
            for line in index.read_text(encoding="utf-8", errors="replace").splitlines()[-2000:]:
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                claim = row.get("claim") if isinstance(row, dict) else None
                if isinstance(claim, dict):
                    rows.append(claim)
        return {
            "success": True,
            "count": len(rows),
            "claims": rows[-limit:],
            "trust": "UNVERIFIED_RESEARCH_OBSERVATION",
            "admission": "NOT_SUBMITTED_TO_TRUSTED_LEARNING",
        }

    def _knowledge_verifier(self):
        from core.evolution.knowledge_verification import KnowledgeVerificationOrchestrator
        from core.evolution.attested_experiments import ResultAttestedCandidateExperimentEngine
        from core.native_code_impact_analysis import NativeCodeImpactAnalyzer
        from core.native_knowledge_graph_adapter import NativeKnowledgeGraphAdapter
        from core.native_test_impact_planner import NativeTestImpactPlanner
        engine = self.verified_patch_pipeline.engine
        planner = NativeTestImpactPlanner(
            NativeCodeImpactAnalyzer(NativeKnowledgeGraphAdapter(self.root))
        )
        attested_engine = None
        if self.result_runner is not None and getattr(self.result_runner, "available", False):
            attested_engine = ResultAttestedCandidateExperimentEngine(engine, self.result_runner)
        admission = getattr(self.evolution, "learning_admission", None)
        if admission is None:
            admission = getattr(self, "learning_admission", None)
        return KnowledgeVerificationOrchestrator(
            self.root,
            uncertainty_ledger=self.uncertainty_ledger,
            test_impact_planner=planner,
            experiment_engine=engine,
            attested_experiment_engine=attested_engine,
            resource_governor=self.resource_governor,
            admission=admission,
            result_attestor_config=self.result_attestor_config,
            operator_approval_path=getattr(self.evolution, "learning_operator_approval_path", None),
            operator_trust_policy=getattr(self.evolution, "learning_operator_trust_policy", None),
        )

    def create_research_experiment(
        self,
        claim_id: str,
        *,
        repository: str | None = None,
        target: str | None = None,
    ) -> dict[str, Any]:
        if not isinstance(claim_id, str) or not claim_id:
            return {"success": False, "error": "claim_id_required"}
        if (repository is None) != (target is None):
            return {"success": False, "error": "repository_and_target_must_be_supplied_together"}
        claims = self.list_research_claims(limit=200)
        if claims.get("success") is not True:
            return claims
        claim = next((item for item in claims["claims"] if item.get("claim_id") == claim_id), None)
        if claim is None:
            return {"success": False, "error": "research_claim_not_found"}
        if repository is not None:
            claim["repository"] = repository
            claim["target"] = target
        return self._knowledge_verifier().create_experiment(claim)

    def execute_research_experiment(self, experiment_id: str) -> dict[str, Any]:
        return self._knowledge_verifier().execute_experiment(experiment_id)

