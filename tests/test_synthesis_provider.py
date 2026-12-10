from __future__ import annotations

import ast
import hashlib

from core.synthesis.ollama_provider import OllamaSynthesisProvider
from core.synthesis.patch_validator import PatchValidator
from core.synthesis.provider import (
    CompositeSynthesisProvider,
    NativeRuleSynthesisProvider,
)


class StubProvider:
    name = "offline-stub"

    def available(self):
        return True

    def generate_patch(self, request):
        return {"success": False, "error": "stub_no_patch"}

    def generate_tests(self, request):
        return {"success": False, "error": "stub_no_tests"}


def test_native_provider_emits_untrusted_hash_bound_proposal(tmp_path):
    provider = NativeRuleSynthesisProvider(workspace_root=tmp_path)
    baseline = "def is_missing(value):\n    return value == None\n"
    result = provider.generate_patch({
        "target": "core/service.py",
        "baseline_source": baseline,
        "rule_id": "none_comparison_identity_v1",
    })
    assert result["success"] is True
    assert result["candidate_source"] == "def is_missing(value):\n    return value is None\n"
    assert result["baseline_sha256"] == hashlib.sha256(baseline.encode()).hexdigest()
    assert result["trust"] == "UNTRUSTED_SYNTHESIS_PROPOSAL"
    assert result["source_written"] is False


def test_native_provider_can_propose_a_deterministic_syntax_repair(tmp_path):
    provider = NativeRuleSynthesisProvider(workspace_root=tmp_path)
    baseline = "def f(value)\n    return value\n"
    result = provider.generate_patch({
        "target": "core/service.py",
        "baseline_source": baseline,
        "rule_id": "syntax_repair_v1",
    })
    assert result["success"] is True
    assert result["candidate_source"] == "def f(value):\n    return value\n"
    checked = PatchValidator().validate({
        "target": "core/service.py",
        "baseline_source": baseline,
        "baseline_sha256": hashlib.sha256(baseline.encode()).hexdigest(),
        "candidate_source": result["candidate_source"],
        "diff": result["diff"],
        "allow_syntax_repair": True,
    })
    assert checked["success"] is True
    assert checked["baseline_ast_valid"] is False
    assert checked["syntax_repair_mode"] is True


def test_composite_provider_falls_through_to_native_and_never_trusts_output(tmp_path):
    native = NativeRuleSynthesisProvider(workspace_root=tmp_path)
    composite = CompositeSynthesisProvider([StubProvider(), native])
    baseline = "def is_missing(value):\n    return value == None\n"
    result = composite.generate_patch({
        "target": "core/service.py",
        "baseline_source": baseline,
        "rule_id": "none_comparison_identity_v1",
    })
    assert result["success"] is True
    assert result["provider"] == native.name
    assert result["provider_output_is_data_only"] is True
    assert result["trust"] == "UNTRUSTED_SYNTHESIS_PROPOSAL"


def test_patch_validator_checks_ast_diff_and_baseline_digest():
    baseline = "def f(value):\n    return value == None\n"
    candidate = "def f(value):\n    return value is None\n"
    import difflib
    diff = "".join(difflib.unified_diff(
        baseline.splitlines(keepends=True), candidate.splitlines(keepends=True),
        fromfile="baseline/core/a.py", tofile="candidate/core/a.py",
    ))
    validator = PatchValidator()
    valid = validator.validate({
        "target": "core/a.py",
        "baseline_source": baseline,
        "baseline_sha256": hashlib.sha256(baseline.encode()).hexdigest(),
        "candidate_source": candidate,
        "diff": diff,
    })
    assert valid["success"] is True
    assert valid["ast_valid"] is True
    assert valid["baseline_hash_verified"] is True
    rejected = validator.validate({
        "target": "core/a.py",
        "baseline_source": baseline,
        "baseline_sha256": "0" * 64,
        "candidate_source": candidate,
    })
    assert rejected["success"] is False


def test_patch_validator_rejects_new_dynamic_execution_pattern():
    baseline = "def f(value):\n    return value\n"
    candidate = "def f(value):\n    return eval(value)\n"
    result = PatchValidator().validate({
        "target": "core/a.py",
        "baseline_source": baseline,
        "baseline_sha256": hashlib.sha256(baseline.encode()).hexdigest(),
        "candidate_source": candidate,
    })
    assert result["success"] is False
    assert "forbidden patterns introduced" in result["error"]


def test_ollama_unavailable_is_graceful_and_does_not_touch_network():
    provider = OllamaSynthesisProvider(base_url="http://127.0.0.1:1", timeout=1)
    assert provider.available() is False


def test_structured_test_proposal_parses_as_real_ast(tmp_path):
    provider = NativeRuleSynthesisProvider(workspace_root=tmp_path)
    result = provider.generate_tests({
        "target": "core/service.py",
        "baseline_source": "def is_missing(value):\n    return value == None\n",
        "rule_id": "none_comparison_identity_v1",
    })
    assert result["success"] is True
    tree = ast.parse(result["test_source"])
    assert any(isinstance(node, ast.FunctionDef) and node.name.startswith("test_")
               for node in tree.body)
