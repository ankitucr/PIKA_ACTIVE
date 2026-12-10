from __future__ import annotations

import pytest

from core.evolution.strategy_weights import StrategyWeightManager
from memory.manager import MemoryManager


def test_strategy_weights_are_cohort_isolated_and_sample_gated(tmp_path):
    memory = MemoryManager(tmp_path / "memory.json")
    manager = StrategyWeightManager(memory, minimum_samples=5, learning_rate=0.05)

    for index in range(4):
        state = manager.update(
            "cohort-a",
            "native_parse",
            {"success": True, "sample_id": f"a-{index}"},
        )
        assert state["weight"] == 1.0
        assert state["status"] == "WARMING_UP"

    first_eligible = manager.update(
        "cohort-a",
        "native_parse",
        {"success": True, "sample_id": "a-4"},
    )
    assert first_eligible["samples"] == 5
    assert first_eligible["success_rate"] == 1.0
    assert first_eligible["weight"] == 1.05
    assert first_eligible["status"] == "ACTIVE"

    for index in range(5):
        manager.update(
            "cohort-b",
            "native_parse",
            {"success": False, "sample_id": f"b-{index}"},
        )
    second_cohort = manager.summary("cohort-b")["strategies"]["native_parse"]
    assert second_cohort["weight"] == 0.95
    assert manager.get_weight("cohort-a", "native_parse") == 1.05
    assert manager.summary("cohort-a")["strategies"]["native_parse"]["successes"] == 5


def test_duplicate_samples_do_not_reward_twice_and_decay_prune_preserve_history(tmp_path):
    memory = MemoryManager(tmp_path / "memory.json")
    manager = StrategyWeightManager(memory, minimum_samples=5, learning_rate=0.05)

    for index in range(5):
        manager.update("compile", "repeat", {"success": False, "sample_id": f"sample-{index}"})
    before = manager.summary("compile")["strategies"]["repeat"]
    duplicate = manager.update("compile", "repeat", {"success": True, "sample_id": "sample-4"})
    assert duplicate["status"] == "ALREADY_RECORDED"
    assert duplicate["samples"] == 5
    assert duplicate["weight"] == before["weight"]

    decayed = manager.decay("compile", decay_factor=0.1)
    assert decayed["weights"]["repeat"] == pytest.approx(0.095)
    history_before = len(memory.knowledge)
    removed = manager.prune("compile", minimum_samples=5, min_weight=0.2)
    assert removed == ["repeat"]
    assert manager.summary("compile")["strategies"]["repeat"]["status"] == "PRUNED"
    assert len(memory.knowledge) == history_before + 1
    assert any(row.get("event") == "UPDATE" for row in memory.knowledge)
    assert any(row.get("event") == "DECAY" for row in memory.knowledge)
    assert any(row.get("event") == "PRUNE" for row in memory.knowledge)


def test_incomplete_outcomes_and_invalid_decay_are_rejected(tmp_path):
    manager = StrategyWeightManager(MemoryManager(tmp_path / "memory.json"))
    assert manager.update("cohort", "strategy", {"outcome_status": "INCOMPLETE"})["status"] == "IGNORED_INCOMPLETE_OUTCOME"
    with pytest.raises(ValueError):
        manager.decay("cohort", decay_factor=1.5)
    with pytest.raises(ValueError):
        manager.prune("cohort", minimum_samples=0)
