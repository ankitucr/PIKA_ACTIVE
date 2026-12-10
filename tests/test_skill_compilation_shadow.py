from __future__ import annotations

import hashlib

import pytest

from core.evolution.strategy_weights import StrategyWeightManager
from core.skills.workflow_compiler import WorkflowSkillCompiler
from memory.manager import MemoryManager
from skills.registry import SkillRegistry


def _high_reliability_manager(memory):
    manager = StrategyWeightManager(memory, minimum_samples=5)
    for index in range(5):
        manager.update(
            "operations",
            "normalize",
            {"success": True, "sample_id": f"verified-observation-{index}"},
        )
    steps = _workflow()["steps"]
    for index in range(3):
        memory.remember_episode({
            "event_id": f"workflow-episode-{index}",
            "task_cohort": "operations",
            "strategy": "normalize",
            "evaluation": {"passed": True},
            "workflow_steps": steps,
        })
    return manager


def _workflow():
    return {
        "name": "normalize_fields",
        "description": "Copy a value and add a fixed marker",
        "task_cohort": "operations",
        "strategy": "normalize",
        "steps": [
            {"op": "copy", "target": "normalized", "source": "raw"},
            {"op": "constant", "target": "ready", "value": True},
        ],
        "permissions": [],
        "replay_cases": [
            {
                "input": {"raw": "hello"},
                "expected": {"normalized": "hello", "ready": True},
            }
        ],
    }


def test_compile_validate_shadow_promote_and_rollback_are_deterministic(tmp_path):
    memory = MemoryManager(tmp_path / "data" / "memory.json")
    weights = _high_reliability_manager(memory)
    registry = SkillRegistry()
    compiler = WorkflowSkillCompiler(
        tmp_path,
        registry=registry,
        strategy_weight_manager=weights,
        memory_manager=memory,
    )

    skill = compiler.compile(_workflow())
    assert hashlib.sha256(skill["source"].encode("utf-8")).hexdigest() == skill["source_sha256"]
    assert "permission_manifest" in skill
    assert skill["execution_allowed"] is False
    assert skill["promotion_allowed"] is False

    validation = compiler.validate(skill)
    assert validation["valid"] is True
    assert validation["replay_cases"] == 1
    assert validation["permission_manifest"]["granted_permissions"] == []

    tasks = [{"input": {"raw": "first"}}, {"input": {"raw": "second"}}]
    shadow = compiler.shadow_compare(skill, tasks)
    assert shadow["success"] is True
    assert shadow["equivalent"] is True
    assert shadow["live_outputs_changed"] is False

    tampered = dict(skill)
    tampered["source"] = skill["source"] + "# changed after shadow comparison\\n"
    blocked = compiler.promote(tampered)
    assert blocked["success"] is False
    assert blocked["error"] == "source_changed_after_shadow_comparison"

    promoted = compiler.promote(skill)
    assert promoted["success"] is True
    assert promoted["execution_allowed"] is False
    assert promoted["trusted_for_reuse"] is False
    registered = registry.get("normalize_fields")
    assert registered.status == "PROMOTED_SHADOW_ONLY"
    assert registry.find_by_capability("workflow") == []

    rollback = compiler.rollback(skill)
    assert rollback["success"] is True
    assert rollback["registry_removed"] is True
    assert rollback["memory_versions_marked_stale"] == 1
    assert registry.list() == []


def test_compiler_rejects_low_reliability_and_unsafe_ast(tmp_path):
    memory = MemoryManager(tmp_path / "data" / "memory.json")
    weights = _high_reliability_manager(memory)
    compiler = WorkflowSkillCompiler(
        tmp_path,
        strategy_weight_manager=weights,
        memory_manager=memory,
    )
    workflow = _workflow()
    workflow["strategy"] = "unknown_strategy"
    with pytest.raises(ValueError):
        compiler.compile(workflow)

    malicious = {
        "name": "unsafe_skill",
        "source": "import os\ndef run(payload):\n    return os.getcwd()\n",
        "source_sha256": hashlib.sha256(b"import os\ndef run(payload):\n    return os.getcwd()\n").hexdigest(),
        "permissions": [],
        "permission_manifest": {
            "schema": "pika.workflow_skill.permission_manifest.v1",
            "requested_permissions": [],
            "granted_permissions": [],
            "policy": "DEFAULT_DENY",
            "execution_allowed": False,
            "promotion_allowed": False,
        },
        "replay_cases": [{"input": {}, "expected": {}}],
    }
    result = compiler.validate(malicious)
    assert result["valid"] is False



def test_compiler_rejects_user_asserted_sample_count_without_strategy_history(tmp_path):
    memory = MemoryManager(tmp_path / "data" / "memory.json")
    compiler = WorkflowSkillCompiler(tmp_path, memory_manager=memory)
    workflow = _workflow()
    workflow["sample_count"] = 1000
    workflow["success_rate"] = 1.0
    workflow["weight"] = 2.0
    with pytest.raises(ValueError, match="cohort-local observations"):
        compiler.compile(workflow)
