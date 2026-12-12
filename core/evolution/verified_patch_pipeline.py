from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path, PurePosixPath
from typing import Any

from core.evolution.experiments import CandidateExperimentEngine, ExperimentError
from core.evolution.fitness import EvolutionFitnessGate
from core.evolution.resource_governor import ResourceGovernor
from core.self_awareness.uncertainty_ledger import UncertaintyLedger
from core.synthesis.patch_validator import PatchValidator
from core.synthesis.provider import build_synthesis_provider


class VerifiedPatchPipelineError(ValueError):
    """A closed-loop candidate failed a provenance or verification contract."""


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def _safe_target(value: Any) -> str:
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise VerifiedPatchPipelineError("target must be a relative POSIX Python path")
    rel = PurePosixPath(value)
    if (rel.is_absolute() or rel.as_posix() != value or rel.suffix != ".py"
            or any(part in {"", ".", ".."} or part.startswith(".") for part in rel.parts)):
        raise VerifiedPatchPipelineError("target path is unsafe")
    return value


class VerifiedPatchPipeline:
    """Evidence-gated RED -> PATCH -> GREEN -> STAGE pipeline.

    Generated tests and candidates live only in immutable workspace copies under
    PIKA_KNOWLEDGE. Live project source is never written by this pipeline.
    Local pytest evidence remains UNVERIFIED_LOCAL and cannot satisfy attestation,
    trusted-learning, or production-promotion gates.
    """

    def __init__(
        self,
        root: str | Path,
        *,
        knowledge_dir: str | Path | None = None,
        provider: Any = None,
        impact_planner: Any = None,
        resource_governor: ResourceGovernor | None = None,
        uncertainty_ledger: UncertaintyLedger | None = None,
        allow_external_synthesis: bool = False,
        timeout: int = 60,
    ) -> None:
        requested = Path(root).expanduser()
        if requested.is_symlink():
            raise VerifiedPatchPipelineError("project root must not be a symlink")
        self.root = requested.resolve(strict=True)
        if not self.root.is_dir():
            raise VerifiedPatchPipelineError("project root must be a directory")
        self.knowledge = Path(knowledge_dir or self.root / "PIKA_KNOWLEDGE").expanduser().resolve()
        self.knowledge.mkdir(parents=True, exist_ok=True)
        self.workspace_root = self.knowledge / "PHASE60_WORKSPACES"
        self.workspace_root.mkdir(parents=True, exist_ok=True)
        self.engine = CandidateExperimentEngine(self.knowledge / "PHASE60_STAGED")
        self.allow_external_synthesis = bool(
            allow_external_synthesis or os.getenv("PIKA_ENABLE_EXTERNAL_SYNTHESIS") == "1"
        )
        # An injected provider is ignored unless external synthesis was explicitly enabled.
        self.provider = (
            provider if self.allow_external_synthesis and provider is not None
            else build_synthesis_provider(
                workspace_root=self.root,
                allow_external_synthesis=self.allow_external_synthesis,
            )
        )
        self.synthesis_mode = (
            "external-opt-in" if self.allow_external_synthesis else "native"
        )
        self.external_ai_bypassed = not self.allow_external_synthesis
        self.resource_governor = resource_governor or ResourceGovernor(
            self.root, max_concurrency=1
        )
        self.uncertainty_ledger = uncertainty_ledger or UncertaintyLedger(
            self.knowledge / "UNCERTAINTY_LEDGER.jsonl"
        )
        self.impact_planner = impact_planner
        self.validator = PatchValidator()
        self.timeout = max(5, min(int(timeout), 180))
        self.ledger = self.knowledge / "PHASE60_PIPELINE.jsonl"

    @staticmethod
    def _ignore(directory: str, names: list[str]) -> set[str]:
        excluded = {
            ".git", ".venv", "venv", ".sandbox_venv", "__pycache__",
            ".pytest_cache", "node_modules", "PIKA_KNOWLEDGE", "build",
            "dist", "target", ".mypy_cache", ".ruff_cache", "coverage",
        }
        ignored = {name for name in names if name in excluded}
        parent = Path(directory)
        ignored.update(name for name in names if (parent / name).is_symlink())
        return ignored

    def _snapshot(self) -> Path:
        workspace = Path(tempfile.mkdtemp(prefix="baseline-", dir=self.workspace_root))
        baseline = workspace / "baseline"
        try:
            shutil.copytree(self.root, baseline, ignore=self._ignore, symlinks=False)
            return baseline
        except Exception:
            shutil.rmtree(workspace, ignore_errors=True)
            raise

    def _append(self, event: dict[str, Any]) -> None:
        payload = {"timestamp": time.time(), **event}
        self.ledger.parent.mkdir(parents=True, exist_ok=True)
        with self.ledger.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, sort_keys=True, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def _uncertainty_context(self, hypothesis: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            snapshot = self.uncertainty_ledger.snapshot()
        except Exception:
            snapshot = {}
        unknowns = snapshot.get("unresolved_unknowns", []) if isinstance(snapshot, dict) else []
        contradictions = snapshot.get("unresolved_contradictions", []) if isinstance(snapshot, dict) else []
        refs = []
        for collection, key in ((unknowns, "unknown_id"), (contradictions, "contradiction_id")):
            if isinstance(collection, list):
                for item in collection[:100]:
                    if isinstance(item, dict) and isinstance(item.get(key), str):
                        refs.append(item[key])
        explicit = hypothesis.get("uncertainty_ref") if isinstance(hypothesis, dict) else None
        return {
            "unresolved_unknown_count": len(unknowns) if isinstance(unknowns, list) else 0,
            "unresolved_contradiction_count": len(contradictions) if isinstance(contradictions, list) else 0,
            "unresolved_refs": refs[:50],
            "matched_hypothesis_ref": explicit if isinstance(explicit, str) and explicit in refs else None,
            "priority_boost": 25 if isinstance(explicit, str) and explicit in refs else 0,
            "source": "PHASE59_UNCERTAINTY_LEDGER",
        }

    def create_reproduction_test(self, hypothesis: dict[str, Any]) -> dict[str, Any]:
        """Create a generated pytest in a private baseline snapshot, not the repo."""
        try:
            if not isinstance(hypothesis, dict):
                raise VerifiedPatchPipelineError("hypothesis must be an object")
            target = _safe_target(hypothesis.get("target") or
                                  (hypothesis.get("finding") or {}).get("path"))
            baseline = self._snapshot()
            target_path = baseline / target
            if target_path.is_symlink() or not target_path.is_file():
                raise VerifiedPatchPipelineError("target is missing from baseline snapshot")
            source_bytes = target_path.read_bytes()
            source = source_bytes.decode("utf-8")
            source_sha = _sha(source_bytes)
            finding = hypothesis.get("finding")
            if isinstance(finding, dict):
                expected = finding.get("source_sha256")
                if expected and expected != source_sha:
                    raise VerifiedPatchPipelineError("hypothesis source hash is stale")
            request = {
                **hypothesis,
                "target": target,
                "baseline_source": source,
                "rule_id": hypothesis.get("rule_id") or (
                    finding.get("rule") if isinstance(finding, dict) else None
                ),
                "symbol": hypothesis.get("symbol") or (
                    finding.get("symbol") if isinstance(finding, dict) else None
                ),
            }
            uncertainty_context = self._uncertainty_context(hypothesis)
            request.update({
                "synthesis_mode": self.synthesis_mode,
                "external_ai_bypassed": self.external_ai_bypassed,
                "uncertainty_context": uncertainty_context,
            })
            generated = self.provider.generate_tests(request)
            if not isinstance(generated, dict) or generated.get("success") is not True:
                raise VerifiedPatchPipelineError(
                    str(generated.get("error", "test_generation_failed")) if isinstance(generated, dict)
                    else "invalid_test_provider_result"
                )
            test_source = generated.get("test_source")
            if not isinstance(test_source, str) or len(test_source.encode("utf-8")) > 32_000:
                raise VerifiedPatchPipelineError("test provider did not return a bounded structured test")
            import ast
            ast.parse(test_source)
            test_id = hashlib.sha256(_canonical({
                "hypothesis": hypothesis.get("hypothesis_id", ""),
                "target": target,
                "source_sha256": source_sha,
                "test_sha256": _sha(test_source.encode("utf-8")),
            })).hexdigest()[:24]
            test_path = f"tests/phase60_reproduction/test_repro_{test_id}.py"
            destination = baseline / test_path
            destination.parent.mkdir(parents=True, exist_ok=True)
            # Preserve the provider bytes exactly; TextIO newline translation is platform-dependent.
            with destination.open("x", encoding="utf-8", newline="") as stream:
                stream.write(test_source)
            test_sha = _sha(destination.read_bytes())
            result = {
                "success": True,
                "test_id": test_id,
                "hypothesis_id": hypothesis.get("hypothesis_id"),
                "target": target,
                "baseline_root": str(baseline),
                "baseline_sha256": source_sha,
                "test_path": test_path,
                "test_sha256": test_sha,
                "test_manifest_hash": _sha(_canonical({test_path: test_sha})),
                "test_source": test_source,
                "test_spec": generated.get("test_spec", hypothesis.get("test_spec")),
                "rule_id": request.get("rule_id"),
                "status": "REPRODUCTION_TEST_CREATED",
                "trust": "UNTRUSTED_STRUCTURED_TEST_PROPOSAL",
                "synthesis_mode": self.synthesis_mode,
                "external_ai_bypassed": self.external_ai_bypassed,
                "uncertainty_context": uncertainty_context,
                "live_source_modified": False,
            }
            self._append({"event": "reproduction_test_created", "test_id": test_id,
                          "target": target, "test_sha256": test_sha})
            return result
        except (OSError, UnicodeError, ValueError, TypeError, RecursionError) as exc:
            return {"success": False, "error": str(exc)[:500],
                    "status": "REPRODUCTION_TEST_REJECTED", "live_source_modified": False}

    @staticmethod
    def _inside(path: str | Path, root: str | Path) -> Path:
        candidate = Path(path).resolve(strict=True)
        candidate.relative_to(Path(root).resolve(strict=True))
        return candidate

    def _run_pytest(self, root: Path, test_paths: list[str]) -> dict[str, Any]:
        from core.evolution.local_runner import run_candidate
        argv = ["python", "-m", "pytest", "-q", *test_paths]
        return run_candidate(
            root, argv, timeout=self.timeout, python=sys.executable,
            knowledge_dir=self.knowledge, record=False,
        )

    def verify_red(self, test: dict[str, Any]) -> dict[str, Any]:
        """Prove the reproduction test fails on the exact, hash-pinned baseline."""
        try:
            if not isinstance(test, dict) or test.get("success") is not True:
                raise VerifiedPatchPipelineError("a successfully created reproduction test is required")
            baseline = self._inside(test.get("baseline_root"), self.workspace_root)
            target = _safe_target(test.get("target"))
            source = (baseline / target).read_bytes()
            test_path = _safe_target(test.get("test_path"))
            test_file = baseline / test_path
            if test_file.is_symlink() or not test_file.is_file():
                raise VerifiedPatchPipelineError("reproduction test file is missing or unsafe")
            if _sha(source) != test.get("baseline_sha256"):
                raise VerifiedPatchPipelineError("baseline source changed before RED verification")
            if _sha(test_file.read_bytes()) != test.get("test_sha256"):
                raise VerifiedPatchPipelineError("reproduction test hash mismatch")
            outcome = self._run_pytest(baseline, [test_path])
            reproduced = (
                outcome.get("passed") is False
                and outcome.get("timed_out") is False
                and outcome.get("no_tests_ran") is False
                and outcome.get("tests_failed", 0) >= 1
                and outcome.get("tests_errors", 0) == 0
            )
            proof = {
                "success": reproduced,
                "test_id": test.get("test_id"),
                "target": target,
                "baseline_sha256": test.get("baseline_sha256"),
                "test_manifest_hash": test.get("test_manifest_hash"),
                "outcome": outcome,
                "status": "RED_REPRODUCED" if reproduced else "RED_NOT_REPRODUCED",
                "reason": None if reproduced else "baseline_did_not_fail_with_a_reproducible_assertion",
                "trust": "UNVERIFIED_LOCAL",
                "live_source_modified": False,
            }
            self._append({"event": "red_verification", "test_id": test.get("test_id"),
                          "success": reproduced, "status": proof["status"]})
            return proof
        except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
            return {"success": False, "status": "RED_ABORTED", "reason": str(exc)[:500],
                    "live_source_modified": False}

    def generate_patch(self, hypothesis: dict[str, Any]) -> dict[str, Any]:
        """Request and validate one proposal only after a matching RED proof."""
        try:
            if not isinstance(hypothesis, dict):
                raise VerifiedPatchPipelineError("hypothesis must be an object")
            test = hypothesis.get("test")
            red = hypothesis.get("red_proof")
            if (not isinstance(test, dict) or test.get("success") is not True
                    or not isinstance(red, dict) or red.get("success") is not True
                    or red.get("test_id") != test.get("test_id")):
                raise VerifiedPatchPipelineError("PATCH is blocked until the matching RED proof succeeds")
            baseline = self._inside(test["baseline_root"], self.workspace_root)
            target = _safe_target(test["target"])
            baseline_bytes = (baseline / target).read_bytes()
            baseline_source = baseline_bytes.decode("utf-8")
            base_sha = _sha(baseline_bytes)
            if base_sha != test.get("baseline_sha256") or red.get("baseline_sha256") != base_sha:
                raise VerifiedPatchPipelineError("RED proof and patch baseline hashes do not match")
            request = {
                **hypothesis,
                "target": target,
                "baseline_source": baseline_source,
                "baseline_sha256": base_sha,
                "rule_id": hypothesis.get("rule_id") or test.get("rule_id"),
                "patch_spec": hypothesis.get("patch_spec"),
            }
            proposal = self.provider.generate_patch(request)
            if not isinstance(proposal, dict) or proposal.get("success") is not True:
                raise VerifiedPatchPipelineError(
                    str(proposal.get("error", "synthesis_provider_failed")) if isinstance(proposal, dict)
                    else "invalid_synthesis_provider_result"
                )
            validation = self.validator.validate({
                "target": target,
                "baseline_source": baseline_source,
                "baseline_sha256": base_sha,
                "candidate_source": proposal.get("candidate_source"),
                "diff": proposal.get("diff"),
                "allow_syntax_repair": request.get("rule_id") == "syntax_repair_v1",
            })
            if validation.get("success") is not True:
                raise VerifiedPatchPipelineError(validation.get("error", "patch_validation_failed"))
            result = {
                **hypothesis,
                "success": True,
                "test": test,
                "red_proof": red,
                "baseline_root": str(baseline),
                "target": target,
                "baseline_source": baseline_source,
                "candidate_source": proposal["candidate_source"],
                "baseline_sha256": validation["baseline_sha256"],
                "candidate_sha256": validation["candidate_sha256"],
                "diff": validation["diff"],
                "provider": proposal.get("provider", "unknown"),
                "validation": validation,
                "test_paths": [test["test_path"]],
                "state": "PATCH_VALIDATED",
                "trust": "UNTRUSTED_SYNTHESIS_PROPOSAL",
                "synthesis_mode": self.synthesis_mode,
                "external_ai_bypassed": self.external_ai_bypassed,
                "uncertainty_context": test.get("uncertainty_context", {}),
                "live_source_modified": False,
            }
            extra_tests = hypothesis.get("regression_test_paths", [])
            if isinstance(extra_tests, list):
                result["test_paths"].extend(
                    value for value in extra_tests
                    if isinstance(value, str) and value not in result["test_paths"]
                )
            self._append({"event": "patch_validated", "target": target,
                          "baseline_sha256": validation["baseline_sha256"],
                          "candidate_sha256": validation["candidate_sha256"],
                          "provider": result["provider"]})
            return result
        except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
            return {"success": False, "error": str(exc)[:500],
                    "state": "PATCH_REJECTED", "live_source_modified": False}

    def _impact_test_paths(self, candidate: dict[str, Any], baseline: Path) -> list[str]:
        paths = list(candidate.get("test_paths", []))
        repository = candidate.get("impact_repository")
        impact_target = candidate.get("impact_target")
        if self.impact_planner is not None and isinstance(repository, str) and isinstance(impact_target, str):
            try:
                planned = self.impact_planner.plan(repository, impact_target)
                selection = planned.get("test_selection", {}) if isinstance(planned, dict) else {}
                for module in selection.get("modules", []):
                    path = module.get("path") if isinstance(module, dict) else None
                    if isinstance(path, str) and (baseline / path).is_file() and path not in paths:
                        paths.append(path)
            except Exception:
                # Incomplete static impact evidence is not treated as a test result.
                pass
        valid = []
        for value in paths:
            try:
                path = _safe_target(value)
                file = baseline / path
                if file.is_file() and not file.is_symlink() and path not in valid:
                    valid.append(path)
            except ValueError:
                continue
        return valid[:25]

    def verify_green(self, candidate: dict[str, Any]) -> dict[str, Any]:
        """Run RED reproduction plus impacted regression tests before final staging."""
        preflight_root = None
        try:
            if (not isinstance(candidate, dict) or candidate.get("success") is not True
                    or candidate.get("state") != "PATCH_VALIDATED"
                    or candidate.get("red_proof", {}).get("success") is not True):
                raise VerifiedPatchPipelineError("GREEN is blocked until PATCH follows a successful RED")
            baseline = self._inside(candidate.get("baseline_root"), self.workspace_root)
            target = _safe_target(candidate.get("target"))
            baseline_bytes = (baseline / target).read_bytes()
            if _sha(baseline_bytes) != candidate.get("baseline_sha256"):
                raise VerifiedPatchPipelineError("baseline changed before GREEN verification")
            if hashlib.sha256(candidate["candidate_source"].encode("utf-8")).hexdigest() != candidate.get("candidate_sha256"):
                raise VerifiedPatchPipelineError("candidate source hash mismatch")
            paths = self._impact_test_paths(candidate, baseline)
            if not paths or candidate.get("test", {}).get("test_path") not in paths:
                raise VerifiedPatchPipelineError("no valid reproduction and regression tests are available")
            test_hashes = {path: _sha((baseline / path).read_bytes()) for path in paths}
            test_manifest_hash = _sha(_canonical(test_hashes))
            preflight_root = self.knowledge / "PHASE60_PREFLIGHT" / hashlib.sha256(
                (candidate["candidate_sha256"] + str(time.time_ns())).encode()
            ).hexdigest()[:24]
            preflight = CandidateExperimentEngine(preflight_root)
            staged = preflight.stage_candidate(
                baseline, target, candidate["candidate_source"],
                test_paths=paths,
                expected_base_sha256=candidate["baseline_sha256"],
                rationale=str(candidate.get("question") or candidate.get("rationale") or "Phase 60 verified synthesis")[:2000],
                provenance={
                    "provider": str(candidate.get("provider", "unknown"))[:160],
                    "generation_mode": "phase60_red_patch_green",
                    "diagnostic_classification": str(candidate.get("rule_id", "unknown"))[:160],
                    "synthesis_mode": self.synthesis_mode,
                },
            )
            run = preflight.evaluate_candidate(
                staged["candidate_id"],
                argv=["python", "-m", "pytest", "-q", *paths],
                timeout=self.timeout,
                python=sys.executable,
                repetitions=1,
                profile_memory=True,
            )
            report_path = Path(run["report_path"])
            report_raw = report_path.read_bytes()
            report = json.loads(report_raw.decode("utf-8"))
            base = report.get("baseline", {})
            proposed = report.get("candidate", {})
            candidate_runs = proposed.get("runs", [])
            baseline_runs = base.get("runs", [])
            tests_green = (
                proposed.get("passed") is True
                and proposed.get("tests_passed", 0) > 0
                and proposed.get("tests_failed", 0) == 0
                and proposed.get("tests_errors", 0) == 0
                and bool(candidate_runs)
                and all(
                    item.get("passed") is True
                    and item.get("timed_out") is False
                    and item.get("no_tests_ran") is False
                    and item.get("tests_passed", 0) > 0
                    and item.get("tests_failed", 0) == 0
                    and item.get("tests_errors", 0) == 0
                    and not item.get("source_modified_files")
                    for item in candidate_runs
                )
            )
            red_still_present = (
                base.get("passed") is False
                and base.get("tests_failed", 0) >= 1
                and base.get("tests_errors", 0) == 0
                and bool(baseline_runs)
                and any(
                    item.get("passed") is False
                    and item.get("timed_out") is False
                    and item.get("no_tests_ran") is False
                    and item.get("tests_failed", 0) >= 1
                    and item.get("tests_errors", 0) == 0
                    for item in baseline_runs
                )
            )
            def p95_ms(summary: dict[str, Any]) -> float | None:
                durations = sorted(
                    float(item["duration_s"]) * 1000.0
                    for item in summary.get("runs", [])
                    if isinstance(item, dict)
                    and isinstance(item.get("duration_s"), (int, float))
                    and not isinstance(item.get("duration_s"), bool)
                    and item.get("duration_s") >= 0
                )
                if not durations:
                    return None
                index = min(len(durations) - 1, max(0, math.ceil(len(durations) * 0.95) - 1))
                return durations[index]

            # Use the frozen, hash-pinned golden suite for comparable performance
            # and tracemalloc measurements. Pytest subprocess memory telemetry is
            # best-effort and may be unavailable on some Python/host combinations.
            import ast
            from core.evolution.benchmark import FrozenGoldenBenchmark

            benchmark = FrozenGoldenBenchmark()

            def golden_metrics(test_summary: dict[str, Any]) -> dict[str, Any]:
                # The same frozen workload is run for both revisions. Candidate-specific
                # latency comes from the actual RED/GREEN pytest process, not AST parsing
                # the source text (which would reward smaller files, not faster code).
                golden_source = (
                    "from __future__ import annotations\\n"
                    "def golden(value):\\n"
                    "    return value is None\\n"
                )

                def json_roundtrip() -> Any:
                    payload = {"values": list(range(64)), "label": "pika-phase60-golden"}
                    return json.loads(json.dumps(payload))

                def ast_parse() -> Any:
                    return ast.parse(golden_source)

                measured = benchmark.run({
                    "json_roundtrip_small": json_roundtrip,
                    "ast_parse_small": ast_parse,
                }, repeats=7)
                durations = sorted(
                    float(item["duration_s"]) * 1000.0
                    for item in test_summary.get("runs", [])
                    if isinstance(item, dict)
                    and isinstance(item.get("duration_s"), (int, float))
                    and not isinstance(item.get("duration_s"), bool)
                    and item.get("duration_s") >= 0
                )
                measured_p95 = (
                    durations[min(len(durations) - 1, max(0, math.ceil(len(durations) * 0.95) - 1))]
                    if durations else measured["p95_latency_ms"]
                )
                latency = (
                    float(test_summary.get("median_duration_s")) * 1000.0
                    if isinstance(test_summary.get("median_duration_s"), (int, float))
                    and not isinstance(test_summary.get("median_duration_s"), bool)
                    else measured["median_latency_ms"]
                )
                # Prefer source-process tracemalloc when available; otherwise use the
                # deterministic golden workload measurement on both revisions.
                memory = test_summary.get("peak_memory_bytes")
                if not isinstance(memory, int) or isinstance(memory, bool) or memory <= 0:
                    memory = measured["peak_memory_bytes"]
                return {
                    "pass_rate": min(
                        test_summary.get("passed_runs", 0) / max(1, test_summary.get("run_count", 1)),
                        measured["pass_rate"],
                    ),
                    "regression_count": (
                        test_summary.get("tests_failed", 0)
                        + test_summary.get("tests_errors", 0)
                        + measured["regression_count"]
                    ),
                    "latency_ms": latency,
                    "p95_latency_ms": measured_p95,
                    "peak_memory_bytes": memory,
                    "benchmark_version": measured["version"],
                    "benchmark_suite_hash": measured["suite_hash"],
                }

            baseline_metrics = golden_metrics(base)
            candidate_metrics = golden_metrics(proposed)
            fitness = EvolutionFitnessGate(latency_tolerance=0.75).evaluate(
                baseline_metrics, candidate_metrics
            )
            fitness["baseline_metrics"] = baseline_metrics
            fitness["candidate_metrics"] = candidate_metrics
            success = tests_green and red_still_present and fitness.get("passed") is True
            result = {
                **candidate,
                "success": success,
                "state": "GREEN_VERIFIED" if success else "GREEN_REJECTED",
                "test_paths": paths,
                "test_manifest_hash": test_manifest_hash,
                "test_hashes": test_hashes,
                "baseline_run": base,
                "candidate_run": proposed,
                "fitness_gate": fitness,
                "green_report_sha256": _sha(report_raw),
                "preflight_experiment_id": run.get("experiment_id"),
                "green_reason": None if success else "candidate_or_baseline_or_fitness_contract_failed",
                "trust": "UNVERIFIED_LOCAL",
                "promotion_allowed": False,
                "live_source_modified": False,
            }
            self._append({"event": "green_verification", "candidate_sha256": candidate.get("candidate_sha256"),
                          "success": success, "fitness_passed": fitness.get("passed")})
            return result
        except (OSError, ValueError, TypeError, KeyError, ExperimentError, RuntimeError) as exc:
            return {"success": False, "state": "GREEN_ABORTED", "error": str(exc)[:500],
                    "live_source_modified": False, "promotion_allowed": False}
        finally:
            if preflight_root is not None:
                shutil.rmtree(preflight_root, ignore_errors=True)

    def stage_candidate(self, candidate: dict[str, Any]) -> dict[str, Any]:
        """Persist the already-GREEN candidate in the existing experiment engine."""
        try:
            if (not isinstance(candidate, dict) or candidate.get("success") is not True
                    or candidate.get("state") != "GREEN_VERIFIED"
                    or candidate.get("red_proof", {}).get("success") is not True
                    or candidate.get("fitness_gate", {}).get("passed") is not True):
                raise VerifiedPatchPipelineError("STAGE is blocked unless RED, PATCH and GREEN all passed")
            baseline = self._inside(candidate.get("baseline_root"), self.workspace_root)
            target = _safe_target(candidate.get("target"))
            current_bytes = (baseline / target).read_bytes()
            if _sha(current_bytes) != candidate.get("baseline_sha256"):
                raise VerifiedPatchPipelineError("baseline hash changed before staging")
            test_hashes = {}
            for path in candidate.get("test_paths", []):
                file = baseline / _safe_target(path)
                test_hashes[path] = _sha(file.read_bytes())
            test_manifest_hash = _sha(_canonical(test_hashes))
            risk = None
            try:
                from core.evolution.risk_classifier import EvolutionRiskClassifier
                risk = EvolutionRiskClassifier(project_root=self.root).classify([{"path": target}])
            except Exception:
                risk = {"tier": 2, "risk": "UNCLASSIFIED_FAIL_CLOSED"}
            staged = self.engine.stage_candidate(
                baseline, target, candidate["candidate_source"],
                test_paths=list(test_hashes),
                expected_base_sha256=candidate["baseline_sha256"],
                rationale=str(candidate.get("question") or "RED/PATCH/GREEN verified candidate")[:2000],
                provenance={
                    "provider": str(candidate.get("provider", "unknown"))[:160],
                    "generation_mode": "phase60_verified_patch_pipeline",
                    "diagnostic_classification": str(candidate.get("rule_id", "unknown"))[:160],
                    "synthesis_mode": self.synthesis_mode,
                },
            )
            metadata_path = self.engine.candidates / staged["candidate_id"] / "candidate.json"
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            metadata["synthesis_mode"] = self.synthesis_mode
            metadata["external_ai_bypassed"] = self.external_ai_bypassed
            metadata["phase60"] = {
                "schema": "pika.phase60.verified-candidate.v1",
                "candidate_sha256": candidate["candidate_sha256"],
                "test_manifest_hash": test_manifest_hash,
                "test_hashes": test_hashes,
                "red_proof": candidate["red_proof"],
                "green_report_sha256": candidate["green_report_sha256"],
                "fitness_gate": candidate["fitness_gate"],
                "risk_classification": risk,
                "attestation": "NOT_ATTESTED_LOCAL_RUN",
                "promotion_allowed": False,
                "trust": "UNVERIFIED_LOCAL",
                "synthesis_mode": self.synthesis_mode,
                "external_ai_bypassed": self.external_ai_bypassed,
                "uncertainty_context": candidate.get("uncertainty_context", {}),
            }
            temp = metadata_path.with_suffix(".json.tmp")
            temp.write_text(json.dumps(metadata, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            os.replace(temp, metadata_path)
            response = {
                "success": True,
                "candidate_id": staged["candidate_id"],
                "candidate_sha256": staged["candidate_sha256"],
                "test_manifest_hash": test_manifest_hash,
                "risk_classification": risk,
                "state": "STAGED_VERIFIED_LOCAL",
                "trust": "UNVERIFIED_LOCAL",
                "attestation": "REQUIRED",
                "promotion_allowed": False,
                "synthesis_mode": self.synthesis_mode,
                "external_ai_bypassed": self.external_ai_bypassed,
                "uncertainty_context": candidate.get("uncertainty_context", {}),
                "live_source_modified": False,
            }
            self._append({"event": "candidate_staged", **response})
            return response
        except (OSError, ValueError, TypeError, KeyError, ExperimentError, RuntimeError) as exc:
            return {"success": False, "state": "STAGE_ABORTED", "error": str(exc)[:500],
                    "live_source_modified": False, "promotion_allowed": False}

    def run_hypothesis(self, hypothesis: dict[str, Any]) -> dict[str, Any]:
        """Run one complete cycle only when the Phase 59 governor permits it."""
        allowed, reason = self.resource_governor.can_run("phase60_synthesis")
        throttle = self.resource_governor.throttle("phase60_synthesis")
        if not allowed:
            return {
                "success": False,
                "status": "THROTTLED",
                "reason": reason,
                "resource_policy": throttle,
                "synthesis_mode": self.synthesis_mode,
                "external_ai_bypassed": self.external_ai_bypassed,
                "live_source_modified": False,
                "promotion_allowed": False,
            }
        try:
            with self.resource_governor.workload("phase60_synthesis"):
                return self._run_hypothesis_unthrottled(hypothesis, throttle)
        except Exception as exc:
            return {
                "success": False, "status": "RESOURCE_GOVERNOR_OR_PIPELINE_ERROR",
                "error_type": type(exc).__name__, "resource_policy": throttle,
                "synthesis_mode": self.synthesis_mode,
                "external_ai_bypassed": self.external_ai_bypassed,
                "live_source_modified": False, "promotion_allowed": False,
            }

    def _run_hypothesis_unthrottled(
        self, hypothesis: dict[str, Any], throttle: dict[str, Any]
    ) -> dict[str, Any]:
        uncertainty = self._uncertainty_context(hypothesis)
        enriched = {
            **hypothesis,
            "synthesis_mode": self.synthesis_mode,
            "external_ai_bypassed": self.external_ai_bypassed,
            "uncertainty_context": uncertainty,
            "resource_policy": throttle,
        }
        test = self.create_reproduction_test(enriched)
        if not test.get("success"):
            return {"success": False, "status": test.get("status"), "test": test,
                    "synthesis_mode": self.synthesis_mode, "external_ai_bypassed": self.external_ai_bypassed}
        red = self.verify_red(test)
        if not red.get("success"):
            return {"success": False, "status": red.get("status"), "test": test, "red": red,
                    "synthesis_mode": self.synthesis_mode, "external_ai_bypassed": self.external_ai_bypassed}
        patch = self.generate_patch({**enriched, "test": test, "red_proof": red})
        if not patch.get("success"):
            return {"success": False, "status": patch.get("state"), "test": test, "red": red, "patch": patch,
                    "synthesis_mode": self.synthesis_mode, "external_ai_bypassed": self.external_ai_bypassed}
        green = self.verify_green(patch)
        if not green.get("success"):
            return {"success": False, "status": green.get("state"), "test": test, "red": red, "patch": patch, "green": green,
                    "synthesis_mode": self.synthesis_mode, "external_ai_bypassed": self.external_ai_bypassed}
        staged = self.stage_candidate(green)
        return {"success": staged.get("success") is True, "status": staged.get("state"),
                "test": test, "red": red, "patch": patch, "green": green, "staged": staged,
                "resource_policy": throttle, "synthesis_mode": self.synthesis_mode,
                "external_ai_bypassed": self.external_ai_bypassed,
                "uncertainty_context": uncertainty, "live_source_modified": False,
                "promotion_allowed": False}
