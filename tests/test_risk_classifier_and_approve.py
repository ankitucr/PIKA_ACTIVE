from __future__ import annotations

import hashlib
import json
from pathlib import Path

from core.evolution.approval import EvolutionApprovalManager
from core.evolution.risk_classifier import EvolutionRiskClassifier


def test_risk_classifier_assigns_low_core_and_trust_tiers():
    classifier = EvolutionRiskClassifier()
    low = classifier.classify([{"path": "plugins/formatters/plain_text.py"}])
    core = classifier.classify([{"path": "core/brain/planner.py"}])
    trust = classifier.classify([{"path": "core/phase36/result_attestation.py"}])
    assert low["tier"] == 1
    assert core["tier"] == 2
    assert trust["tier"] == 3
    assert classifier.promotion_tier(trust, "global").startswith("TIER_3_SIGNED")
    assert classifier.promotion_tier(low, "local") == "TIER_1_LOCAL_EXPERIMENT_ONLY"


def test_approval_is_bound_to_candidate_test_risk_fitness_and_attestation(tmp_path, monkeypatch):
    root = tmp_path / "project"
    knowledge = root / "PIKA_KNOWLEDGE"
    candidates = knowledge / "PHASE60_STAGED" / "PHASE37_EXPERIMENTS" / "candidates"
    candidate_id = "a" * 32
    candidate_root = candidates / candidate_id
    workspace = candidate_root / "workspace"
    (workspace / "plugins" / "formatters").mkdir(parents=True)
    (workspace / "tests").mkdir()
    source = "def normalize(value):\n    return value.strip()\n"
    test = "def test_normalize():\n    assert True\n"
    (workspace / "plugins" / "formatters" / "plain_text.py").write_text(source, encoding="utf-8")
    (workspace / "tests" / "test_plain_text.py").write_text(test, encoding="utf-8")
    source_sha = hashlib.sha256(source.encode()).hexdigest()
    test_sha = hashlib.sha256(test.encode()).hexdigest()
    test_hashes = {"tests/test_plain_text.py": test_sha}
    canonical = lambda value: json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    test_manifest_sha = hashlib.sha256(canonical(test_hashes)).hexdigest()
    risk = EvolutionRiskClassifier().classify([{"path": "plugins/formatters/plain_text.py"}])
    phase60 = {
        "schema": "pika.phase60.verified-candidate.v1",
        "candidate_sha256": source_sha,
        "test_manifest_hash": test_manifest_sha,
        "test_hashes": test_hashes,
        "red_proof": {"success": True},
        "green_report_sha256": "1" * 64,
        "fitness_gate": {"passed": True, "errors": [], "latency_ms": 1.0, "peak_memory_bytes": 128},
        "risk_classification": risk,
        "attestation": "NOT_ATTESTED_LOCAL_RUN",
        "promotion_allowed": False,
        "trust": "UNVERIFIED_LOCAL",
    }
    metadata = {
        "schema": "pika.phase37.candidate.v1",
        "candidate_id": candidate_id,
        "target": "plugins/formatters/plain_text.py",
        "candidate_sha256": source_sha,
        "workspace": str(workspace),
        "phase60": phase60,
    }
    (candidate_root).mkdir(parents=True, exist_ok=True)
    (candidate_root / "candidate.json").write_text(json.dumps(metadata), encoding="utf-8")
    (root / "PIKA_KNOWLEDGE").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("PIKA_EVOLUTION_MODE", "local")
    monkeypatch.setenv("PIKA_LOCAL_FREE_EXPERIMENTATION", "1")

    result = EvolutionApprovalManager(root, candidates).handle_approval(candidate_id)

    assert result["success"] is True
    assert result["acknowledged"] is True
    assert result["candidate_hash"] == source_sha
    assert result["test_manifest_hash"] == test_manifest_sha
    assert result["risk_classification_sha256"] == hashlib.sha256(canonical(risk)).hexdigest()
    assert result["fitness_report_sha256"] == hashlib.sha256(canonical(phase60["fitness_gate"])).hexdigest()
    assert result["promotion_allowed"] is False


def test_approval_rejects_test_tampering(tmp_path, monkeypatch):
    root = tmp_path / "project"
    knowledge = root / "PIKA_KNOWLEDGE"
    candidates = knowledge / "PHASE60_STAGED" / "PHASE37_EXPERIMENTS" / "candidates"
    candidate_id = "b" * 32
    candidate_root = candidates / candidate_id
    workspace = candidate_root / "workspace"
    target = workspace / "plugins" / "formatter.py"
    test_file = workspace / "tests" / "test_formatter.py"
    target.parent.mkdir(parents=True)
    test_file.parent.mkdir(parents=True)
    target.write_text("def f(): return 1\n", encoding="utf-8")
    test_file.write_text("def test_f(): assert True\n", encoding="utf-8")
    sha = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
    test_hashes = {"tests/test_formatter.py": sha(test_file)}
    canonical = lambda value: json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    risk = EvolutionRiskClassifier().classify([{"path": "plugins/formatter.py"}])
    phase60 = {"schema": "pika.phase60.verified-candidate.v1",
               "candidate_sha256": sha(target),
               "test_manifest_hash": hashlib.sha256(canonical(test_hashes)).hexdigest(),
               "green_report_sha256": "2" * 64,
               "test_hashes": test_hashes, "fitness_gate": {"passed": True},
               "risk_classification": risk, "attestation": "NOT_ATTESTED_LOCAL_RUN",
               "promotion_allowed": False, "trust": "UNVERIFIED_LOCAL"}
    metadata = {"schema": "pika.phase37.candidate.v1", "candidate_id": candidate_id,
                "target": "plugins/formatter.py", "candidate_sha256": sha(target),
                "workspace": str(workspace), "phase60": phase60}
    candidate_root.mkdir(parents=True, exist_ok=True)
    (candidate_root / "candidate.json").write_text(json.dumps(metadata), encoding="utf-8")
    test_file.write_text("def test_f(): assert False\n", encoding="utf-8")
    monkeypatch.setenv("PIKA_EVOLUTION_MODE", "local")

    result = EvolutionApprovalManager(root, candidates).handle_approval(candidate_id)
    assert result["success"] is False
    assert "test manifest hash mismatch" in result["error"]
