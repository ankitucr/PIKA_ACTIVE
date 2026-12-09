from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from .ast_catalog import AstTransformCatalog

_DIGEST = re.compile(r"[0-9a-f]{64}")


def _read_object(path: Path) -> dict[str, Any]:
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 16_000_000:
            return {}
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


class NativePatternSynthesizer:
    """Rank only explicitly verified, hash-bound structural lessons for native transforms.

    Extractor observations are not verification. A knowledge fact is eligible only
    after a separate verifier marks it VERIFIED_FOR_REUSE and preserves source hashes.
    Memory lessons require the same explicit verification marker and provenance.
    """

    VERIFIED_STATES = frozenset({"VERIFIED_FOR_REUSE", "VERIFIED"})

    def __init__(self, root: str | Path | None = None, *, catalog: AstTransformCatalog | None = None) -> None:
        self.root = Path(root or Path(__file__).resolve().parents[2]).expanduser().resolve()
        self.extractor_path = self.root / "data" / "pika_native_engineering_knowledge.json"
        self.memory_path = self.root / "data" / "memory.json"
        self.catalog = catalog or AstTransformCatalog(self.root / "workspace")

    @staticmethod
    def _verified_evidence(record: dict[str, Any]) -> list[dict[str, Any]]:
        state = record.get("verification_status") or record.get("status")
        explicitly_verified = (
            record.get("verified_for_reuse") is True
            or state in NativePatternSynthesizer.VERIFIED_STATES
        )
        if not explicitly_verified:
            return []
        direct = {
            "source_sha256": record.get("source_sha256") or record.get("sha256"),
            "path": record.get("path"),
            "provenance": record.get("provenance"),
            "evidence": record.get("evidence"),
        }
        candidates = [direct]
        evidence = record.get("evidence")
        if isinstance(evidence, list):
            candidates.extend(item for item in evidence if isinstance(item, dict))
        return [
            item for item in candidates
            if isinstance(item.get("source_sha256") or item.get("sha256"), str)
            and _DIGEST.fullmatch(item.get("source_sha256") or item.get("sha256"))
            and (
                isinstance(item.get("provenance"), dict)
                or isinstance(item.get("evidence"), list)
                or isinstance(item, dict) and item is not direct
            )
        ]

    def verified_patterns(self) -> list[dict[str, Any]]:
        patterns: list[dict[str, Any]] = []
        knowledge = _read_object(self.extractor_path)
        facts = knowledge.get("facts", [])
        if isinstance(facts, list):
            for fact in facts[:5000]:
                if not isinstance(fact, dict):
                    continue
                rule_id = fact.get("rule_id") or fact.get("pattern_id")
                if rule_id not in self.catalog.RULES:
                    continue
                for evidence in self._verified_evidence(fact):
                    digest = evidence.get("source_sha256") or evidence.get("sha256")
                    patterns.append({
                        "rule_id": rule_id,
                        "source_sha256": digest,
                        "path": evidence.get("path") or fact.get("path"),
                        "score": min(100, int(fact.get("evidence_count", 1) or 1) * 5),
                        "source": "native_knowledge_extractor",
                        "pattern_id": fact.get("id"),
                    })
        memory = _read_object(self.memory_path)
        lessons = memory.get("lessons", [])
        if isinstance(lessons, list):
            for lesson in lessons[:5000]:
                if not isinstance(lesson, dict):
                    continue
                rule_id = lesson.get("rule_id") or lesson.get("pattern_id")
                if rule_id not in self.catalog.RULES:
                    continue
                for evidence in self._verified_evidence(lesson):
                    digest = evidence.get("source_sha256") or evidence.get("sha256")
                    patterns.append({
                        "rule_id": rule_id,
                        "source_sha256": digest,
                        "path": evidence.get("path") or lesson.get("path"),
                        "score": min(100, int(lesson.get("confidence_score", 1) or 1)),
                        "source": "memory_manager",
                        "pattern_id": lesson.get("id") or lesson.get("pattern_id"),
                    })
        return patterns

    def synthesize(self, request: dict[str, Any]) -> list[dict[str, Any]]:
        if not isinstance(request, dict):
            return []
        target = request.get("target")
        baseline = request.get("baseline_source")
        if not isinstance(target, str) or not isinstance(baseline, str):
            return []
        digest = hashlib.sha256(baseline.encode("utf-8")).hexdigest()
        ranked = [
            item for item in self.verified_patterns()
            if item["source_sha256"] == digest and (not item.get("path") or item["path"] == target)
        ]
        ranked.sort(key=lambda item: (-item["score"], str(item.get("pattern_id", ""))))
        candidates: list[dict[str, Any]] = []
        for pattern in ranked[:10]:
            try:
                transformed = self.catalog.apply(baseline, pattern["rule_id"], request)
                candidates.append({
                    **pattern,
                    **transformed,
                    "candidate_sha256": hashlib.sha256(transformed["candidate_source"].encode("utf-8")).hexdigest(),
                    "ast_validated": True,
                    "synthesis_mode": "native",
                    "external_ai_bypassed": True,
                })
            except (ValueError, TypeError, SyntaxError):
                continue
        return candidates
