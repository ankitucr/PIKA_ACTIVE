from __future__ import annotations

import hashlib
from pathlib import Path

from core.evolution.knowledge_verification import (
    ATTESTED_SCHEMA,
    CLAIM_STATUS,
    KnowledgeVerificationOrchestrator,
)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class FakeUncertainty:
    def snapshot(self):
        return {
            "unresolved_unknowns": [{"concept": "transport framing"}],
            "unresolved_contradictions": [{"left": "framing is optional", "right": "framing is mandatory"}],
        }


class FakeGovernor:
    def __init__(self, allowed=True):
        self.allowed = allowed
        self.entered = 0

    def can_run(self, workload):
        return self.allowed, "resources_available" if self.allowed else "low_available_memory"

    def throttle(self, workload):
        return {"allowed": self.allowed, "reason": "fixture", "delay_seconds": 0}

    def workload(self, name):
        class Context:
            def __enter__(inner):
                self.entered += 1
            def __exit__(inner, *_):
                self.entered -= 1
        return Context()


class FakeExperimentEngine:
    def __init__(self, result=None):
        self.result = result or {"schema": "pika.phase37.local-experiment.v1", "decision": "LOCAL_ONLY"}
        self.staged = None

    def stage_candidate(self, *args, **kwargs):
        self.staged = kwargs
        return {"candidate_id": "a" * 32, "success": True}

    def evaluate_candidate(self, candidate_id, **kwargs):
        return dict(self.result, candidate_id=candidate_id)


class FakeAdmission:
    def __init__(self):
        self.calls = 0

    def admit(self, **kwargs):
        self.calls += 1
        return {"success": True, "trust": "TRUSTED_OPERATOR_ADMITTED"}


def _claim(tmp_path: Path):
    test = tmp_path / "tests" / "test_contract.py"
    test.parent.mkdir()
    test.write_text("def test_contract():\n    assert 2 + 2 == 4\n", encoding="utf-8")
    source = tmp_path / "sample.md"
    source.write_text("A source document fixture.", encoding="utf-8")
    return {
        "claim_id": "claim-1",
        "statement": "A bounded fixture contract should be reproducible.",
        "status": CLAIM_STATUS,
        "source": "fixture:sample.md",
        "source_sha256": _sha(source.read_text(encoding="utf-8")),
        "test_specs": [{"path": "tests/test_contract.py", "sha256": hashlib.sha256(test.read_bytes()).hexdigest()}],
        "candidate": {
            "target": "sample.py",
            "candidate_text": "VALUE = 2\n",
        },
    }


def test_selection_prioritizes_unverified_claims_and_uncertainty(tmp_path):
    orchestrator = KnowledgeVerificationOrchestrator(tmp_path, uncertainty_ledger=FakeUncertainty())
    rows = [
        {"status": "OLD", "statement": "ordinary item"},
        {"status": CLAIM_STATUS, "concept": "transport framing", "statement": "framing is mandatory"},
        {"status": CLAIM_STATUS, "statement": "unrelated observation"},
    ]
    selected = orchestrator.select_claims(rows, limit=2)
    assert selected[0]["concept"] == "transport framing"
    assert selected[0]["_selection_score"] > selected[1]["_selection_score"]


def test_create_experiment_pins_test_and_source_hash_and_stages_candidate(tmp_path):
    (tmp_path / "sample.py").write_text("VALUE = 1\n", encoding="utf-8")
    engine = FakeExperimentEngine()
    orchestrator = KnowledgeVerificationOrchestrator(tmp_path, experiment_engine=engine)
    claim = _claim(tmp_path)
    created = orchestrator.create_experiment(claim)
    assert created["success"] is True
    assert created["source_sha256"]
    assert created["candidate_id"] == "a" * 32
    assert created["test_specs"][0]["sha256"] == claim["test_specs"][0]["sha256"]
    assert created["timeout_seconds"] <= 60
    assert created["network_access"] is False


