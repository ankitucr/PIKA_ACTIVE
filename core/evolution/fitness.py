from __future__ import annotations

import math
from typing import Any


class EvolutionFitnessGate:
    """Rejects new regressions and metric degradation outside pinned tolerances."""

    def __init__(self, *, latency_tolerance: float = 0.10, memory_tolerance: float = 0.10) -> None:
        self.latency_tolerance = max(0.0, min(float(latency_tolerance), 2.0))
        self.memory_tolerance = max(0.0, min(float(memory_tolerance), 2.0))

    @staticmethod
    def _number(value: Any, field: str) -> float | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)) or value < 0:
            raise ValueError(f"{field} must be a finite non-negative number")
        return float(value)

    def pareto_dominates(self, baseline: dict[str, Any], candidate: dict[str, Any]) -> bool:
        try:
            base_pass = self._number(baseline.get("pass_rate"), "baseline.pass_rate")
            cand_pass = self._number(candidate.get("pass_rate"), "candidate.pass_rate")
            base_reg = self._number(baseline.get("regression_count", 0), "baseline.regression_count")
            cand_reg = self._number(candidate.get("regression_count", 0), "candidate.regression_count")
            base_latency = self._number(baseline.get("latency_ms"), "baseline.latency_ms")
            cand_latency = self._number(candidate.get("latency_ms"), "candidate.latency_ms")
            base_p95 = self._number(baseline.get("p95_latency_ms"), "baseline.p95_latency_ms")
            cand_p95 = self._number(candidate.get("p95_latency_ms"), "candidate.p95_latency_ms")
            base_memory = self._number(baseline.get("peak_memory_bytes"), "baseline.peak_memory_bytes")
            cand_memory = self._number(candidate.get("peak_memory_bytes"), "candidate.peak_memory_bytes")
            if None in (base_pass, cand_pass, base_reg, cand_reg):
                return False
            if cand_reg > base_reg or cand_pass < base_pass:
                return False
            if cand_latency is not None and base_latency is not None and cand_latency > base_latency * (1 + self.latency_tolerance):
                return False
            if cand_p95 is not None and base_p95 is not None and cand_p95 > base_p95 * (1 + self.latency_tolerance):
                return False
            if cand_memory is not None and base_memory is not None and cand_memory > base_memory * (1 + self.memory_tolerance):
                return False
            strict = cand_pass > base_pass or cand_reg < base_reg
            if cand_latency is not None and base_latency is not None:
                strict = strict or cand_latency < base_latency
            if cand_p95 is not None and base_p95 is not None:
                strict = strict or cand_p95 < base_p95
            if cand_memory is not None and base_memory is not None:
                strict = strict or cand_memory < base_memory
            return strict
        except (TypeError, ValueError):
            return False

    def evaluate(self, baseline: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
        errors = []
        try:
            base_pass = self._number(baseline.get("pass_rate"), "baseline.pass_rate")
            cand_pass = self._number(candidate.get("pass_rate"), "candidate.pass_rate")
            base_reg = self._number(baseline.get("regression_count", 0), "baseline.regression_count")
            cand_reg = self._number(candidate.get("regression_count", 0), "candidate.regression_count")
            if base_pass is None or cand_pass is None or base_reg is None or cand_reg is None:
                raise ValueError("pass_rate and regression_count are required")
            if base_pass > 1 or cand_pass > 1:
                raise ValueError("pass_rate must be between 0 and 1")
            if cand_reg > base_reg:
                errors.append("candidate_introduces_regressions")
            if cand_pass < base_pass:
                errors.append("candidate_pass_rate_degraded")
            base_latency = self._number(baseline.get("latency_ms"), "baseline.latency_ms")
            cand_latency = self._number(candidate.get("latency_ms"), "candidate.latency_ms")
            if base_latency is not None and cand_latency is not None and cand_latency > base_latency * (1 + self.latency_tolerance):
                errors.append("latency_degraded_beyond_tolerance")
            base_p95 = self._number(baseline.get("p95_latency_ms"), "baseline.p95_latency_ms")
            cand_p95 = self._number(candidate.get("p95_latency_ms"), "candidate.p95_latency_ms")
            if base_p95 is not None and cand_p95 is not None and cand_p95 > base_p95 * (1 + self.latency_tolerance):
                errors.append("p95_latency_degraded_beyond_tolerance")
            base_memory = self._number(baseline.get("peak_memory_bytes"), "baseline.peak_memory_bytes")
            cand_memory = self._number(candidate.get("peak_memory_bytes"), "candidate.peak_memory_bytes")
            if base_memory is not None and cand_memory is not None and cand_memory > base_memory * (1 + self.memory_tolerance):
                errors.append("peak_memory_degraded_beyond_tolerance")
        except (TypeError, ValueError) as exc:
            errors.append(str(exc))
        return {
            "schema": "pika.evolution_fitness_gate.v1",
            "passed": not errors,
            "accepted": not errors,
            "errors": errors,
            "pareto_dominates": self.pareto_dominates(baseline, candidate),
            "tolerances": {
                "median_latency": self.latency_tolerance,
                "p95_latency": self.latency_tolerance,
                "memory": self.memory_tolerance,
            },
            "promotion_allowed": False,
        }
