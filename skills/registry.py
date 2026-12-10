from dataclasses import dataclass, field
from typing import Any


@dataclass
class Skill:
    name: str
    description: str
    capabilities: list[str] = field(default_factory=list)
    tool_names: list[str] = field(default_factory=list)
    status: str = "ACTIVE"
    source_sha256: str | None = None
    version_status: str = "ACTIVE"
    trusted_for_reuse: bool = True
    execution_allowed: bool = True
    metadata: dict[str, Any] = field(default_factory=dict)


class SkillRegistry:
    """
    Registry of reusable PIKA skills.

    Skills describe WHAT PIKA can do.
    Tools provide the concrete operations.
    """

    def __init__(self, version_registry=None):
        self.skills: dict[str, Skill] = {}
        self.version_registry = version_registry

    def register(self, skill: Skill) -> None:
        if skill.name in self.skills:
            raise ValueError(
                f"Skill '{skill.name}' is already registered."
            )

        self.skills[skill.name] = skill

    def unregister(self, name: str, *, expected_source_sha256: str | None = None) -> bool:
        skill = self.skills.get(name)
        if skill is None:
            return False
        if expected_source_sha256 is not None and skill.source_sha256 != expected_source_sha256:
            return False
        del self.skills[name]
        return True

    def _version_record(self, skill: Skill) -> dict[str, Any] | None:
        memory_id = skill.metadata.get("memory_id") if isinstance(skill.metadata, dict) else None
        if isinstance(memory_id, str) and self.version_registry is not None:
            current = self.version_registry.current_records().get(memory_id)
            return current if isinstance(current, dict) else None
        return None

    def _active_for_reuse(self, skill: Skill) -> bool:
        version = self._version_record(skill)
        if version is not None:
            # Registry state wins over a projected stale marker after explicit
            # revalidation. Other lifecycle and trust constraints still apply.
            if version.get("status") != "ACTIVE":
                return False
            if skill.status in {"ARCHIVED", "ROLLED_BACK"}:
                return False
        elif (
            skill.version_status == "STALE"
            or skill.status in {"STALE", "ARCHIVED", "ROLLED_BACK"}
        ):
            return False
        if skill.trusted_for_reuse is False or skill.execution_allowed is False:
            return False
        return True

    def mark_stale(self, changed_files: dict[str, str], version_registry: Any) -> dict[str, Any]:
        self.version_registry = version_registry
        stale_ids = version_registry.detect_stale(changed_files)
        marked = version_registry.mark_stale(stale_ids)
        stale_set = set(stale_ids)
        changed = [
            skill.name
            for skill in self.skills.values()
            if (
                isinstance(skill.metadata, dict)
                and skill.metadata.get("memory_id") in stale_set
            )
        ]
        # Do not overwrite the Skill's original trust/lifecycle fields. The
        # append-only version registry is the source of truth, so revalidation
        # can restore the prior eligibility without reconstructing the Skill.
        return {"detected": stale_ids, "marked": marked, "skills_marked_stale": changed}

    def get(self, name: str) -> Skill:
        if name not in self.skills:
            raise ValueError(
                f"Skill '{name}' is not registered."
            )

        return self.skills[name]

    def find_by_capability(
        self,
        capability: str,
    ) -> list[Skill]:

        return [
            skill
            for skill in self.skills.values()
            if capability in skill.capabilities and self._active_for_reuse(skill)
        ]

    def find_for_capabilities(
        self,
        capabilities: list[str],
    ) -> list[Skill]:

        requested = set(capabilities)

        scored = []

        for skill in self.skills.values():
            if not self._active_for_reuse(skill):
                continue
            score = len(
                requested.intersection(
                    skill.capabilities
                )
            )

            if score:
                scored.append(
                    (score, skill)
                )

        scored.sort(
            key=lambda item: item[0],
            reverse=True,
        )

        return [
            skill
            for _, skill in scored
        ]

    def list(self) -> list[str]:
        return list(self.skills.keys())

    def describe(self) -> dict[str, dict[str, Any]]:

        return {
            name: {
                "description": skill.description,
                "capabilities": skill.capabilities,
                "tools": skill.tool_names,
                "status": skill.status,
                "source_sha256": skill.source_sha256,
                "version_status": (
                    self._version_record(skill).get("status")
                    if self._version_record(skill) is not None
                    else skill.version_status
                ),
                "trusted_for_reuse": skill.trusted_for_reuse,
                "execution_allowed": skill.execution_allowed,
                "metadata": dict(skill.metadata),
            }
            for name, skill in self.skills.items()
        }