def test_resource_governor_blocks_execution(tmp_path):
    (tmp_path / "sample.py").write_text("VALUE = 1\n", encoding="utf-8")
    governor = FakeGovernor(allowed=False)
    engine = FakeExperimentEngine()
    orchestrator = KnowledgeVerificationOrchestrator(
        tmp_path, experiment_engine=engine, resource_governor=governor
    )
    claim = _claim(tmp_path)
    created = orchestrator.create_experiment(claim)
    result = orchestrator.execute_experiment(created["experiment_id"])
    assert result["status"] == "THROTTLED"
    assert governor.entered == 0


def test_local_or_unattested_report_is_never_submitted_to_admission(tmp_path):
    admission = FakeAdmission()
    orchestrator = KnowledgeVerificationOrchestrator(
        tmp_path, admission=admission,
        result_attestor_config="attestors.json",
        operator_approval_path="approval.json",
        operator_trust_policy=object(),
    )
    result = orchestrator.admit_verified_claim({"schema": "pika.phase37.local-experiment.v1", "trust": "UNVERIFIED_LOCAL"})
    assert result["admitted"] is False
    assert admission.calls == 0


def test_attested_report_flows_through_existing_admission_gate(tmp_path):
    admission = FakeAdmission()
    orchestrator = KnowledgeVerificationOrchestrator(
        tmp_path, admission=admission,
        result_attestor_config="attestors.json",
        operator_approval_path="approval.json",
        operator_trust_policy=object(),
    )
    result = orchestrator.admit_verified_claim({
        "schema": ATTESTED_SCHEMA,
        "report_path": str(tmp_path / "attested-report.json"),
        "decision": "NO_SIGNIFICANT_IMPROVEMENT_RESULT_ATTESTED",
    })
    assert result["admitted"] is True
    assert admission.calls == 1


def test_experiment_executes_only_through_configured_bounded_runner(tmp_path):
    (tmp_path / "sample.py").write_text("VALUE = 1\n", encoding="utf-8")
    engine = FakeExperimentEngine()
    governor = FakeGovernor()
    orchestrator = KnowledgeVerificationOrchestrator(
        tmp_path, experiment_engine=engine, resource_governor=governor
    )
    claim = _claim(tmp_path)
    created = orchestrator.create_experiment(claim)
    result = orchestrator.execute_experiment(created["experiment_id"])
    assert result["status"] == "LOCAL_ONLY_UNVERIFIED"
    assert result["admitted"] is False
    assert result["trust"] == "UNVERIFIED_LOCAL"
    assert governor.entered == 0


class FakePlanner:
    def __init__(self, module):
        self.module = module

    def plan(self, repository, target):
        assert repository == "owner/repo"
        assert target == "src/target.py"
        return {
            "success": True,
            "test_selection": {
                "trust": "UNVERIFIED_STATIC_TEST_SELECTION",
                "commit": "fixture-commit",
                "modules": [self.module],
            },
        }


def test_native_test_impact_planner_selection_is_hash_pinned(tmp_path):
    planned = tmp_path / "data" / "github_code_corpus" / "owner" / "repo" / "tests" / "test_probe.py"
    planned.parent.mkdir(parents=True)
    planned.write_bytes(b"def test_probe():\\n    assert 3 * 3 == 9\\n")
    digest = hashlib.sha256(planned.read_bytes()).hexdigest()
    planner = FakePlanner({"path": "tests/test_probe.py", "sha256": digest, "module_entity": "test_probe"})
    orchestrator = KnowledgeVerificationOrchestrator(tmp_path, test_impact_planner=planner)
    created = orchestrator.create_experiment({
        "claim_id": "planner-claim",
        "statement": "A native planner-selected contract has a pinned fixture test.",
        "status": CLAIM_STATUS,
        "source_sha256": _sha("fixture source document"),
        "repository": "owner/repo",
        "target": "src/target.py",
    })
    assert created["test_specs"] == [{
        "path": "data/github_code_corpus/owner/repo/tests/test_probe.py",
        "sha256": digest,
        "source": "native_test_impact_planner",
        "repository": "owner/repo",
        "commit": "fixture-commit",
        "module_entity": "test_probe",
    }]
