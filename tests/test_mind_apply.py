import hashlib
from pathlib import Path

import pytest

from core.evolution.verified_patch_pipeline import VerifiedPatchPipeline
from core.mind.apply import apply_candidate

OLD = "def f():\n    return 1\n"
NEW = "def f():\n    return 2\n"


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def stage(root: Path, target: str) -> str:
    (root / target).parent.mkdir(parents=True, exist_ok=True)
    (root / target).write_bytes(OLD.encode())
    (root / "tests").mkdir(exist_ok=True)
    (root / "tests/test_f.py").write_text("def test_ok():\n    pass\n")
    pipeline = VerifiedPatchPipeline(root)
    baseline = pipeline._snapshot()
    result = pipeline.stage_candidate({
        "success": True, "state": "GREEN_VERIFIED", "red_proof": {"success": True},
        "fitness_gate": {"passed": True}, "baseline_root": str(baseline), "target": target,
        "baseline_sha256": sha(OLD), "candidate_source": NEW, "candidate_sha256": sha(NEW),
        "test_paths": ["tests/test_f.py"], "green_report_sha256": "a" * 64,
    })
    assert result["success"], result
    return result["candidate_id"]


yes = lambda prompt: prompt.rsplit("'", 2)[1]


@pytest.mark.parametrize("after,applied", [(set(), True), ({"tests/x::broken"}, False), (None, False)])
def test_apply_keeps_only_when_no_new_failure(tmp_path, after, applied):
    candidate = stage(tmp_path, "tools/leaf.py")
    results = iter([set(), after])
    report = apply_candidate(tmp_path, candidate, confirm=yes, tests=lambda _: next(results))
    assert report["success"] is applied, report
    assert (tmp_path / "tools/leaf.py").read_text() == (NEW if applied else OLD)


def test_apply_needs_typed_approval_and_protects_gates(tmp_path):
    candidate = stage(tmp_path, "tools/leaf.py")
    report = apply_candidate(tmp_path, candidate, confirm=lambda _: "y", tests=lambda _: set())
    assert report["error"] == "not_approved"
    gate = stage(tmp_path, "core/mind/gate.py")
    report = apply_candidate(tmp_path, gate, confirm=yes, tests=lambda _: set())
    assert report["error"] == "protected_path"
