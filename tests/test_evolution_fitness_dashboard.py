from __future__ import annotations

import json

from core.evolution.benchmark import BENCHMARK_VERSION, FrozenGoldenBenchmark
from core.evolution.dashboard_report import EvolutionDashboardReport
from core.evolution.fitness import EvolutionFitnessGate


def test_fitness_gate_rejects_regression_latency_and_memory_degradation():
    gate = EvolutionFitnessGate(latency_tolerance=0.1, memory_tolerance=0.1)
    baseline = {"pass_rate": 1.0, "regression_count": 0, "latency_ms": 10.0,
                "p95_latency_ms": 15.0, "peak_memory_bytes": 1000}
    good = {"pass_rate": 1.0, "regression_count": 0, "latency_ms": 9.0,
            "p95_latency_ms": 13.0, "peak_memory_bytes": 900}
    assert gate.evaluate(baseline, good)["passed"] is True
    assert gate.pareto_dominates(baseline, good) is True
    bad = {"pass_rate": 0.9, "regression_count": 1, "latency_ms": 20.0, "peak_memory_bytes": 1500}
    report = gate.evaluate(baseline, bad)
    assert report["passed"] is False
    assert "candidate_introduces_regressions" in report["errors"]
    assert "latency_degraded_beyond_tolerance" in report["errors"]
    assert "peak_memory_degraded_beyond_tolerance" in report["errors"]
    p95_bad = {"pass_rate": 1.0, "regression_count": 0, "latency_ms": 10.0,
               "p95_latency_ms": 20.0, "peak_memory_bytes": 1000}
    assert "p95_latency_degraded_beyond_tolerance" in gate.evaluate(baseline, p95_bad)["errors"]


def test_frozen_benchmark_is_version_and_hash_pinned():
    benchmark = FrozenGoldenBenchmark()
    operations = {
        "json_roundtrip_small": lambda: json.loads(json.dumps({"value": 1})),
        "ast_parse_small": lambda: compile("value = 1", "<benchmark>", "exec"),
    }
    result = benchmark.run(operations, repeats=2)
    assert result["pass_rate"] == 1.0
    assert result["regression_count"] == 0
    assert result["median_latency_ms"] >= 0
    assert result["p95_latency_ms"] >= 0
    assert result["peak_memory_bytes"] > 0
    assert FrozenGoldenBenchmark.verify_suite(BENCHMARK_VERSION, result["suite_hash"])
    assert not FrozenGoldenBenchmark.verify_suite("future", result["suite_hash"])


def test_dashboard_counts_only_result_attested_fitness_wins(tmp_path):
    dashboard = EvolutionDashboardReport(tmp_path / "knowledge")
    dashboard.record_candidate(
        candidate_hash="a" * 64, test_manifest_hash="b" * 64,
        fitness_report={"passed": True, "latency_ms": 9.0, "peak_memory_bytes": 900},
        risk_classification={"tier": 1},
        attestation_report=None,
    )
    dashboard.record_candidate(
        candidate_hash="c" * 64, test_manifest_hash="d" * 64,
        fitness_report={"passed": False, "latency_ms": 20.0, "peak_memory_bytes": 1500},
        risk_classification={"tier": 2},
        attestation_report=None,
    )
    report = dashboard.build()
    assert report["candidate_count"] == 2
    assert report["synthesis_mode"] == "native"
    assert report["external_ai_bypassed"] is True
    assert report["verified_improvements"] == []
    assert report["regressions_blocked"] == ["c" * 64]
    assert report["local_only_candidates"] == ["a" * 64, "c" * 64]
    dashboard.record_candidate(
        candidate_hash="e" * 64, test_manifest_hash="f" * 64,
        fitness_report={
            "passed": True,
            "candidate_metrics": {
                "latency_ms": 8.0,
                "p95_latency_ms": 11.0,
                "peak_memory_bytes": 800,
            },
        },
        risk_classification={"tier": 1},
        attestation_report={
            "evidence_class": "INDEPENDENT_OS_RESULT_ATTESTATION",
            "decision": "PERFORMANCE_IMPROVEMENT_RESULT_ATTESTED",
            "report_sha256": "9" * 64,
        },
    )
    report = dashboard.build()
    assert report["verified_improvements"] == ["e" * 64]
    assert report["p95_latency_trend_ms"][-1] == {"candidate_hash": "e" * 64, "value": 11.0}
    assert report["peak_memory_trend_bytes"][-1] == {"candidate_hash": "e" * 64, "value": 800}
    assert (tmp_path / "knowledge" / "EVOLUTION_DASHBOARD.json").is_file()
