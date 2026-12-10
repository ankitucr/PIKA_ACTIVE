from __future__ import annotations

from pathlib import Path
from typing import Any

from core.memory.version_registry import MemoryVersionRegistry
from skills.registry import Skill


class SkillPromotionManager:
    """Registers verified workflow definitions as non-executable shadow skills."""

    def __init__(self, registry: Any, version_registry: MemoryVersionRegistry, project_root: str | Path):
        self.registry = registry
        self.version_registry = version_registry
        self.project_root = Path(project_root).expanduser().resolve()

    def promote(self, skill: dict[str, Any]) -> dict[str, Any]:
        validation = skill.get("validation", {})
        shadow = skill.get("shadow_report", {})
        if validation.get("valid") is not True or shadow.get("success") is not True or shadow.get("equivalent") is not True:
            return {"success": False, "status": "BLOCKED", "error": "validation_and_equivalent_shadow_run_required"}
        name = skill["name"]
        source_sha = skill["source_sha256"]
        existing = self.registry.skills.get(name)
        if existing is not None:
            return {"success": False, "status": "BLOCKED", "error": "skill_name_already_registered"}
        source_path = validation.get("tool_factory_path")
        if not isinstance(source_path, str):
            return {"success": False, "status": "BLOCKED", "error": "missing_candidate_source_path"}
        resolved = Path(source_path).resolve(strict=True)
        relative = resolved.relative_to(self.project_root).as_posix()
        memory_id = f"workflow-skill:{name}"
        pin = self.version_registry.pin_source(memory_id, {
            "path": relative,
            "sha256": source_sha,
            "trust_status": "UNVERIFIED",
            "evidence_status": "STATIC_REPLAY_AND_SHADOW_VERIFIED",
            "symbol": "run",
        })
        registry_skill = Skill(
            name=name,
            description=str(skill.get("description") or "Deterministic shadow workflow skill"),
            capabilities=["workflow"],
            tool_names=[],
            status="PROMOTED_SHADOW_ONLY",
            source_sha256=source_sha,
            version_status="ACTIVE",
            trusted_for_reuse=False,
            execution_allowed=False,
            metadata={
                "memory_id": memory_id,
                "permissions": list(skill.get("permissions", [])),
                "validation_status": "VALID",
                "shadow_equivalent": True,
            },
        )
        self.registry.register(registry_skill)
        skill["promotion"] = {
            "success": True,
            "status": "PROMOTED_SHADOW_ONLY",
            "memory_id": memory_id,
            "source_path": relative,
            "source_sha256": source_sha,
            "execution_allowed": False,
            "trusted_for_reuse": False,
        }
        return dict(skill["promotion"])

    def rollback(self, skill: dict[str, Any]) -> dict[str, Any]:
        promotion = skill.get("promotion", {})
        if promotion.get("status") != "PROMOTED_SHADOW_ONLY":
            return {"success": False, "status": "NOT_PROMOTED"}
        name = skill.get("name")
        source_sha = promotion.get("source_sha256")
        removed = self.registry.unregister(name, expected_source_sha256=source_sha)
        if not removed:
            return {"success": False, "status": "ROLLBACK_CONFLICT"}
        memory_id = promotion.get("memory_id")
        marked = self.version_registry.mark_stale([memory_id], reason="workflow_skill_rollback")
        skill["promotion"] = {**promotion, "status": "ROLLED_BACK", "success": True}
        return {
            "success": True,
            "status": "ROLLED_BACK",
            "registry_removed": True,
            "memory_versions_marked_stale": marked,
        }
