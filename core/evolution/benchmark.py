from __future__ import annotations

import hashlib
import json
import statistics
import time
import tracemalloc
from typing import Any, Callable


BENCHMARK_SCHEMA = "pika.frozen_golden_benchmark.v1"
BENCHMARK_VERSION = "1.0.0"
GOLDEN_CASES = (
    ("json_roundtrip_small", 100, 1),
    ("ast_parse_small", 100, 1),
)
_GOLDEN_HASH = hashlib.sha256(json.dumps(
    {"version": BENCHMARK_VERSION, "cases": GOLDEN_CASES},
    sort_keys=True, separators=(",", ":"),
).encode("utf-8")).hexdigest()


def _percentile(values: list[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * percentile))))
    return ordered[index]


class FrozenGoldenBenchmark:
    """Version-pinned deterministic benchmark harness with tracemalloc peak memory."""

    def __init__(self) -> None:
        self.version = BENCHMARK_VERSION
        self.suite_hash = _GOLDEN_HASH

    def run(self, operations: dict[str, Callable[[], Any]], *, repeats: int = 5) -> dict[str, Any]:
        if set(operations) != {case[0] for case in GOLDEN_CASES}:
            raise ValueError("benchmark operations must exactly match the frozen case IDs")
        if isinstance(repeats, bool) or not isinstance(repeats, int) or not 1 <= repeats <= 15:
            raise ValueError("repeats must be between 1 and 15")
        durations: list[float] = []
        peaks: list[int] = []
        passed = 0
        errors = []
        for _ in range(repeats):
            tracemalloc.start()
            started = time.perf_counter()
            try:
                for case in GOLDEN_CASES:
                    operation = operations[case[0]]
                    for _ in range(case[1]):
                        operation()
                passed += 1
            except Exception as exc:
                errors.append(type(exc).__name__)
            finally:
                durations.append((time.perf_counter() - started) * 1000.0)
                _current, peak = tracemalloc.get_traced_memory()
                peaks.append(int(peak))
                tracemalloc.stop()
        return {
            "schema": BENCHMARK_SCHEMA,
            "version": self.version,
            "suite_hash": self.suite_hash,
            "pass_rate": passed / repeats,
            "regression_count": repeats - passed,
            "median_latency_ms": statistics.median(durations) if durations else None,
            "p95_latency_ms": _percentile(durations, 0.95),
            "peak_memory_bytes": max(peaks) if peaks else None,
            "repeats": repeats,
            "errors": errors[:10],
            "trust": "LOCAL_DETERMINISTIC_BENCHMARK",
        }

    @staticmethod
    def verify_suite(version: str, suite_hash: str) -> bool:
        return version == BENCHMARK_VERSION and suite_hash == _GOLDEN_HASH
