from __future__ import annotations

import json
from pathlib import Path

from core.evolution.verified_patch_pipeline import VerifiedPatchPipeline


def _seed_project(root: Path):
    (root / "core").mkdir(parents=True)
    (root / "core" / "__init__.py").write_text("", encoding="utf-8")
    (root / "core" / "service.py").write_text(
        "def is_boundary(value):\n    return value < 0\n", encoding="utf-8"
    )
    (root / "tests").mkdir()
    (root / "tests" / "__init__.py").write_text("", encoding="utf-8")
    (root / "tests" / "test_service.py").write_text(
        "from core.service import is_boundary\n"
        "def test_existing_contract():\n"
        "    assert is_boundary(-1) is True\n", encoding="utf-8"
    )


def test_end_to_end_red_patch_green_stage_on_seeded_failure(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    _seed_project(project)
    knowledge = tmp_path / "knowledge"
    pipeline = VerifiedPatchPipeline(project, knowledge_dir=knowledge, timeout=20)
    hypothesis = {
        "hypothesis_id": "seeded-boundary-regression",
        "target": "core/service.py",
        "rule_id": "literal_replacement_v1",
        "patch_spec": {"before": "value < 0", "after": "value <= 0"},
        "test_spec": {
            "module": "core.service",
            "function": "is_boundary",
            "args": [0],
            "kwargs": {},
            "expected": True,
        },
        "question": "Does the boundary predicate include zero?",
        "regression_test_paths": ["tests/test_service.py"],
    }

    result = pipeline.run_hypothesis(hypothesis)

    assert result["success"] is True, result
    assert result["status"] == "STAGED_VERIFIED_LOCAL"
    assert result["red"]["success"] is True
    assert result["red"]["status"] == "RED_REPRODUCED"
    assert result["patch"]["success"] is True
    assert result["patch"]["candidate_source"].count("value <= 0") == 1
    assert result["green"]["success"] is True
    assert result["green"]["state"] == "GREEN_VERIFIED"
    assert result["green"]["fitness_gate"]["passed"] is True
    assert result["green"]["fitness_gate"]["candidate_metrics"]["peak_memory_bytes"] > 0
    assert result["green"]["fitness_gate"]["baseline_metrics"]["peak_memory_bytes"] > 0
    assert result["staged"]["promotion_allowed"] is False
    assert (project / "core" / "service.py").read_text(encoding="utf-8") == (
        "def is_boundary(value):\n    return value < 0\n"
    )


def test_red_must_fail_before_patch_or_stage(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    _seed_project(project)
    pipeline = VerifiedPatchPipeline(project, knowledge_dir=tmp_path / "knowledge", timeout=20)
    test = pipeline.create_reproduction_test({
        "hypothesis_id": "not-a-real-failure",
        "target": "core/service.py",
        "rule_id": "literal_replacement_v1",
        "test_spec": {"function": "is_boundary", "args": [-1], "kwargs": {}, "expected": True},
    })
    assert test["success"] is True
    red = pipeline.verify_red(test)
    assert red["success"] is False
    assert red["status"] == "RED_NOT_REPRODUCED"
    patch = pipeline.generate_patch({"test": test, "red_proof": red, "rule_id": "literal_replacement_v1"})
    assert patch["success"] is False
    assert patch["state"] == "PATCH_REJECTED"


def test_pipeline_rejects_stale_hypothesis_source_hash(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    _seed_project(project)
    import hashlib
    pipeline = VerifiedPatchPipeline(project, knowledge_dir=tmp_path / "knowledge")
    test = pipeline.create_reproduction_test({
        "target": "core/service.py",
        "finding": {"path": "core/service.py", "source_sha256": "0" * 64, "rule": "long_function"},
        "rule_id": "literal_replacement_v1",
        "test_spec": {"function": "is_boundary", "args": [0], "kwargs": {}, "expected": True},
    })
    assert test["success"] is False
    assert "stale" in test["error"]
