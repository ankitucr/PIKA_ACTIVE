from __future__ import annotations

import builtins
import hashlib
import json
import socket
import urllib.request
from pathlib import Path

import pytest

from core.evolution.resource_governor import ResourceGovernor
from core.evolution.verified_patch_pipeline import VerifiedPatchPipeline
from core.synthesis.ast_catalog import AstTransformCatalog
from core.synthesis.pattern_synthesizer import NativePatternSynthesizer
from core.synthesis.provider import (
    NativeRuleSynthesisProvider,
    SynthesisProvider,
    build_synthesis_provider,
)


def _project(root: Path, filename: str, source: str) -> Path:
    (root / "core").mkdir(parents=True, exist_ok=True)
    (root / "core" / "__init__.py").write_bytes(b"")
    target = root / "core" / filename
    target.write_bytes(source.encode("utf-8"))
    (root / "tests").mkdir(exist_ok=True)
    (root / "tests" / "__init__.py").write_text("", encoding="utf-8")
    return target


def test_default_is_native_and_performs_no_external_import_or_network(
    tmp_path, monkeypatch
):
    project = tmp_path / "project"
    project.mkdir()
    _project(project, "native_case.py", "def is_missing(value):\n    return value == None\n")
    pipeline_root = project / "PIKA_KNOWLEDGE"
    calls = []
    original_import = builtins.__import__

    def guarded_import(name, *args, **kwargs):
        if name == "core.synthesis.ollama_provider":
            calls.append(("import", name))
            raise AssertionError("dormant Ollama adapter was imported on native default path")
        return original_import(name, *args, **kwargs)

    def blocked_network(*args, **kwargs):
        calls.append(("network", "attempted"))
        raise AssertionError("native synthesis attempted network access")

    monkeypatch.setattr(builtins, "__import__", guarded_import)
    monkeypatch.setattr(socket.socket, "connect", blocked_network)
    monkeypatch.setattr(socket, "create_connection", blocked_network)
    monkeypatch.setattr(urllib.request, "urlopen", blocked_network)

    pipeline = VerifiedPatchPipeline(project, knowledge_dir=pipeline_root)
    assert pipeline.synthesis_mode == "native"
    assert pipeline.external_ai_bypassed is True
    assert isinstance(pipeline.provider, NativeRuleSynthesisProvider)

    patch = pipeline.provider.generate_patch({
        "target": "core/native_case.py",
        "baseline_source": "def is_missing(value):\n    return value == None\n",
        "rule_id": "none_comparison_identity_v1",
    })
    test = pipeline.provider.generate_tests({
        "target": "core/native_case.py",
        "baseline_source": "def is_missing(value):\n    return value == None\n",
        "rule_id": "none_comparison_identity_v1",
    })
    assert patch["success"] is True
    assert test["success"] is True
    assert patch["synthesis_mode"] == "native"
    assert patch["external_ai_bypassed"] is True
    assert test["external_ai_bypassed"] is True
    assert calls == []


class _MockExternalProvider(SynthesisProvider):
    name = "test-mock-external"
    synthesis_mode = "mock-external"
    external_ai_bypassed = False

    def __init__(self):
        self.patch_calls = 0
        self.test_calls = 0

    def generate_patch(self, request):
        self.patch_calls += 1
        return {
            "success": True,
            "candidate_source": "def proposed():\n    return 42\n",
            "trust": "UNTRUSTED_SYNTHESIS_PROPOSAL",
        }

    def generate_tests(self, request):
        self.test_calls += 1
        return {"success": False, "error": "test hook stub"}


