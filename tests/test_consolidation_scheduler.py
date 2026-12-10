from __future__ import annotations

from contextlib import contextmanager
import asyncio
import hashlib

import pika_live

from core.evolution.consolidation_scheduler import ConsolidationScheduler
from core.evolution.strategy_weights import StrategyWeightManager
from core.memory.version_registry import MemoryVersionRegistry
from core.self_awareness.uncertainty_ledger import UncertaintyLedger
from memory.manager import MemoryManager


class FakeGovernor:
    def __init__(self, allowed=True):
        self.allowed = allowed
        self.checks = []
        self.active = []

    def can_run(self, workload):
        self.checks.append(workload)
        return self.allowed, "test_gate" if not self.allowed else "available"

    @contextmanager
    def workload(self, name):
        self.active.append(name)
        try:
            yield
        finally:
            self.active.remove(name)


def test_wake_is_bounded_and_sleep_respects_resource_governor(tmp_path):
    memory = MemoryManager(tmp_path / "memory.json")
    governor = FakeGovernor(allowed=False)
    scheduler = ConsolidationScheduler(
        tmp_path,
        memory_manager=memory,
        resource_governor=governor,
    )

    wake = scheduler.run_wake_cycle()
    assert wake["status"] == "AWAKE"
    assert wake["wake_count"] == 1
    assert wake["sleep_work"] == "DEFERRED"

    sleeping = scheduler.run_sleep_cycle()
    assert sleeping["status"] == "DEFERRED_RESOURCE_GUARD"
    assert sleeping["steps"] == {}
    assert governor.checks == ["sleep_consolidation"]
    assert governor.active == []

    forced = scheduler.run_sleep_cycle(force=True)
    assert forced["status"] == "COMPLETED"
    assert governor.checks == ["sleep_consolidation"]


def test_repeated_successful_episodes_distill_only_inert_candidates(tmp_path):
    memory = MemoryManager(tmp_path / "memory.json")
    scheduler = ConsolidationScheduler(tmp_path, memory_manager=memory)
    steps = [{"op": "copy", "target": "output", "source": "input"}, {"op": "constant", "target": "ready", "value": True}]
    for index in range(3):
        memory.remember_episode({
            "event_id": f"episode-{index}",
            "task_signature": "summarize",
            "strategy": "native",
            "evaluation": {"passed": True},
            "workflow_steps": steps,
        })

    result = scheduler.consolidate_episodes()
    assert result["candidate_count"] == 1
    candidate = result["patterns"][0]
    assert candidate["status"] == "CANDIDATE_UNVERIFIED"
    assert candidate["execution_allowed"] is False
    assert candidate["promotion_allowed"] is False
    assert scheduler.consolidate_episodes()["candidate_count"] == 0


def test_contradictions_require_an_injected_verifier_and_stale_memory_is_archived(tmp_path):
    memory = MemoryManager(tmp_path / "memory.json")
    ledger = UncertaintyLedger(tmp_path / "PIKA_KNOWLEDGE" / "UNCERTAINTY_LEDGER.jsonl")
    verifier = lambda evidence: evidence.get("signature_valid") is True
    scheduler = ConsolidationScheduler(
        tmp_path,
        memory_manager=memory,
        uncertainty_ledger=ledger,
        evidence_verifier=verifier,
    )
    ledger.record_contradiction("claim A", "claim B", {"signature_valid": False})
    ledger.record_contradiction("claim C", "claim D", {"signature_valid": True})
    outcome = scheduler.resolve_contradictions()
    assert outcome["resolved_count"] == 1
    assert outcome["pending"] == 1
    unresolved = ledger.snapshot()["unresolved_contradictions"]
    assert len(unresolved) == 1
    assert unresolved[0]["left"] == "claim A"

    old_sha = hashlib.sha256(b"old-source").hexdigest()
    new_sha = hashlib.sha256(b"new-source").hexdigest()
    registry = MemoryVersionRegistry(memory, root=tmp_path, uncertainty_ledger=ledger)
    registry.pin_source("old-lesson", {"path": "src/lesson.py", "sha256": old_sha})
    registry.invalidate_sources({"src/lesson.py": new_sha})

    weights = StrategyWeightManager(memory, minimum_samples=5)
    for index in range(5):
        weights.update("cohort", "decayed", {"success": False, "sample_id": f"failure-{index}"})
    for _ in range(4):
        weights.decay("cohort", 0.1)
    scheduler.version_registry = registry
    scheduler.strategy_weights = weights

    archived = scheduler.prune_stale_memory()
    assert archived["archived_count"] == 1
    assert archived["archived"][0]["status"] == "ARCHIVED_STALE"
    assert archived["pruned_strategies"]["cohort"] == ["decayed"]
    assert registry.current_records()["old-lesson"]["status"] == "STALE"
    assert any(row.get("memory_id") == "old-lesson" for row in memory.retrieve_history("knowledge")["knowledge"])


def test_sleep_cli_supports_resource_gate_and_explicit_force(capsys):
    class FakeRuntime:
        def __init__(self):
            self.calls = []

        def run_sleep_cycle(self, force=False):
            self.calls.append(force)
            return {"status": "COMPLETED", "forced": force}

    runtime = FakeRuntime()
    asyncio.run(pika_live._handle_command(runtime, "/sleep"))
    asyncio.run(pika_live._handle_command(runtime, "/sleep --force"))
    assert runtime.calls == [False, True]
    output = capsys.readouterr().out
    assert '"status": "COMPLETED"' in output
