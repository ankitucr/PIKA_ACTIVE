from __future__ import annotations

import math
import re
from typing import Any

from memory.manager import MemoryManager


class StrategyWeightManager:
    """Event-sourced Hebbian weights with strict task-cohort isolation."""

    SCHEMA = "pika.strategy_weight_event.v1"

    def __init__(
        self,
        memory_manager: MemoryManager | None = None,
        *,
        minimum_samples: int = 5,
        learning_rate: float = 0.05,
    ) -> None:
        if isinstance(minimum_samples, bool) or not isinstance(minimum_samples, int) or minimum_samples < 1:
            raise ValueError("minimum_samples must be a positive integer")
        if not math.isfinite(float(learning_rate)) or not 0 < learning_rate <= 0.5:
            raise ValueError("learning_rate must be in (0, 0.5]")
        self.memory_manager = memory_manager or MemoryManager()
        self.minimum_samples = minimum_samples
        self.learning_rate = float(learning_rate)

    @staticmethod
    def _key(value: Any, label: str) -> str:
        if not isinstance(value, str) or not value.strip() or len(value) > 256:
            raise ValueError(f"{label} must be non-empty text of at most 256 characters")
        return value.strip()

    def _events(self) -> list[dict[str, Any]]:
        return [
            row for row in getattr(self.memory_manager, "knowledge", [])
            if isinstance(row, dict) and row.get("schema") == self.SCHEMA
        ]

    def _states(self) -> dict[tuple[str, str], dict[str, Any]]:
        states: dict[tuple[str, str], dict[str, Any]] = {}
        seen_samples: set[tuple[str, str, str]] = set()
        for event in self._events():
            cohort, strategy = event.get("task_cohort"), event.get("strategy")
            if not isinstance(cohort, str) or not isinstance(strategy, str):
                continue
            key = (cohort, strategy)
            state = states.setdefault(key, {
                "task_cohort": cohort,
                "strategy": strategy,
                "samples": 0,
                "successes": 0,
                "failures": 0,
                "weight": 1.0,
                "pruned": False,
            })
            kind = event.get("event")
            if kind == "UPDATE":
                sample_id = event.get("sample_id")
                identity = (cohort, strategy, sample_id) if isinstance(sample_id, str) else None
                if identity and identity in seen_samples:
                    continue
                if identity:
                    seen_samples.add(identity)
                state["samples"] += 1
                state["successes"] += int(event.get("success") is True)
                state["failures"] += int(event.get("success") is False)
                if isinstance(event.get("weight"), (int, float)):
                    state["weight"] = float(event["weight"])
                state["pruned"] = False
            elif kind == "DECAY":
                if isinstance(event.get("weight"), (int, float)):
                    state["weight"] = float(event["weight"])
            elif kind == "PRUNE":
                state["pruned"] = True
        for state in states.values():
            total = state["successes"] + state["failures"]
            state["success_rate"] = round(state["successes"] / total, 4) if total else None
            state["eligible"] = state["samples"] >= self.minimum_samples
            state["status"] = "PRUNED" if state["pruned"] else (
                "ACTIVE" if state["eligible"] else "WARMING_UP"
            )
        return states

    @staticmethod
    def _success(outcome: dict[str, Any]) -> bool | None:
        for key in ("success", "evaluation_passed", "passed"):
            if isinstance(outcome.get(key), bool):
                return outcome[key]
        state = outcome.get("outcome_status")
        if state == "SUCCEEDED":
            return True
        if state in {"FAILED", "ERROR", "REGRESSION"}:
            return False
        return None

    def update(
        self,
        task_cohort: str,
        strategy: str,
        outcome: dict[str, Any],
    ) -> dict[str, Any]:
        cohort = self._key(task_cohort, "task_cohort")
        name = self._key(strategy, "strategy")
        if not isinstance(outcome, dict):
            raise TypeError("outcome must be a dictionary")
        success = self._success(outcome)
        if success is None:
            return {"status": "IGNORED_INCOMPLETE_OUTCOME", "task_cohort": cohort, "strategy": name}
        sample_id = outcome.get("sample_id") or outcome.get("event_id")
        if sample_id is None:
            sample_id = f"sample:{len(self._events()) + 1}"
        sample_id = self._key(str(sample_id), "sample_id")
        prior = self._states().get((cohort, name), {
            "samples": 0, "successes": 0, "failures": 0, "weight": 1.0,
        })
        if any(
            row.get("event") == "UPDATE"
            and row.get("task_cohort") == cohort
            and row.get("strategy") == name
            and row.get("sample_id") == sample_id
            for row in self._events()
        ):
            return {"status": "ALREADY_RECORDED", **self._public_state(cohort, name)}
        samples = int(prior.get("samples", 0)) + 1
        weight = float(prior.get("weight", 1.0))
        if samples >= self.minimum_samples:
            weight = min(2.0, max(0.05, weight + (self.learning_rate if success else -self.learning_rate)))
        self.memory_manager.remember_knowledge({
            "schema": self.SCHEMA,
            "event": "UPDATE",
            "task_cohort": cohort,
            "strategy": name,
            "sample_id": sample_id,
            "success": success,
            "weight": round(weight, 8),
            "sample_count": samples,
            "trust": str(outcome.get("trust") or "UNVERIFIED_OBSERVATION_ONLY")[:80],
        })
        return {"status": "UPDATED", **self._public_state(cohort, name)}

    def _public_state(self, cohort: str, strategy: str) -> dict[str, Any]:
        state = self._states().get((cohort, strategy), {
            "task_cohort": cohort, "strategy": strategy, "samples": 0,
            "successes": 0, "failures": 0, "weight": 1.0,
            "success_rate": None, "eligible": False, "status": "WARMING_UP",
        })
        return dict(state)

    def summary(self, task_cohort: str) -> dict[str, Any]:
        cohort = self._key(task_cohort, "task_cohort")
        states = self._states()
        strategies = {
            strategy: dict(state)
            for (key_cohort, strategy), state in sorted(states.items())
            if key_cohort == cohort
        }
        return {
            "task_cohort": cohort,
            "minimum_samples": self.minimum_samples,
            "strategies": strategies,
            "selection_policy": "COHORT_LOCAL_ADVISORY_ONLY",
        }

    def snapshot(self) -> dict[str, Any]:
        states = self._states()
        cohorts: dict[str, dict[str, Any]] = {}
        for (cohort, strategy), state in sorted(states.items()):
            cohorts.setdefault(cohort, {})[strategy] = dict(state)
        return {
            "schema": "pika.strategy_weights_snapshot.v1",
            "minimum_samples": self.minimum_samples,
            "cohorts": cohorts,
            "cohort_isolation": True,
            "automatic_trust_admission": False,
        }

    def get_weight(self, task_cohort: str, strategy: str) -> float:
        return float(self._public_state(
            self._key(task_cohort, "task_cohort"),
            self._key(strategy, "strategy"),
        ).get("weight", 1.0))

    def decay(self, task_cohort: str, decay_factor: float = 0.95) -> dict[str, Any]:
        cohort = self._key(task_cohort, "task_cohort")
        if isinstance(decay_factor, bool) or not isinstance(decay_factor, (int, float)):
            raise ValueError("decay_factor must be numeric")
        factor = float(decay_factor)
        if not math.isfinite(factor) or not 0 <= factor <= 1:
            raise ValueError("decay_factor must be between 0 and 1")
        changed = {}
        for (key_cohort, strategy), state in sorted(self._states().items()):
            if key_cohort != cohort or not state.get("eligible") or state.get("pruned"):
                continue
            weight = round(float(state["weight"]) * factor, 8)
            self.memory_manager.remember_knowledge({
                "schema": self.SCHEMA,
                "event": "DECAY",
                "task_cohort": cohort,
                "strategy": strategy,
                "weight": weight,
                "decay_factor": factor,
                "sample_count": state["samples"],
            })
            changed[strategy] = weight
        return {"task_cohort": cohort, "decay_factor": factor, "weights": changed}

    def prune(
        self,
        task_cohort: str,
        minimum_samples: int = 5,
        min_weight: float = 0.2,
    ) -> list[str]:
        cohort = self._key(task_cohort, "task_cohort")
        if isinstance(minimum_samples, bool) or not isinstance(minimum_samples, int) or minimum_samples < 1:
            raise ValueError("minimum_samples must be a positive integer")
        if isinstance(min_weight, bool) or not isinstance(min_weight, (int, float)) or not math.isfinite(float(min_weight)):
            raise ValueError("min_weight must be finite numeric")
        if not 0 <= float(min_weight) <= 2:
            raise ValueError("min_weight must be between 0 and 2")
        removed = []
        for (key_cohort, strategy), state in sorted(self._states().items()):
            if (
                key_cohort == cohort
                and state["samples"] >= max(minimum_samples, self.minimum_samples)
                and not state.get("pruned")
                and float(state["weight"]) < float(min_weight)
            ):
                self.memory_manager.remember_knowledge({
                    "schema": self.SCHEMA,
                    "event": "PRUNE",
                    "task_cohort": cohort,
                    "strategy": strategy,
                    "weight": state["weight"],
                    "sample_count": state["samples"],
                    "reason": "decayed_below_minimum_weight",
                })
                removed.append(strategy)
        return removed

    def cohorts(self) -> list[str]:
        return sorted({cohort for cohort, _ in self._states()})
