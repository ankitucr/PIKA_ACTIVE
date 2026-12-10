"""Phase 61 bridge from public research observations to bounded experiments.

Research claims remain untrusted. Only the existing Phase 36 attested
learning-admission contract can admit independently verified reports.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from pathlib import Path, PurePosixPath
from typing import Any


CLAIM_STATUS = "OBSERVED_NOT_YET_VERIFIED_FOR_REUSE"
ATTESTED_SCHEMA = "pika.phase37.result-attested-experiment.v1"
MAX_CLAIM_BYTES = 16_000
MAX_TESTS = 8
MAX_TIMEOUT_SECONDS = 60


def _sha(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _valid_sha(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _safe_relative(value: Any) -> str:
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise ValueError("test path must be a relative POSIX path")
    path = PurePosixPath(value)
    if path.is_absolute() or path.as_posix() != value or any(part in {"", ".", ".."} for part in path.parts):
        raise ValueError("unsafe test path")
    return path.as_posix()


class KnowledgeVerificationOrchestrator:
    """Select observations, create reproducible plans, and gate trusted admission."""

    def __init__(
        self,
        project_root: str | Path,
        *,
        uncertainty_ledger: Any = None,
        test_impact_planner: Any = None,
        experiment_engine: Any = None,
        attested_experiment_engine: Any = None,
        resource_governor: Any = None,
        admission: Any = None,
        result_attestor_config: str | Path | None = None,
        operator_approval_path: str | Path | None = None,
        operator_trust_policy: Any = None,
    ) -> None:
        self.root = Path(project_root).expanduser().resolve(strict=True)
        self.knowledge = self.root / "PIKA_KNOWLEDGE"
        self.uncertainty_ledger = uncertainty_ledger
        self.test_impact_planner = test_impact_planner
        self.experiment_engine = experiment_engine
        self.attested_experiment_engine = attested_experiment_engine
        self.resource_governor = resource_governor
        self.admission = admission
        self.result_attestor_config = str(result_attestor_config) if result_attestor_config else None
        self.operator_approval_path = str(operator_approval_path) if operator_approval_path else None
        self.operator_trust_policy = operator_trust_policy

    def _uncertainty_context(self) -> tuple[set[str], list[tuple[str, str]]]:
        concepts: set[str] = set()
        contradictions: list[tuple[str, str]] = []
        if self.uncertainty_ledger is None:
            return concepts, contradictions
        try:
            snapshot = self.uncertainty_ledger.snapshot()
        except Exception:
            return concepts, contradictions
        if not isinstance(snapshot, dict):
            return concepts, contradictions
        for item in snapshot.get("unresolved_unknowns", []):
            if isinstance(item, dict) and isinstance(item.get("concept"), str):
                concepts.add(item["concept"].strip().lower())
        for item in snapshot.get("unresolved_contradictions", []):
            if isinstance(item, dict):
                left = str(item.get("left", "")).strip().lower()
                right = str(item.get("right", "")).strip().lower()
                if left or right:
                    contradictions.append((left, right))
        return concepts, contradictions

    def select_claims(self, observations: list[dict[str, Any]], limit: int = 5) -> list[dict[str, Any]]:
        if not isinstance(observations, list):
            raise TypeError("observations must be a list")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        concepts, contradictions = self._uncertainty_context()
        ranked = []
        for index, item in enumerate(observations):
            if not isinstance(item, dict):
                continue
            status = str(item.get("status") or item.get("trust_status") or "")
            statement = str(item.get("statement") or item.get("claim") or item.get("text") or "")
            concept = str(item.get("concept") or "").lower()
            haystack = (statement + " " + concept).lower()
            score = 100 if status == CLAIM_STATUS else 0
            reasons = ["observed_not_yet_verified"] if score else ["lower_priority_status"]
            if any(concept and concept in haystack for concept in concepts):
                score += 25
                reasons.append("matches_unresolved_concept")
            if any((left and left in haystack) or (right and right in haystack) for left, right in contradictions):
                score += 35
                reasons.append("matches_unresolved_contradiction")
            if _valid_sha(item.get("source_sha256")):
                score += 5
                reasons.append("source_hash_bound")
            ranked.append((score, index, {**item, "_selection_score": score, "_selection_reasons": reasons}))
        ranked.sort(key=lambda value: (-value[0], value[1]))
        return [item for _, _, item in ranked[:limit]]

    def _planned_test_specs(self, claim: dict[str, Any]) -> list[dict[str, Any]]:
        supplied = claim.get("test_specs", claim.get("tests", []))
        specs: list[dict[str, Any]] = []
        if isinstance(supplied, list):
            for item in supplied[:MAX_TESTS]:
                if not isinstance(item, dict):
                    continue
                path = _safe_relative(item.get("path"))
                digest = item.get("sha256")
                if not _valid_sha(digest):
                    raise ValueError(f"test spec requires a pinned SHA-256: {path}")
                local = self.root / path
                if local.is_symlink() or not local.is_file():
                    raise ValueError(f"pinned test is not a local regular file: {path}")
                if _sha(local.read_bytes()) != digest:
                    raise ValueError(f"pinned test SHA-256 mismatch: {path}")
                specs.append({"path": path, "sha256": digest, "source": "claim_supplied_pinned_spec"})
        if not specs and self.test_impact_planner is not None:
            repository = claim.get("repository")
            target = claim.get("target")
            if isinstance(repository, str) and isinstance(target, str):
                plan = self.test_impact_planner.plan(repository, target)
                selection = plan.get("test_selection", {}) if isinstance(plan, dict) else {}
                if isinstance(selection, dict) and selection.get("trust") == "UNVERIFIED_STATIC_TEST_SELECTION":
                    repo_parts = PurePosixPath(repository)
                    if len(repo_parts.parts) != 2 or any(part in {"", ".", ".."} for part in repo_parts.parts):
                        raise ValueError("planner repository identity is not canonical")
                    for module in selection.get("modules", [])[:MAX_TESTS]:
                        if not isinstance(module, dict) or not _valid_sha(module.get("sha256")):
                            continue
                        module_path = _safe_relative(module.get("path"))
                        path = (PurePosixPath("data/github_code_corpus") / repo_parts / PurePosixPath(module_path)).as_posix()
                        local = self.root / path
                        if local.is_symlink() or not local.is_file():
                            continue
                        if _sha(local.read_bytes()) != module["sha256"]:
                            continue
                        specs.append({
                            "path": path,
                            "sha256": module["sha256"],
                            "source": "native_test_impact_planner",
                            "repository": repository,
                            "commit": selection.get("commit"),
                            "module_entity": module.get("module_entity"),
                        })
        return specs

    def _persist(self, experiment: dict[str, Any]) -> str:
        directory = self.knowledge / "PHASE61_KNOWLEDGE_EXPERIMENTS"
        if self.knowledge.is_symlink() or directory.is_symlink():
            raise ValueError("knowledge experiment storage symlink rejected")
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / (experiment["experiment_id"] + ".json")
        if target.exists() or target.is_symlink():
            raise ValueError("experiment identifier collision or symlink")
        raw = (json.dumps(experiment, sort_keys=True, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
        temp = target.with_name(target.name + ".tmp")
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            offset = 0
            while offset < len(raw):
                written = os.write(fd, raw[offset:])
                if written <= 0:
                    raise OSError("short experiment plan write")
                offset += written
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(temp, target)
        return str(target)

    def create_experiment(self, claim: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(claim, dict):
            raise TypeError("claim must be an object")
        normalized = json.loads(json.dumps(claim, ensure_ascii=False, allow_nan=False))
        claim_raw = json.dumps(normalized, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
        if len(claim_raw) > MAX_CLAIM_BYTES:
            raise ValueError("claim exceeds the bounded experiment input limit")
        provenance = normalized.get("citation_provenance", {})
        source_sha = normalized.get("source_sha256") or (
            provenance.get("document_sha256") if isinstance(provenance, dict) else None
        )
        if not _valid_sha(source_sha):
            raise ValueError("claim must carry a valid source document SHA-256")
        test_specs = self._planned_test_specs(normalized)
        experiment_id = uuid.uuid4().hex
        candidate_id = None
        staging = normalized.get("candidate")
        stage_result = None
        if isinstance(staging, dict) and self.experiment_engine is not None:
            target = _safe_relative(staging.get("target"))
            candidate_text = staging.get("candidate_text")
            if not isinstance(candidate_text, str):
                raise ValueError("candidate_text must be supplied as text")
            project_tests = []
            for spec in test_specs:
                test_path = self.root / spec["path"]
                if test_path.is_symlink() or not test_path.is_file():
                    raise ValueError(f"pinned test is not a local regular file: {spec['path']}")
                if _sha(test_path.read_bytes()) != spec["sha256"]:
                    raise ValueError(f"pinned test SHA-256 mismatch: {spec['path']}")
                project_tests.append(spec["path"])
            if not project_tests:
                raise ValueError("staging an executable candidate requires pinned local test files")
            stage_result = self.experiment_engine.stage_candidate(
                self.root, target, candidate_text,
                test_paths=project_tests,
                expected_base_sha256=staging.get("expected_base_sha256"),
                rationale="Bounded micro-experiment for a provenance-bound research claim",
                provenance={
                    "task_sha256": source_sha,
                    "provider": "native_research_claim",
                    "generation_mode": "native_deterministic",
                },
            )
            candidate_id = stage_result.get("candidate_id")
            if not isinstance(candidate_id, str) or not re.fullmatch(r"[0-9a-f]{32}", candidate_id):
                raise ValueError("candidate experiment engine did not return a valid candidate id")
        experiment = {
            "schema": "pika.phase61.knowledge-experiment.v1",
            "experiment_id": experiment_id,
            "created_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(),
            "claim_id": normalized.get("claim_id"),
            "claim_statement": str(normalized.get("statement", ""))[:3000],
            "claim_status": normalized.get("status", CLAIM_STATUS),
            "source": normalized.get("source") or provenance.get("canonical_source"),
            "source_sha256": source_sha,
            "citation_provenance": provenance,
            "candidate_id": candidate_id,
            "candidate_staging": stage_result,
            "test_specs": test_specs,
            "test_argv": ["python", "-m", "pytest", "-q", *[item["path"] for item in test_specs]],
            "timeout_seconds": MAX_TIMEOUT_SECONDS,
            "repetitions": 1,
            "max_output_bytes": 100_000,
            "network_access": False,
            "execution_policy": "EXISTING_CANDIDATE_EXPERIMENT_PATHS_ONLY",
            "trust": "UNVERIFIED_RESEARCH_OBSERVATION",
            "status": "CANDIDATE_STAGED" if candidate_id else "PLAN_ONLY_NO_EXECUTABLE_CANDIDATE",
        }
        path = self._persist(experiment)
        return {"success": True, **experiment, "experiment_path": path}

    def execute_experiment(self, experiment_id: str) -> dict[str, Any]:
        if not isinstance(experiment_id, str) or not re.fullmatch(r"[0-9a-f]{32}", experiment_id):
            return {"success": False, "error": "INVALID_EXPERIMENT_ID", "admitted": False}
        path = self.knowledge / "PHASE61_KNOWLEDGE_EXPERIMENTS" / (experiment_id + ".json")
        if path.is_symlink() or not path.is_file():
            return {"success": False, "error": "EXPERIMENT_NOT_FOUND", "admitted": False}
        try:
            experiment = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return {"success": False, "error": "EXPERIMENT_RECORD_INVALID", "admitted": False}
        if experiment.get("schema") != "pika.phase61.knowledge-experiment.v1":
            return {"success": False, "error": "EXPERIMENT_SCHEMA_INVALID", "admitted": False}
        candidate_id = experiment.get("candidate_id")
        if not isinstance(candidate_id, str):
            return {
                "success": False, "status": "NOT_EXECUTED",
                "error": "NO_STAGED_CANDIDATE; research text is inert and is never executed",
                "trust": "UNVERIFIED_RESEARCH_OBSERVATION", "admitted": False,
            }
        if not experiment.get("test_specs"):
            return {"success": False, "status": "NOT_EXECUTED", "error": "NO_PINNED_TEST_SPECS", "admitted": False}
        for spec in experiment["test_specs"]:
            rel = _safe_relative(spec.get("path"))
            local = self.root / rel
            if local.is_symlink() or not local.is_file() or _sha(local.read_bytes()) != spec.get("sha256"):
                return {"success": False, "status": "NOT_EXECUTED", "error": "PINNED_TEST_CHANGED", "path": rel, "admitted": False}
        governor = self.resource_governor
        if governor is None:
            return {"success": False, "status": "NOT_EXECUTED", "error": "RESOURCE_GOVERNOR_REQUIRED", "admitted": False}
        allowed, reason = governor.can_run("knowledge_verification")
        throttle = governor.throttle("knowledge_verification")
        if not allowed or throttle.get("allowed") is not True or throttle.get("under_pressure") is True or float(throttle.get("delay_seconds", 0) or 0) > 0:
            return {"success": False, "status": "THROTTLED", "reason": reason, "throttle": throttle, "admitted": False}
        runner = self.attested_experiment_engine or self.experiment_engine
        if runner is None or not callable(getattr(runner, "evaluate_candidate", None)):
            return {"success": False, "status": "NOT_EXECUTED", "error": "EXISTING_EXPERIMENT_ENGINE_REQUIRED", "admitted": False}
        try:
            with governor.workload("knowledge_verification"):
                report = runner.evaluate_candidate(
                    candidate_id,
                    argv=experiment["test_argv"],
                    timeout=experiment["timeout_seconds"],
                    repetitions=experiment["repetitions"],
                ) if self.attested_experiment_engine is not None else runner.evaluate_candidate(
                    candidate_id,
                    argv=experiment["test_argv"],
                    timeout=experiment["timeout_seconds"],
                )
        except Exception as exc:
            return {
                "success": False, "status": "EXECUTION_FAILED",
                "error": f"{type(exc).__name__}: {str(exc)[:300]}",
                "trust": "UNVERIFIED_LOCAL", "admitted": False,
            }
        if not isinstance(report, dict):
            return {"success": False, "status": "INVALID_REPORT", "trust": "UNVERIFIED_LOCAL", "admitted": False}
        attested = report.get("schema") == ATTESTED_SCHEMA
        result = {
            "success": True,
            "status": "RESULT_ATTESTED" if attested else "LOCAL_ONLY_UNVERIFIED",
            "experiment_id": experiment_id,
            "candidate_id": candidate_id,
            "report": report,
            "trust": "RESULT_ATTESTED_PENDING_TRUSTED_LEARNING_GATE" if attested else "UNVERIFIED_LOCAL",
            "admitted": False,
        }
        report_path = path.with_name(experiment_id + ".result.json")
        self._write_result(report_path, result)
        return result

    @staticmethod
    def _write_result(path: Path, value: dict[str, Any]) -> None:
        if path.exists() or path.is_symlink():
            raise ValueError("experiment result already exists or is a symlink")
        raw = (json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
        temp = path.with_name(path.name + ".tmp")
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            os.write(fd, raw)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(temp, path)

    def admit_verified_claim(self, report: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(report, dict):
            return {"success": False, "admitted": False, "trust": "UNVERIFIED_LOCAL", "reason": "REPORT_OBJECT_REQUIRED"}
        actual = report.get("report") if isinstance(report.get("report"), dict) else report
        if actual.get("schema") != ATTESTED_SCHEMA:
            return {
                "success": False, "admitted": False,
                "trust": report.get("trust", "UNVERIFIED_LOCAL"),
                "reason": "UNATTESTED_OR_LOCAL_ONLY_REPORT_NOT_ADMITTED",
            }
        if not isinstance(actual.get("report_path"), str):
            return {"success": False, "admitted": False, "trust": "UNVERIFIED_LOCAL", "reason": "ATTESTED_REPORT_PATH_REQUIRED"}
        if self.admission is None:
            return {"success": False, "admitted": False, "trust": "RESULT_ATTESTED_PENDING_TRUSTED_LEARNING_GATE", "reason": "TRUSTED_LEARNING_ADMISSION_NOT_CONFIGURED"}
        if not all((self.result_attestor_config, self.operator_approval_path, self.operator_trust_policy)):
            return {"success": False, "admitted": False, "trust": "RESULT_ATTESTED_PENDING_TRUSTED_LEARNING_GATE", "reason": "SIGNED_ATTESTOR_AND_OPERATOR_APPROVAL_CONFIGURATION_REQUIRED"}
        try:
            result = self.admission.admit(
                report_path=actual["report_path"],
                result_attestor_config=self.result_attestor_config,
                operator_approval_path=self.operator_approval_path,
                operator_trust_policy=self.operator_trust_policy,
            )
        except Exception as exc:
            return {
                "success": False, "admitted": False,
                "trust": "RESULT_ATTESTED_PENDING_TRUSTED_LEARNING_GATE",
                "reason": f"EXISTING_TRUST_GATE_REJECTED:{type(exc).__name__}",
            }
        return {
            **(result if isinstance(result, dict) else {}),
            "success": bool(isinstance(result, dict) and result.get("success") is True),
            "admitted": bool(isinstance(result, dict) and result.get("success") is True),
        }