def test_external_provider_hook_is_dormant_until_explicit_opt_in(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    _project(project, "case.py", "def target():\n    return 1\n")
    mock = _MockExternalProvider()

    default_pipeline = VerifiedPatchPipeline(
        project, knowledge_dir=tmp_path / "default-knowledge", provider=mock
    )
    assert default_pipeline.synthesis_mode == "native"
    assert default_pipeline.external_ai_bypassed is True
    assert isinstance(default_pipeline.provider, NativeRuleSynthesisProvider)
    assert mock.patch_calls == 0

    opted_in = VerifiedPatchPipeline(
        project,
        knowledge_dir=tmp_path / "opted-in-knowledge",
        provider=mock,
        allow_external_synthesis=True,
    )
    assert opted_in.provider is mock
    assert opted_in.synthesis_mode == "external-opt-in"
    proposal = opted_in.provider.generate_patch({"target": "core/case.py"})
    assert proposal["success"] is True
    assert mock.patch_calls == 1


@pytest.mark.parametrize(
    ("case_name", "filename", "source", "hypothesis"),
    [
        (
            "none-identity",
            "none_case.py",
            "def is_missing(value):\n    return value == None\n",
            {
                "rule_id": "none_comparison_identity_v1",
                "symbol": "is_missing",
            },
        ),
        (
            "mutable-default",
            "mutable_case.py",
            "def collect(item, items=[]):\n    items.append(item)\n    return list(items)\n",
            {
                "rule_id": "mutable_default_argument_v1",
                "symbol": "collect",
                "test_spec": {
                    "module": "core.mutable_case",
                    "function": "collect",
                    "calls": [{"args": ["a"]}, {"args": ["b"]}],
                    "expected": [["a"], ["b"]],
                },
            },
        ),
        (
            "strict-type-guard",
            "strict_case.py",
            "def normalize(value):\n    return value.strip()\n",
            {
                "rule_id": "strict_isinstance_guard_v1",
                "symbol": "normalize",
                "guard_spec": {
                    "argument": "value",
                    "type_name": "str",
                    "failure": "raise_type_error",
                },
                "test_spec": {
                    "module": "core.strict_case",
                    "function": "normalize",
                    "args": [7],
                    "kwargs": {},
                    "expected_exception": "TypeError",
                },
            },
        ),
    ],
)
def test_three_seeded_bug_classes_complete_native_red_patch_green_fitness_stage(
    tmp_path, case_name, filename, source, hypothesis
):
    project = tmp_path / case_name
    project.mkdir()
    _project(project, filename, source)
    pipeline = VerifiedPatchPipeline(
        project,
        knowledge_dir=tmp_path / f"{case_name}-knowledge",
        timeout=30,
    )
    target = f"core/{filename}"
    result = pipeline.run_hypothesis({
        "hypothesis_id": f"seeded-{case_name}",
        "target": target,
        "question": f"Reproduce and repair {case_name}",
        **hypothesis,
    })

    assert result["success"] is True, (
        f"status={result.get('status')}, "
        f"red_outcome={result.get('red', {}).get('outcome')}, "
        f"green_error={result.get('green', {}).get('error')}, "
        f"green_reason={result.get('green', {}).get('green_reason')}, "
        f"fitness_errors={result.get('green', {}).get('fitness_gate', {}).get('errors')}, "
        f"baseline_metrics={result.get('green', {}).get('fitness_gate', {}).get('baseline_metrics')}, "
        f"candidate_metrics={result.get('green', {}).get('fitness_gate', {}).get('candidate_metrics')}, "
        f"patch_error={result.get('patch', {}).get('error')}"
    )
    assert result["status"] == "STAGED_VERIFIED_LOCAL"
    assert result["test"]["synthesis_mode"] == "native"
    assert result["test"]["external_ai_bypassed"] is True
    assert result["red"]["status"] == "RED_REPRODUCED"
    assert result["patch"]["success"] is True
    assert result["patch"]["synthesis_mode"] == "native"
    assert result["patch"]["external_ai_bypassed"] is True
    assert result["green"]["state"] == "GREEN_VERIFIED"
    fitness = result["green"]["fitness_gate"]
    assert fitness["passed"] is True
    assert fitness["candidate_metrics"]["peak_memory_bytes"] > 0
    assert fitness["baseline_metrics"]["peak_memory_bytes"] > 0
    assert result["staged"]["promotion_allowed"] is False
    assert (project / target).read_bytes() == source.encode("utf-8")

    metadata_path = (
        pipeline.engine.candidates
        / result["staged"]["candidate_id"]
        / "candidate.json"
    )
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    phase60 = metadata["phase60"]
    assert phase60["synthesis_mode"] == "native"
    assert phase60["external_ai_bypassed"] is True


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_native_verified_pipeline_preserves_lf_and_crlf_baseline_bytes(tmp_path, newline):
    source = newline.join([
        "def collect(item, items=[]):",
        "    items.append(item)",
        "    return list(items)",
        "",
    ])
    project = tmp_path / "newline-project"
    project.mkdir()
    target_file = _project(project, "newline_case.py", source)
    original_bytes = source.encode("utf-8")
    original_sha = hashlib.sha256(original_bytes).hexdigest()

    pipeline = VerifiedPatchPipeline(
        project,
        knowledge_dir=tmp_path / "newline-knowledge",
        timeout=30,
    )
    result = pipeline.run_hypothesis({
        "hypothesis_id": "newline-baseline-regression",
        "target": "core/newline_case.py",
        "question": "Verify exact-byte baseline hashing across newline conventions",
        "rule_id": "mutable_default_argument_v1",
        "symbol": "collect",
        "test_spec": {
            "module": "core.newline_case",
            "function": "collect",
            "calls": [{"args": ["a"]}, {"args": ["b"]}],
            "expected": [["a"], ["b"]],
        },
    })

    assert result["success"] is True, (
        f"status={result.get('status')}, "
        f"red_reason={result.get('red', {}).get('reason')}, "
        f"red_outcome={result.get('red', {}).get('outcome')}, "
        f"patch_error={result.get('patch', {}).get('error')}, "
        f"green_error={result.get('green', {}).get('error')}"
    )
    assert result["status"] == "STAGED_VERIFIED_LOCAL"
    assert result["red"]["status"] == "RED_REPRODUCED"
    assert result["patch"]["success"] is True
    assert result["green"]["state"] == "GREEN_VERIFIED"
    assert result["green"]["fitness_gate"]["passed"] is True
    assert result["staged"]["promotion_allowed"] is False
    assert target_file.read_bytes() == original_bytes

    test = result["test"]
    assert test["baseline_sha256"] == original_sha
    baseline_root = Path(test["baseline_root"])
    assert (baseline_root / "core/newline_case.py").read_bytes() == original_bytes
    test_file = baseline_root / test["test_path"]
    assert hashlib.sha256(test_file.read_bytes()).hexdigest() == test["test_sha256"]
    assert b"\r" not in test_file.read_bytes()

    patch = result["patch"]
    assert patch["baseline_sha256"] == original_sha
    assert "\r" not in patch["diff"]

    metadata_path = (
        pipeline.engine.candidates
        / result["staged"]["candidate_id"]
        / "candidate.json"
    )
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    candidate_file = Path(metadata["workspace"]) / "core/newline_case.py"
    candidate_bytes = candidate_file.read_bytes()
    assert metadata["base_sha256"] == original_sha
    assert hashlib.sha256(candidate_bytes).hexdigest() == metadata["candidate_sha256"]
    assert candidate_bytes == patch["candidate_source"].encode("utf-8")


def test_phase59_resource_governor_pressure_throttles_pipeline_cycle(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    _project(project, "limited.py", "def target(value):\n    return value == None\n")
    governor = ResourceGovernor(project, max_concurrency=1)
    monkeypatch.setattr(governor, "can_run", lambda workload: (False, "simulated_low_memory"))
    monkeypatch.setattr(
        governor,
        "throttle",
        lambda workload: {
            "workload": workload,
            "allowed": False,
            "reason": "simulated_low_memory",
            "under_pressure": True,
            "batch_size": 1,
            "concurrency": 1,
            "delay_seconds": 1.0,
        },
    )
    pipeline = VerifiedPatchPipeline(
        project,
        knowledge_dir=tmp_path / "knowledge",
        resource_governor=governor,
    )
    result = pipeline.run_hypothesis({
        "hypothesis_id": "governor-gated",
        "target": "core/limited.py",
        "rule_id": "none_comparison_identity_v1",
        "symbol": "target",
    })
    assert result["status"] == "THROTTLED"
    assert result["resource_policy"]["batch_size"] == 1
    assert result["resource_policy"]["concurrency"] == 1
    assert not list(pipeline.workspace_root.iterdir())


def test_ast_catalog_exposes_reviewed_resilience_transform_registry(tmp_path):
    catalog = AstTransformCatalog(tmp_path)
    assert {
        "mutable_default_argument_v1",
        "strict_isinstance_guard_v1",
        "bare_except_narrowing_v1",
        "bounded_retry_backoff_v1",
        "context_manager_safety_v1",
        "syntax_repair_v1",
    }.issubset(catalog.RULES)

    samples = [
        (
            "mutable_default_argument_v1",
            "def collect(item, items=[]):\n    items.append(item)\n    return items\n",
            {"symbol": "collect"},
        ),
        (
            "strict_isinstance_guard_v1",
            "def parse(value):\n    return value.strip()\n",
            {"symbol": "parse", "guard_spec": {"argument": "value", "type_name": "str"}},
        ),
        (
            "bare_except_narrowing_v1",
            "def recover():\n    try:\n        return 1\n    except:\n        return 0\n",
            {"symbol": "recover"},
        ),
        (
            "bounded_retry_backoff_v1",
            "from __future__ import annotations\n\ndef fetch():\n    return call_service()\n",
            {"symbol": "fetch", "retry_spec": {"max_attempts": 3, "base_delay_ms": 1,
             "exceptions": ["TimeoutError"]}},
        ),
        (
            "context_manager_safety_v1",
            "def read_file(path):\n    handle = open(path)\n    return handle.read()\n",
            {"symbol": "read_file"},
        ),
    ]
    for rule_id, source, request in samples:
        proposal = catalog.apply(source, rule_id, request)
        import ast
        ast.parse(proposal["candidate_source"])


def test_verified_pattern_synthesizer_ranks_hash_bound_extractor_and_memory_lessons(tmp_path):
    source = "def is_missing(value):\n    return value == None\n"
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
    data = tmp_path / "data"
    data.mkdir()
    (data / "pika_native_engineering_knowledge.json").write_text(
        json.dumps({
            "facts": [{
                "id": "verified-extractor-pattern",
                "rule_id": "none_comparison_identity_v1",
                "source_sha256": digest,
                "path": "core/pattern_case.py",
                "verification_status": "VERIFIED_FOR_REUSE",
                "evidence": [{"source": "trusted-test"}],
                "evidence_count": 10,
            }]
        }),
        encoding="utf-8",
    )
    (data / "memory.json").write_text(
        json.dumps({
            "lessons": [{
                "id": "verified-memory-pattern",
                "rule_id": "none_comparison_identity_v1",
                "source_sha256": digest,
                "path": "core/pattern_case.py",
                "verification_status": "VERIFIED_FOR_REUSE",
                "provenance": {"record": "verified"},
                "confidence_score": 90,
            }]
        }),
        encoding="utf-8",
    )
    synth = NativePatternSynthesizer(tmp_path)
    candidates = synth.synthesize({
        "target": "core/pattern_case.py",
        "baseline_source": source,
        "symbol": "is_missing",
    })
    assert len(candidates) == 2
    assert candidates[0]["ast_validated"] is True
    assert candidates[0]["source"] in {"native_knowledge_extractor", "memory_manager"}
    assert all(item["external_ai_bypassed"] is True for item in candidates)
